"""Pre-build contract mirrors the already-required host isolation boundary."""
from copy import deepcopy
from pathlib import Path
import unittest
from scripts.rc6_compose_contract_guard import ComposeContractRed, assert_split_contract, source_contract

ROOT=Path(__file__).resolve().parents[1]

class ComposePrebuildIsolation(unittest.TestCase):
    def test_exact_source_remains_green(self):
        assert_split_contract(*source_contract(ROOT))

    def test_unsafe_isolation_rejected_before_build(self):
        for role in ("observer","dashboard"):
            for change in (
                {"privileged":True}, {"cap_add":["SYS_ADMIN"]}, {"cap_drop":[]},
                {"security_opt":[]}, {"security_opt":["no-new-privileges:true","seccomp:unconfined"]},
                {"network_mode":"host"}, {"network_mode":"container:other"},
                {"network_mode":"none"}, {"pid":"host"}, {"pids_limit":0},
                {"pids_limit":True}, {"pids_limit":513}, {"user":"1000:1000"},
                {"working_dir":"/elsewhere"}, {"init":False},
            ):
                with self.subTest(role=role, change=change):
                    legacy,rootless,policy,dockerfile=source_contract(ROOT)
                    rootless=deepcopy(rootless)
                    rootless["services"][role].update(change)
                    with self.assertRaisesRegex(ComposeContractRed,"ROOTLESS_ISOLATION_REQUIRED"):
                        assert_split_contract(legacy,rootless,policy,dockerfile)

    def test_observer_must_not_publish_ports(self):
        legacy,rootless,policy,dockerfile=source_contract(ROOT)
        rootless["services"]["observer"]["ports"]=["127.0.0.1:9000:9000"]
        with self.assertRaisesRegex(ComposeContractRed,"OBSERVER_PORT_BOUNDARY_REQUIRED"):
            assert_split_contract(legacy,rootless,policy,dockerfile)
