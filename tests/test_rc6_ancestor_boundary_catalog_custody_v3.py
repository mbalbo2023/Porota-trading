"""Pure exact contract/projection regressions. Fixture pins never confer GO."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts import rc6_ancestor_boundary_contract_v3 as A
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as C
from scripts import rc6_ancestor_boundary_ci_selector_v3 as SELECTOR
from scripts import rc6_workflow_authority_guard as GUARD

ROOT = Path(__file__).resolve().parents[1]


def setup_fixture():
    actual = json.loads((ROOT / "ops/policy/retired-workflows.json").read_text())
    # Exact known old custody by hash, not run-time guard projection. This
    # factory intentionally creates artificial V3 bytes for negative tests.
    base = A.historical_manifest({k:v for k,v in actual.items() if k not in (A.REVISION, C.REVISION)})
    files = {path:("synthetic fixture: "+path+"\n").encode() for path in A.NEW_PATHS | C.NEW_PINS}
    semantic = {"name": A.NAME, "fixture_non_authority": True}
    files[A.WORKFLOW] = A.canonical(semantic)
    files[C.CI_WORKFLOW] = (ROOT / C.CI_WORKFLOW).read_bytes()
    files[C.CURRENT_SCOPE_TEST]=(ROOT/C.CURRENT_SCOPE_TEST).read_bytes()
    from scripts import rc6_a14_guard_transition as a14
    from scripts import rc6_a14_ci_workflow_transition as ci
    files[C.CURRENT_SCOPE_TEST]=a14.project_v3_scope_test(files[C.CURRENT_SCOPE_TEST])
    files[C.CI_WORKFLOW]=ci.project_raw(files[C.CI_WORKFLOW])
    files[C.DUAL_PLAN]=a14.project_v3_plan((ROOT/C.DUAL_PLAN).read_bytes())
    sha = lambda raw: hashlib.sha256(raw).hexdigest()
    arow = A.row_fields({p:sha(files[p]) for p in sorted(A.NEW_PATHS)}, A.digest_row(semantic))
    crow = C.row_fields(actor_sha256=A.digest_row(arow), new_pins={p:sha(files[p]) for p in sorted(C.NEW_PINS)},
                        current_ci_sha256=sha(files[C.CI_WORKFLOW]),current_scope_test_sha256=sha(files[C.CURRENT_SCOPE_TEST]),
                        current_dual_plan_sha256=sha(files[C.DUAL_PLAN]))
    opts = dict(expected_revision_sha256=A.digest_row(crow), expected_actor_revision_sha256=A.digest_row(arow),
                expected_workflow_semantic_sha256=A.digest_row(semantic), managed_stage=True)
    result = {**deepcopy(base), A.REVISION: arow, C.REVISION: crow}
    for p, pin in {**C.legacy_fixture_pins(base), **base[A.PREVIOUS_REVISION]["new_files_sha256"], **A.HISTORICAL_SOURCE_PINS}.items():
        files[p] = (ROOT / p).read_bytes()
        if sha(files[p]) != pin:
            files[p]=a14.historical_adapter_bytes(ROOT,p)
        assert sha(files[p]) == pin, "historical fixture must not be rebased"
    files[C.IDENTITY_MODULE] = (ROOT/C.IDENTITY_MODULE).read_bytes()
    assert sha(files[C.IDENTITY_MODULE]) == C.IDENTITY_SHA256
    files[C.REST_DEPENDENCY_MODULE] = (ROOT/C.REST_DEPENDENCY_MODULE).read_bytes()
    assert sha(files[C.REST_DEPENDENCY_MODULE]) == C.REST_DEPENDENCY_SHA256
    return base, result, opts, files


def temporary_files(tmp, files):
    for p, raw in files.items():
        f = tmp / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(raw)


class TestMonotonicCustody(unittest.TestCase):
    def setUp(self):
        self.base, self.manifest, self.opts, self.files = setup_fixture()

    def test_exact_53_to_52_to_51_historical_custody(self):
        m, o, base = self.manifest, self.opts, self.base
        row, actor, actor_m, prior = C.validate_row(m, **o)
        self.assertEqual((len(m), len(actor_m), len(prior)), (53, 52, 51))
        self.assertEqual(prior, base)
        self.assertEqual(A.digest_row(prior), A.BASE_MANIFEST_CANONICAL_SHA)
        self.assertEqual(A.digest_row(prior[A.PREVIOUS_REVISION]), A.PREVIOUS_REVISION_SHA256)
        self.assertEqual(A.digest_row(prior[A.PREVIOUS_CUSTODY_REVISION]), A.PREVIOUS_CUSTODY_SHA256)
        self.assertTrue(all(actor[k] is False and row[k] is False for k in A.FALSE_FIELDS))
        self.assertEqual(A.validate_row(actor_m, expected_revision_sha256=o["expected_actor_revision_sha256"],
                         managed_stage=True, expected_workflow_semantic_sha256=o["expected_workflow_semantic_sha256"]), actor)
        self.assertEqual(C.validate(m, **o), base)
        actor_m[A.PREVIOUS_REVISION]["automatic_go"] = True
        self.assertEqual(m[A.PREVIOUS_REVISION], base[A.PREVIOUS_REVISION]); self.assertEqual(prior, base)
        row["automatic_go"] = True; self.assertFalse(m[C.REVISION]["automatic_go"])

    def test_current_scope_transition_independent_historical_pin(self):
        row=self.manifest[C.REVISION]
        self.assertEqual(row["prior_source_sha256"][C.CURRENT_SCOPE_TEST],
                         self.base[C.CURRENT_SCOPE_TEST_PRIOR_ROW]["files_sha256"][C.CURRENT_SCOPE_TEST])
        self.assertEqual(row["current_source_sha256"][C.CURRENT_SCOPE_TEST],
                         hashlib.sha256(self.files[C.CURRENT_SCOPE_TEST]).hexdigest())
        self.assertNotIn(C.CURRENT_SCOPE_TEST,C.LEGACY_V2_TEST_PATHS)
        for defect in ("old","same","missing","extra"):
            m=deepcopy(self.manifest);r=m[C.REVISION]
            if defect=="old":r["prior_source_sha256"][C.CURRENT_SCOPE_TEST]="a"*64
            if defect=="same":r["current_source_sha256"][C.CURRENT_SCOPE_TEST]=C.CURRENT_SCOPE_TEST_PRIOR_SHA
            if defect=="missing":r["current_source_sha256"].pop(C.CURRENT_SCOPE_TEST)
            if defect=="extra":r["current_source_sha256"]["tests/other.py"]="b"*64
            with self.subTest(defect=defect),self.assertRaises(ValueError):
                C.validate_row(m,**dict(self.opts,expected_revision_sha256=A.digest_row(r)))

    def test_dual_plan_source_transition_preserves_exact_old_scope(self):
        raw=self.files[C.DUAL_PLAN];test_raw=self.files[C.CURRENT_SCOPE_TEST]
        prior=C.project_previous_dual_plan(raw,test_raw)
        self.assertEqual(hashlib.sha256(prior).hexdigest(),C.DUAL_PLAN_PRIOR_SHA)
        self.assertEqual(hashlib.sha256(raw).hexdigest(),C.DUAL_PLAN_CURRENT_SHA)
        old,new=json.loads(prior),json.loads(raw)
        diffs=[(a,b) for a,b in zip(old["source_inventory"],new["source_inventory"]) if a!=b]
        self.assertEqual(len(diffs),1)
        self.assertEqual(set(k for k in diffs[0][0] if diffs[0][0][k]!=diffs[0][1][k]),
                         {"declared_selector_sha256","source_blob","source_sha256"})
        row=self.manifest[C.REVISION]
        self.assertEqual(row["prior_source_sha256"][C.DUAL_PLAN],C.DUAL_PLAN_PRIOR_SHA)
        self.assertEqual(row["current_source_sha256"][C.DUAL_PLAN],C.DUAL_PLAN_CURRENT_SHA)
        for bad in (prior,raw+b" ",raw.replace(b"CONTROL_ONLY_SOURCE_BOUND",b"PRODUCT_APPLICATION_DISCOVERY_PRESERVED",1)):
            with self.assertRaises(ValueError):C.project_previous_dual_plan(bad,test_raw)
        with self.assertRaises(ValueError):C.project_previous_dual_plan(raw,test_raw+b"x")
        pins={C.DUAL_PLAN:C.DUAL_PLAN_PRIOR_SHA,"unrelated":"f"*64}
        args=C.DUAL_PLAN_PRIOR_SHA,C.DUAL_PLAN_CURRENT_SHA
        self.assertEqual(C.effective_dual_plan_pins(pins,args),{**pins,C.DUAL_PLAN:C.DUAL_PLAN_CURRENT_SHA})
        self.assertEqual(C.effective_dual_plan_pins(pins,None),pins)
        for bad in (("a"*64,args[1]),(args[0],"b"*64)):
            with self.assertRaises(ValueError):C.effective_dual_plan_pins(pins,bad)
        with self.assertRaises(ValueError):C.effective_dual_plan_pins({C.DUAL_PLAN:"c"*64},args)

    def test_explicit_missing_or_wrong_independent_pin(self):
        for key in ("expected_actor_revision_sha256", "expected_revision_sha256", "expected_workflow_semantic_sha256"):
            for bad in (None, "0"*64, "f"*64, False):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    C.validate_row(self.manifest, **dict(self.opts, **{key:bad}))
        for bad in (False, 1, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                C.validate_row(self.manifest, **dict(self.opts, managed_stage=bad))

    def test_rehashed_changed_old_row_and_missing_or_extra_row_rejected(self):
        for case in ("old", "replace", "missing_actor", "missing_custody", "extra", "old_custody"):
            m = deepcopy(self.manifest)
            if case == "old": m[A.PREVIOUS_REVISION]["automatic_go"] = True
            if case == "replace": m["unreviewed"] = m.pop(A.PREVIOUS_REVISION)
            if case == "missing_actor": del m[A.REVISION]
            if case == "missing_custody": del m[C.REVISION]
            if case == "extra": m["unreviewed"] = {}
            if case == "old_custody": m[A.PREVIOUS_CUSTODY_REVISION]["runtime_authority"] = True
            with self.subTest(case=case), self.assertRaises(ValueError): C.validate_row(m, **self.opts)

    def test_rehashed_scope_and_transition_escalation_denied(self):
        for case in ("actor_go", "bool_int", "extra_pin", "pin_removed", "rerun", "custody_go", "old_fixture", "prior_diag", "identity"):
            m = deepcopy(self.manifest)
            a, c = m[A.REVISION], m[C.REVISION]
            if case == "actor_go": a["root_authority"] = True
            if case == "bool_int": a["automatic_go"] = 0
            if case == "extra_pin": a["new_files_sha256"]["../../arbitrary"] = "a"*64
            if case == "pin_removed": del a["new_files_sha256"][A.WORKFLOW]
            if case == "rerun": a["rerun_v2_allowed"] = True
            if case == "custody_go": c["dispatch_authority"] = True
            if case == "old_fixture": c["current_source_sha256"] = {A.HOST_PATH:"a"*64}
            if case == "prior_diag": a["prior_diagnostic"]["run_id"] += 1
            if case == "identity": a["historical_source_sha256"] = {**A.HISTORICAL_SOURCE_PINS, "scripts/extra.py":"f"*64}
            c["actor_revision_sha256"] = A.digest_row(a)
            o = dict(self.opts, expected_revision_sha256=A.digest_row(c), expected_actor_revision_sha256=A.digest_row(a))
            with self.subTest(case=case), self.assertRaises(ValueError): C.validate_row(m, **o)

    def test_verify_sources_uses_exact_pinned_workflow_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); temporary_files(root, self.files)
            observed = []
            def parse(raw):
                observed.append(raw)
                return GUARD._ancestor_boundary_v3_yaml_bytes(raw)
            self.assertEqual(C.verify_sources(root, self.manifest, yaml_load_bytes=parse, **self.opts), self.base)
            self.assertEqual(observed, [self.files[A.WORKFLOW],SELECTOR.project_previous_ci_bytes(self.files[C.CI_WORKFLOW]),self.files[C.CI_WORKFLOW]])
            with self.assertRaises(ValueError): C.verify_sources(root, self.manifest, yaml_load_bytes=lambda _: {}, **self.opts)
            for p in self.files:
                path = root / p; original = path.read_bytes(); path.write_bytes(original+b"x")
                with self.subTest(path=p), self.assertRaises(ValueError): C.verify_sources(root, self.manifest, yaml_load_bytes=parse, **self.opts)
                path.write_bytes(original)

    def test_no_symlink_hardlink_fifo_or_raw_path(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); temporary_files(root, self.files)
            target = root / A.WORKFLOW; alias = target.with_suffix(".alias")
            target.rename(alias); target.symlink_to(alias)
            with self.assertRaises(ValueError): C.verify_sources(root, self.manifest, yaml_load_bytes=json.loads, **self.opts)
            target.unlink(); os.link(alias,target)
            with self.assertRaises(ValueError): C.verify_sources(root, self.manifest, yaml_load_bytes=json.loads, **self.opts)
            target.unlink(); os.mkfifo(target)
            with self.assertRaises(ValueError): C.verify_sources(root, self.manifest, yaml_load_bytes=json.loads, **self.opts)
            with self.assertRaises(ValueError): C._source_bytes(root,"../../forbidden",frozenset(self.files))

    def test_no_fallback_from_actor_pair_to_historical(self):
        with self.assertRaises(ValueError): C.validate(self.base, **self.opts)
        with self.assertRaises(ValueError): A.validate_row(self.manifest, expected_revision_sha256=self.opts["expected_actor_revision_sha256"], managed_stage=True,
            expected_workflow_semantic_sha256=self.opts["expected_workflow_semantic_sha256"])

    def test_selector_exact_current_and_immutable_v2_no_skip_authority(self):
        cur=sorted(C.CURRENT_V3_TEST_PATHS); old=sorted(C.LEGACY_V2_TEST_PATHS)
        r=C.selector_inventory(self.manifest,current_v3_tests=cur,historical_v2_tests=old,**self.opts)
        self.assertEqual((len(cur),len(old)),(8,13))
        self.assertEqual(r["historical_source_sha"],A.BASE_SOURCE)
        self.assertEqual(r["historical_fixture_pins"],C.legacy_fixture_pins(self.base))
        self.assertEqual(r["historical_fixture_pins"][C.V2_ACTOR_LEGACY_TEST],C.V2_ACTOR_LEGACY_TEST_SHA)
        self.assertEqual(r["historical_fixture_pins"][C.RETIRED_LEGACY_TEST],C.RETIRED_LEGACY_TEST_SHA)
        self.assertTrue(r["current_product_coverage_preserved"] and r["exact_same_run_receipt_required"])
        self.assertFalse(r["delegation_authority"] or r["skip_authority"] or r["selector_activation"])
        for x,y in ((cur[:-1],old),(cur,old[:-1]),(cur+[old[0]],old),(cur,old+[cur[0]]),(cur,old+old[:1])):
            with self.subTest(current=x,historical=y),self.assertRaises(ValueError):
                C.selector_inventory(self.manifest,current_v3_tests=x,historical_v2_tests=y,**self.opts)
        m=deepcopy(self.manifest)
        m[C.REVISION]["selector_scope"]["skip_authority"]=True
        with self.assertRaises(ValueError):C.selector_inventory(m,current_v3_tests=cur,historical_v2_tests=old,**dict(self.opts,expected_revision_sha256=A.digest_row(m[C.REVISION])))
