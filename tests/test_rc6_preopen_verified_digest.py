"""Retain compact preopen evidence authority while eliminating one cold hash."""
import gzip
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from rc6_dynamic_universe.common import digest
import rc6_paper_evidence_files as persistence
import rc6_paper_preopen_revision as revision


class TestPreopenVerifiedDigest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.files = persistence.EvidenceFiles(Path(self.temp.name)/"evidence")
        self.now = datetime(2026, 12, 16, 14, tzinfo=timezone.utc)
        pre = self.now - timedelta(minutes=10)
        cutoff = self.now-timedelta(minutes=40)
        self.context = {"session":"2026-12-16","phase":"OPEN","opening":self.now,"cutoff":cutoff}
        self.name = "preopen-2026-12-16-t10.json.gz"
        fp = {"session_open":self.now.isoformat(),"cutoff":cutoff.isoformat(),
              "frozen_at":pre.isoformat(),"knowledge_cutoff":pre.isoformat(),
              "rows":[{"value":False,"zero":-0.0,"metric":{"status":"NO_VERIFICADO","value":None}}]}
        self.payload={"source_identity":"source","frozen":{
            engine:{"payload":fp.copy(),"digest":digest(fp)} for engine in ("SCALPING","EQUITY_SPOT")}}
        with self.files:
            self.files.write(self.name,self.payload,immutable=True)

    def read(self, cache):
        return revision.read_existing(self.files,source_id="source",context=self.context,
                                      at=self.now,iol=True,cache=cache)

    def test_receipt_is_fresh_verified_and_role_scoped(self):
        with self.files:
            ordinary=self.files.read(self.name,compact_preopen=True)
            payload,verified=self.files.read(self.name,compact_preopen=True,with_verified_preopen_digest=True)
            self.assertEqual(digest(ordinary),digest(payload))
            self.assertEqual(verified,digest(self.payload))
            for kwargs in ({"with_verified_preopen_digest":True},
                           {"compact_preopen":True,"with_verified_preopen_digest":"true"}):
                with self.assertRaisesRegex(ValueError,"DIGEST_RECEIPT_ROLE_REQUIRED"):
                    self.files.read(self.name,**kwargs)
            self.assertIsNone(self.files.read("preopen-2026-12-16.json.gz",
                compact_preopen=True,with_verified_preopen_digest=True))
            env=json.loads(gzip.decompress(self.files.path(self.name).read_bytes()))
            env["payload"]["source_identity"]="tampered"
            self.files.path(self.name).write_bytes(gzip.compress(json.dumps(env).encode()))
            with self.assertRaisesRegex(ValueError,"EVIDENCE_DIGEST_MISMATCH"):
                self.files.read(self.name,compact_preopen=True,with_verified_preopen_digest=True)

    def test_cold_two_hashes_total_and_warm_revalidates(self):
        cache=revision.OpenFreezeCache(lambda _:None)
        cache.bind(("source",self.context["session"]))
        original=persistence.streamed_digest
        with self.files, patch.object(persistence,"streamed_digest",wraps=original) as verify, \
                patch.object(revision,"streamed_digest",wraps=original) as cached:
            name,cold=self.read(cache)
            self.assertEqual(name,self.name)
            self.assertEqual((verify.call_count,cached.call_count),(1,1))
            self.assertEqual(digest(cold),digest(self.payload))
            _,warm=self.read(cache)
            self.assertIs(warm,cold)
            self.assertEqual((verify.call_count,cached.call_count),(1,2))
            cold["frozen"]["SCALPING"]["payload"]["rows"][0]["value"]=True
            _,current=self.read(cache)
            self.assertIsNot(current,cold)
            self.assertEqual(digest(current),digest(self.payload))
            self.assertEqual((verify.call_count,cached.call_count),(2,4))

    def test_mutating_prepare_cannot_use_verified_receipt_as_authority(self):
        def prepare(value):
            value["frozen"]["SCALPING"]["payload"]["rows"][0]["value"]=0
        cache=revision.OpenFreezeCache(prepare)
        cache.bind(("source",self.context["session"]))
        with self.files:
            with self.assertRaisesRegex(ValueError,"PREOPEN_CANONICAL_CHANGED"):
                self.read(cache)
            self.assertIsNone(cache.value)

    def test_lock_and_capacity_budget_are_unchanged(self):
        cache=revision.OpenFreezeCache(lambda _:None)
        cache.bind(("source",self.context["session"]))
        with self.assertRaisesRegex(ValueError,"LOCK_REQUIRED"):
            self.read(cache)
        with self.files, patch.object(revision,"_OPEN_CACHE_BYTES",64):
            self.assertEqual(digest(self.read(cache)[1]),digest(self.payload))
            self.assertIsNone(cache.value)
            with patch.object(revision,"_cache_fits",side_effect=AssertionError("repeated budget check")):
                self.assertEqual(digest(self.read(cache)[1]),digest(self.payload))


if __name__=="__main__":
    unittest.main()
