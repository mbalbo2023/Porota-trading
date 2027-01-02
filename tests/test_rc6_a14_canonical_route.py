"""Focal source-route tests. No production role replay or remote API."""
import hashlib
import json
from pathlib import Path
import unittest
from scripts import rc6_a14_canonical_route as route

ROOT = Path(__file__).resolve().parents[1]
RAW = (ROOT / "ops/policy/rc6-a14-historical-current-route-intent.json").read_bytes()

class ExactRouteTests(unittest.TestCase):
    def test_real_609_geometry(self):
        plan = route.parse_plan(RAW)
        self.assertEqual((len(plan["control"]), len(plan["product"])), (258, 351))
        self.assertEqual(len(set(plan["control"]) | set(plan["product"])), 352)
        self.assertEqual(len(set(plan["control"]) & set(plan["product"])), 257)
    def test_changed_bytes_not_self_pinned(self):
        obj = json.loads(RAW)
        obj["rows"][0]["current_successor"] += "_tampered"
        with self.assertRaises(route.Hold):
            route.parse_plan(json.dumps(obj).encode())
    def test_full_current_exact_nodes_neighbor_and_retirement(self):
        mapped = route.parse_plan(RAW)["product"]
        first = next(iter(mapped))
        # Adjacent parameter instance must remain; never base-wide removal.
        neighbor = first.split("[",1)[0] + "[UNRELATED_PARAMETER]"
        full = list(mapped) + list(mapped.values()) + [neighbor]
        expected = set(mapped.values()) | {neighbor}
        self.assertEqual(set(route.project_current(full, mapped)), expected)
        with self.assertRaises(route.Hold):
            route.project_current(full[:-2], mapped)
        with self.assertRaises(route.Hold):
            route.project_current(full + [neighbor], mapped)
    def test_history_pin_requires_exact_full_census_and_targeted_old(self):
        m = route.parse_plan(RAW)["control"]
        with self.assertRaises(route.Hold):
            route.check_history_census("control", list(m), m)
        with self.assertRaises(route.Hold):
            route.check_history_census("product", list(m), m)
    def test_role_scope_never_auto_authorizes(self):
        p = route.parse_plan(RAW)
        self.assertNotIn("authority", p)
        self.assertNotIn("route_admitted", p)
    def test_no_candidate_provided_archive_pin(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            plan=Path(temp)/route.PLAN
            plan.parent.mkdir(parents=True);plan.write_bytes(RAW)
            with self.assertRaisesRegex(route.Hold,"REVIEWED_HISTORY_INPUT_REQUIRED"):
                route.reviewed_archive(Path(temp),"product")
        from scripts import rc6_a14_prior_archive as prior
        with self.assertRaisesRegex(prior.Hold,"EXACT_ARCHIVE_PIN"):
            prior.verify_archive("product",b"fake",{},route.CENSUSES["product"])
    def test_p1_exact_roster_known(self):
        self.assertEqual(len(route.P1_REQUIRED), 11)
        self.assertTrue(all(n.startswith("tests/test_rc6_canonical_inode_reserve.py::") for n in route.P1_REQUIRED))
    def test_completion_only_after_exact_actual_count(self):
        proof={"schema":"rc6.a14.source-ci-route-observation.v1","role":"control",
            "history_sha":route.HISTORY,"history_tree":route.TREE,
            "route_plan_sha256":route.PLAN_SHA256,"routed":258,"historical_count":503,
            "node_census_sha256":route.CENSUSES["control"][1],"current_selected":600,
            "current_execution_verified":False,"automatic_go":False,"release_authority":False}
        done=route.complete_current(proof,role="control",executed=505,prior_historical=95)
        self.assertEqual(done["current_executed"],505)
        self.assertTrue(done["current_execution_verified"])
        with self.assertRaises(route.Hold):
            route.complete_current(proof,role="control",executed=504,prior_historical=95)
        with self.assertRaises(route.Hold):
            route.complete_current(proof,role="control",executed=505,prior_historical=94)
        with self.assertRaises(route.Hold):
            route.complete_current({**proof,"role":"product"},role="product",executed=505,prior_historical=95)

    def test_fake_report_or_exit_cannot_route(self):
        with self.assertRaises(route.Hold):
            route.verify_history_capture("control", b"{}", b"<testsuites/>", 0, route.parse_plan(RAW)["control"])
        with self.assertRaises(route.Hold):
            route.verify_history_capture("control", b"{}", b"<testsuites/>", 1, route.parse_plan(RAW)["control"])

if __name__ == "__main__":
    unittest.main()
