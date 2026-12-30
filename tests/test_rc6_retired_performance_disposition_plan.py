import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from scripts.rc6_retired_performance_disposition_plan import BASE, RETIRED_ARTIFACT_PREFIX, exact_inventory, project
from rc6_performance.common import canonical, digest
from scripts import rc6_retired_performance_manifest as parser
from scripts.rc6_retired_performance_disposition import classify_segment
from scripts.rc6_retired_runtime_custody import inventory, _ARTIFACT_NAMES

ARCHIVE = """CREATE TABLE events(id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE,
source_table TEXT NOT NULL, source_rowid INTEGER NOT NULL, recorded_at TEXT NOT NULL,
payload_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL);
CREATE TABLE cursors(source_key TEXT NOT NULL, source_table TEXT NOT NULL, last_rowid INTEGER NOT NULL,
PRIMARY KEY(source_key,source_table));
CREATE TABLE state(key TEXT PRIMARY KEY,value_json TEXT NOT NULL);
CREATE TABLE exit_probes(paper_id TEXT NOT NULL, stage TEXT NOT NULL, at TEXT NOT NULL,
detail_json TEXT NOT NULL, PRIMARY KEY(paper_id,stage));"""
SOURCE = """CREATE TABLE observer_state(id INT, mode TEXT, real_orders_sent INT);
INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
CREATE TABLE paper_events(id INTEGER PRIMARY KEY, detail TEXT);
INSERT INTO paper_events VALUES(1,'synthetic private fixture');"""


def row(root, relative):
    path = root / relative
    if path.is_dir():
        return ("DIR",relative)
    data = path.read_bytes()
    return ("FILE",relative,len(data),hashlib.sha256(data).hexdigest())


def snapshot(path):
    c=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    c.execute("BEGIN")
    return c


class ProjectionProof(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"data"
        self.db=self.root/"paper_v17/observer_v17.db"
        self.db.parent.mkdir(parents=True)
        c=sqlite3.connect(self.db)
        c.executescript(SOURCE)
        c.close()
        self.base=self.root/BASE
        self.segment=BASE+".segment.000001.sqlite"
        self.members=(BASE,self.segment)
        self.manifest=BASE+".segments.json"
        self.other_retired=RETIRED_ARTIFACT_PREFIX+_ARTIFACT_NAMES[0]
        self.keep=BASE+".latest.json"
        (self.root/self.other_retired).mkdir(parents=True)
        (self.root/self.other_retired/"opaque-history").write_bytes(b"preserve unrelated")
        (self.root/self.keep).write_bytes(b"preserve unknown telemetry report")
        for name in self.members:
            c=sqlite3.connect(self.root/name)
            c.executescript(ARCHIVE)
            payload=canonical({"_rowid":1,"id":1,"detail":"synthetic private fixture"})
            c.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?)",(1,digest(["a"*64,"paper_events",1]),
                      "paper_events",1,"2026-12-29T00:00:00Z",hashlib.sha256(payload.encode()).hexdigest(),payload))
            c.execute("INSERT INTO cursors VALUES(?,?,?)",("a"*64,"paper_events",1))
            c.commit()
            c.close()
        self.manifest_raw=json.dumps({"schema":parser.SCHEMA,"segments":[Path(x).name for x in self.members],
                                     "active":Path(self.segment).name}).encode()
        (self.root/self.manifest).write_bytes(self.manifest_raw)

    def get_rows(self,extra=()):
        paths=(self.other_retired,self.other_retired+"/opaque-history",self.keep,*self.members,self.manifest,*extra)
        return [row(self.root,p) for p in sorted(paths,key=lambda x:tuple(Path(x).parts))]

    def proofs(self):
        result={}
        for member in self.members:
            before={p:p.read_bytes() for p in (self.db,self.root/member)}
            a,s=snapshot(self.root/member),snapshot(self.db)
            try:
                result[member]=classify_segment(a,s)
                self.assertEqual((a.total_changes,s.total_changes),(0,0))
            finally:
                a.close();s.close()
            self.assertEqual({p:p.read_bytes() for p in before},before)
        return result

    def test_exact_prior_and_counterfactual_successor_matching_actual_inventory(self):
        rows=self.get_rows()
        prior=inventory(self.db)
        self.assertEqual(exact_inventory(rows),prior)
        self.assertEqual(parser.evidence_paths(self.base),tuple(self.root/x for x in self.members))
        receipt=project(prior,rows,members=self.members,manifest_raw=self.manifest_raw,
                        classifier_results=self.proofs())
        self.assertFalse(receipt["deletion_authority"])
        self.assertEqual(receipt["projected_removed_files"],3)
        self.assertEqual(receipt["duplicate_events_checked"],2)
        self.assertNotIn("paper_v17",str(receipt))
        self.assertEqual(inventory(self.db),prior)
        # Independent *new* synthetic fixture with retained files only; no
        # deletion or mutation of the original fixture, even in this test.
        root2=Path(self.tmp.name)/"second"/"data"
        db2=root2/"paper_v17/observer_v17.db"
        (root2/self.other_retired).mkdir(parents=True)
        for relative in (self.other_retired+"/opaque-history",self.keep):
            (root2/relative).write_bytes((self.root/relative).read_bytes())
        self.assertEqual(inventory(db2),receipt["projected_inventory"])

    def test_unique_probe_retains_whole_group(self):
        c=sqlite3.connect(self.root/self.segment)
        c.execute("INSERT INTO exit_probes VALUES('fixture','exit','2026-12-29','{}')")
        c.commit();c.close()
        proofs=self.proofs()
        self.assertEqual(proofs[self.segment]["reason"],"EXIT_PROBE_CUSTODY_REQUIRED")
        with self.assertRaisesRegex(ValueError,"CLASSIFIER_RETAIN"):
            project(inventory(self.db),self.get_rows(),members=self.members,
                    manifest_raw=self.manifest_raw,classifier_results=proofs)

    def test_missing_native_and_forged_authority_hold(self):
        proof=self.proofs()
        forged={**proof, self.segment:{**proof[self.segment],"deletion_authority":True}}
        with self.assertRaisesRegex(ValueError,"CLASSIFIER_RETAIN"):
            project(inventory(self.db),self.get_rows(),members=self.members,
                    manifest_raw=self.manifest_raw,classifier_results=forged)
        c=sqlite3.connect(self.db)
        c.execute("DELETE FROM paper_events WHERE id=1")
        c.commit();c.close()
        proof=self.proofs()
        self.assertTrue(all(x["reason"]=="NATIVE_COPY_NOT_PROVEN" for x in proof.values()))
        with self.assertRaisesRegex(ValueError,"CLASSIFIER_RETAIN"):
            project(inventory(self.db),self.get_rows(),members=self.members,
                    manifest_raw=self.manifest_raw,classifier_results=proof)

    def test_presence_of_sidecar_or_unlisted_segment_blocks(self):
        proofs=self.proofs()
        sidecar=self.segment+"-wal"
        (self.root/sidecar).write_bytes(b"never inspect/ignore")
        with self.assertRaisesRegex(ValueError,"SIDECAR_CUSTODY_UNVERIFIED"):
            project(inventory(self.db),self.get_rows((sidecar,)),members=self.members,
                    manifest_raw=self.manifest_raw,classifier_results=proofs)
        extra=BASE+".segment.000002.sqlite"
        (self.root/extra).write_bytes(b"unlisted")
        with self.assertRaisesRegex(ValueError,"UNLISTED_SEGMENT"):
            project(inventory(self.db),self.get_rows((sidecar,extra)),members=self.members,
                    manifest_raw=self.manifest_raw,classifier_results=proofs)

    def test_prior_inventory_drift_and_wrong_manifest_fail_closed(self):
        prior=inventory(self.db);rows=self.get_rows();proofs=self.proofs()
        with self.assertRaisesRegex(ValueError,"PRIOR_CUSTODY_MISMATCH"):
            project(prior,rows[:-1],members=self.members,manifest_raw=self.manifest_raw,classifier_results=proofs)
        with self.assertRaisesRegex(ValueError,"MANIFEST_BYTES"):
            project(prior,rows,members=self.members,manifest_raw=b"unbound",classifier_results=proofs)
        with self.assertRaisesRegex(ValueError,"CLASSIFIER_QUORUM"):
            project(prior,rows,members=self.members,manifest_raw=self.manifest_raw,
                    classifier_results={self.members[0]:proofs[self.members[0]]})
