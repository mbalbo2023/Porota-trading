"""Consume immutable, already executed source-history diagnostics. No new run.

Pin the contemporaneous GitHub run artifacts AND member SHA256 from the
existing prior-receipt workflow. This does not replace that workflow's
authenticated REST acquisition or certify native subtests; the archived
format supplies all parent phases, zero failures, and exact historic census.
"""
import hashlib
import io
import json
import stat
import zipfile
from scripts import rc6_a14_phase_capture_plugin as phase

PINS={
 "control":(132038,"e2ac7f772130fa7294d250e82a6bc9e3055c6ae211cc84d869ec6a62ecc720d9",
            "367c20098fba4c2798439c183167014ea09e37e19cf0606aa60c6ddb409ffba9","v3-route-control.json"),
 "product":(176761,"27e255b5677e659c05bec03f255d3aecc47b605a0c2c9accaff67bc63bd513ac",
            "1a41c776d5b57ca5f32d3f03dbddaea9436adf87e79383438ff5506579d5d655","v3-route-product.json")}
RUN=52982247380
SOURCE="c5d37e95ca89a77c6171a21d4e50ea40492c9647"
SOURCE_TREE="bd48333d2618fd89fe9316ec39a5503ac6bbf6f8"
WORKFLOW="fbccf04212b2ec89a21c0956197b1a412fdc8150"
HISTORY="22937d5d15ad3b5c02784cc2e286f34785234cf1"
TREE="6b988a4ec59850754cb53e2b0df0d9aa0f50de2c"
class Hold(ValueError):pass
def need(ok,code):
    if not ok: raise Hold("A14_ARCHIVE_"+code)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def pairs(rows):
    out={}
    for k,v in rows:
        need(k not in out,"JSON_DUPLICATE");out[k]=v
    return out

def reduce_old(record,role,mapping,census_expected):
    """Pure verification of historical fingerprints, no approval from JSON."""
    try:
        n,d=census_expected
        need(record["profile"]==role and record["schema"]=="rc6.v3-route-diagnostic.v2"
             and record["candidate_sha"]==SOURCE and record["candidate_tree"]==SOURCE_TREE
             and record["workflow_sha"]==WORKFLOW and record["run_id"]==RUN
             and type(record["run_attempt"]) is int and record["run_attempt"]==1
             and record["event"]=="pull_request" and record["immutable_sha"]==HISTORY
             and record["immutable_tree"]==TREE, "CONTEXT")
        old=record["immutable"]
        need(old["state"]=="OBSERVED_ALL_PHASES_PASS" and old["process_exit_code"]==0
             and type(old["process_exit_code"]) is int and old["failed_or_skipped"]==[]
             and old["additional_log_fingerprints"]==[] and old["selected"]==n, "OLD_RESULT")
        rows=old["node_fingerprints"]
        need(type(rows) is list and len(rows)==n and phase.digest(rows)==old["node_fingerprints_sha256"],"OLD_NODE_DIGEST")
        by={}
        for row in rows:
            need(type(row) is dict and set(row)=={"base","node_sha256"} and
                 type(row["base"]) is str and phase.hex64(row["node_sha256"]) and
                 row["node_sha256"] not in by,"OLD_NODE")
            by[row["node_sha256"]]=row["base"]
        need(phase.digest(sorted(rows,key=lambda r:r["node_sha256"]))==d,"OLD_CENSUS")
        need(all(by.get(phase.digest(node))==node.split("[",1)[0] for node in mapping),"OLD_ROUTE_NODE")
        phases=old["phase_fingerprints"]
        need(type(phases) is list and len(phases)==3*n and phase.digest(phases)==old["phase_fingerprints_sha256"],"OLD_PHASE_DIGEST")
        seen=set()
        for row in phases:
            need(set(row)=={"base","node_sha256","phase","outcome","xfail"}
                 and by.get(row["node_sha256"])==row["base"] and row["phase"] in phase.PHASES
                 and row["outcome"]=="passed" and row["xfail"] is False,"OLD_PHASE")
            key=(row["node_sha256"],row["phase"])
            need(key not in seen,"OLD_PHASE_DUPLICATE");seen.add(key)
        need(seen=={(h,p) for h in by for p in phase.PHASES},"OLD_PHASE_COVERAGE")
        return {"node_census_sha256":d,"phase_sha256":old["phase_fingerprints_sha256"],
                "subtests_sha256":None,"history_evidence":"ARCHIVED_PARENT_PHASES_PASS_NATIVE_SUBTESTS_NOT_SEPARATELY_RECORDED",
                "historic_run_id":RUN,"historic_artifact_sha256":PINS[role][1]}
    except Hold:raise
    except (ValueError,KeyError,TypeError,AttributeError):raise Hold("A14_ARCHIVE_INPUT") from None

def verify_archive(role, raw, mapping,census_expected):
    need(role in PINS,"ROLE")
    size,digest,member_digest,member=PINS[role]
    need(type(raw) is bytes and len(raw)==size and sha(raw)==digest,"EXACT_ARCHIVE_PIN")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos=z.infolist()
            need(len(infos)==1 and infos[0].filename==member and not infos[0].is_dir()
                 and not infos[0].flag_bits&1 and stat.S_IFMT(infos[0].external_attr>>16) in (0,stat.S_IFREG)
                 and 0<infos[0].file_size<=2*1024*1024,"MEMBER")
            payload=z.read(infos[0])
        need(sha(payload)==member_digest,"EXACT_MEMBER_PIN")
        record=json.loads(payload,object_pairs_hook=pairs)
        return reduce_old(record,role,mapping,census_expected)
    except Hold:raise
    except (ValueError,zipfile.BadZipFile,OSError,KeyError,TypeError):raise Hold("A14_ARCHIVE_FORMAT") from None


def verify_projection(role, raw, mapping, census_expected):
    """Exact protected CI-acquired sanitized parent-phase projection.

    This pure offline consumer verifies all actual historical rows; source
    authenticity is separately verified in the existing hosted acquisition.
    It cannot assert that an arbitrary caller actually used Github Actions.
    """
    from scripts import rc6_a14_prior_acquisition as acquisition
    try:
        nodes, phases = acquisition.cert_role(raw, role)
        n, digest = census_expected
        need(len(nodes)==n and phase.digest(sorted(nodes,key=lambda r:r['node_sha256']))==digest,
             'PROJECTION_CENSUS')
        by = {r['node_sha256']: r['base'] for r in nodes}
        need(all(by.get(phase.digest(node))==node.split('[',1)[0] for node in mapping), 'PROJECTION_ROLE')
        need(len(phases)==3*n and {(r['node_sha256'],r['phase']) for r in phases}==
             {(h,p) for h in by for p in phase.PHASES}, 'PROJECTION_PHASE_COVERAGE')
        return {'node_census_sha256':digest, 'phase_sha256':phase.digest(phases),
                'subtests_sha256':None,
                'history_evidence':'ARCHIVED_PARENT_PHASES_PASS_NATIVE_SUBTESTS_NOT_SEPARATELY_RECORDED',
                'historic_run_id':RUN, 'historic_artifact_sha256':PINS[role][1]}
    except Hold:raise
    except (ValueError,KeyError,TypeError,AttributeError):raise Hold('A14_ARCHIVE_PROJECTION_INPUT') from None
