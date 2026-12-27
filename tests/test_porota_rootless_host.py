import copy
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import types
import tarfile
import unittest
from contextlib import contextmanager, nullcontext, redirect_stdout
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

try:
    from scripts import porota_rootless_host as host
except ImportError:
    host = None

SHA = "a" * 40
TREE = "b" * 40
IMAGE = "sha256:" + "c" * 64
MAINTENANCE_DIGEST = "e" * 64


def maintenance_pause_fixture():
    return {"status": "PAPER_PAUSED_BY_OPERATOR", "receipt_sha256": MAINTENANCE_DIGEST,
            "issued_at_ar": datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat(),
            "operator_comment_id": 123, "rearm_run_id": 456}


def maintenance_zero_fixture(current=None):
    current = current or {"source_sha": SHA, "source_tree": TREE}
    return {"schema": "rc6.deferred-deploy-continuity.v1",
            "enabled": True, "phase": "OPEN", "state": "ACTIVE_WINDOW",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "source_sha": current["source_sha"], "source_tree": current["source_tree"],
            "epoch_count": 0, "bridged_count": 0, "bytes_total": 0, "unbridged": []}


def container_fixture(root, operator, role, *, attempt="next", image=IMAGE, cid=None, shadow_isolated=False):
    mounts = [{"Type": "bind", "Destination": "/app/data", "Source": str(root / "data"), "RW": True},
              {"Type": "bind", "Destination": "/app/operator", "Source": str(operator), "RW": False}]
    if role == "observer":
        mounts.append({"Type": "bind", "Destination": "/run/secrets/ppi_production.json",
                       "Source": str(root / ".secrets/ppi_production.json"), "RW": False})
    item = {"Id": cid or {"observer": "1", "dashboard": "2", "shadow": "5"}[role] * 64,
            "Name": f"/porota-rc6-{role}-{attempt}", "Image": image,
            "Config": {"Image": image, "User": "0:0", "WorkingDir": "/app", "Entrypoint": None,
                "Cmd": ["python", "o_dashboard.py" if role == "dashboard" else "bv_paper_runtime.py"],
                "Labels": {host.PROJECT: "rc6", "io.porota.role": role, "io.porota.attempt": attempt},
                "Env": [f"POROTA_BUILD_SHA={SHA}", f"POROTA_CANDIDATE_TREE_SHA={TREE}",
                    "DASHBOARD_OPERATION_MODE=PRODUCTION_PAPER", "EXECUTION_MODE=SIMULATION",
                    "REAL_ORDER_CAPABILITY=BLOCKED", "PAPER_V17_DB_PATH=/app/data/paper_v17/observer_v17.db"]},
            "Mounts": mounts, "State": {"Running": True, "Restarting": False, "Pid": 123, "Status": "running",
                                        "OOMKilled": False, "Health": {"Status": "healthy"}},
            "HostConfig": {"ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"], "NetworkMode": "private", "PidMode": "",
                "Memory": 512 * 1024**2, "NanoCpus": 500_000_000, "PidsLimit": 128,
                "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=128m", "/home/botuser/.cache": "rw,noexec,nosuid,size=64m",
                          "/home/botuser/.config": "rw,noexec,nosuid,size=16m"},
                "PortBindings": {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]} if role == "dashboard" else {}}}
    if shadow_isolated:
        item["HostConfig"].update(Init=True, Memory=0, NanoCpus=0, CpuShares=host.CPU_SHARES[role])
        if role == "observer":
            item["Config"]["Env"].append(f"{host.SHADOW_ISOLATED_ENV}=1")
        if role == "shadow":
            item["Config"]["Cmd"] = list(host.SHADOW_COMMAND)
            item["HostConfig"]["NetworkMode"] = "none"
    return item


class RootlessContracts(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(host, "rootless runtime must enforce its host boundary")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def test_rootless_cold2_reads_private_pause_without_scheduler_environment(self):
        # The ordinary Actions SSH host command has no backend variable. Use
        # the real private authority reader and only substitute the OS account
        # home for this fixture; mock-free file validation, hash and timestamps.
        from scripts import rc6_operator_paper_rearm as intent
        from scripts import porota_operator_intent as storage
        identity = host.Identity(os.getuid(), os.getgid(), "fixture", self.base)
        now = datetime.now(ZoneInfo("America/Argentina/Buenos_Aires"))
        directory = storage.private_directory(identity.operator)
        receipt = {
            "schema": intent.REARM_SCHEMA, "status": intent.PAUSE_STATUS,
            "candidate_sha": SHA, "candidate_tree_sha": TREE,
            "operator_comment_id": 123, "operator_github_login": "mbalbo2023",
            "rearm_run_id": 456, "issued_at_ar": (now - timedelta(days=3)).isoformat(),
        }
        raw = json.dumps(receipt, sort_keys=True).encode()
        path = directory / intent.RECEIPT_NAME
        storage.atomic_write(path, raw)
        with patch.object(host.Identity, "current", return_value=identity), \
             patch.object(intent, "OPERATOR_DIR_HOST", self.base / "absent-legacy-authority"), \
             patch.dict(os.environ, {}, clear=True):
            # Reproduces the old branch: host context incorrectly chooses the
            # legacy authority when imported by the non-scheduler CLI.
            self.assertIsNone(intent.trusted_operator_pause(now=now, context="host"))
            proof = host.Host.cold2_pause()
            self.assertEqual(proof["receipt_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(proof["operator_comment_id"], 123)
            self.assertEqual(proof["rearm_run_id"], 456)
            self.assertNotIn("POROTA_RUNTIME_BACKEND", os.environ)
            self.assertEqual(path.read_bytes(), raw)
            # A different backend marker cannot redirect this explicit
            # rootless-host reader or permit the legacy PAUSE as a substitute.
            os.environ["POROTA_RUNTIME_BACKEND"] = "LEGACY"
            self.assertEqual(host.Host.cold2_pause(), proof)
            self.assertIsNone(intent.trusted_operator_pause(
                now=now, context="rootless_host", directory=self.base))
            path.chmod(0o644)
            with self.assertRaisesRegex(host.Hold, "COLD2_ROOTLESS_OPERATOR_PAUSE_UNVERIFIED"):
                host.Host.cold2_pause()
            path.chmod(0o600)
            for change in ({"status": intent.REARM_STATUS},
                           {"operator_github_login": "someone-else"},
                           {"issued_at_ar": (now + timedelta(days=1)).isoformat()}):
                storage.atomic_write(path, json.dumps({**receipt, **change}).encode())
                with self.assertRaisesRegex(host.Hold, "COLD2_ROOTLESS_OPERATOR_PAUSE_UNVERIFIED"):
                    host.Host.cold2_pause()
            path.unlink()
            with self.assertRaisesRegex(host.Hold, "COLD2_ROOTLESS_OPERATOR_PAUSE_UNVERIFIED"):
                host.Host.cold2_pause()

    def test_maintenance_provisional_requires_same_day_exact_pause_and_zero_inventory(self):
        continuity = importlib.import_module("scripts.rc6_deferred_deploy_continuity")
        intent = importlib.import_module("scripts.rc6_operator_paper_rearm")
        manager = host.Host.__new__(host.Host)
        manager.root, manager.receipt = self.base, {}
        old = {"source_sha": SHA, "source_tree": TREE, "attempt": "1-1", "shadow_isolated": True,
               "roles": {"shadow": "1"*64, "observer": "2"*64, "dashboard": "3"*64}}
        manager.check_role = lambda *_: {"Config": {"Env": ["POROTA_SHADOW_DEFERRED_LEARNING=true"]}}
        proof = maintenance_zero_fixture()
        pause = maintenance_pause_fixture()
        with patch.object(continuity, "observe", side_effect=lambda *a, **kw: copy.deepcopy(proof)), \
             patch.object(intent, "trusted_operator_pause", return_value=pause) as trusted:
            self.assertIsNone(manager.deferred_preflight(old, shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST))
            receipt = manager.receipt["deferred_deploy_continuity"]
            self.assertEqual(receipt["state"], "ACTIVE_WINDOW")
            self.assertEqual(receipt["maintenance_pause"]["state"], "PREPARED")
            self.assertEqual(receipt["maintenance_pause"]["receipt_sha256"], MAINTENANCE_DIGEST)
            for bad in (None, {**pause, "receipt_sha256": "0"*64},
                        {**pause, "issued_at_ar": (datetime.fromisoformat(pause["issued_at_ar"])
                                                    - timedelta(days=1)).isoformat()}):
                trusted.return_value = bad
                with self.assertRaisesRegex(host.Hold, "SHADOW_MAINTENANCE_PAUSE_UNVERIFIED"):
                    manager.deferred_preflight(old, shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST)
            trusted.return_value = pause
            for changes in ({"epoch_count": 1, "bridged_count": 1}, {"epoch_count": False},
                            {"schema": "wrong"}, {"checked_at": "invalid"},
                            {"state": "NO_VERIFICADO"}, {"state": "UNBRIDGED_EVIDENCE", "unbridged": [{}]}):
                proof.update(changes)
                with self.assertRaisesRegex(host.Hold, "SHADOW_MAINTENANCE_EVIDENCE_PRESENT_OR_UNVERIFIED"):
                    manager.deferred_preflight(old, shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST)
                proof = maintenance_zero_fixture()
            for changed in ({**old, "shadow_isolated": False}, {**old, "deferred_incomplete_pending": {"plan": "old"}}):
                with self.assertRaisesRegex(host.Hold, "SHADOW_MAINTENANCE_PAUSE_UNVERIFIED"):
                    manager.deferred_preflight(changed, shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST)

    def test_maintenance_retirement_must_prove_restart_disabled_for_every_role(self):
        continuity = importlib.import_module("scripts.rc6_deferred_deploy_continuity")
        intent = importlib.import_module("scripts.rc6_operator_paper_rearm")
        manager = host.Host.__new__(host.Host)
        manager.root, manager.receipt = self.base, {}
        old = {"source_sha": SHA, "source_tree": TREE, "attempt": "1-1", "shadow_isolated": True,
               "roles": {"shadow": "1"*64, "observer": "2"*64, "dashboard": "3"*64}}
        items = {role: {"Config": {"Env": ["POROTA_SHADOW_DEFERRED_LEARNING=true"]},
                        "State": {"Running": False, "Restarting": False},
                        "HostConfig": {"RestartPolicy": {"Name": "no"}}} for role in old["roles"]}
        manager.check_role = lambda _, role: items[role]
        pause = maintenance_pause_fixture()
        with patch.object(continuity, "observe", side_effect=lambda *a, **kw: maintenance_zero_fixture()) as observe, \
             patch.object(intent, "trusted_operator_pause", return_value=pause) as trusted:
            prepared = manager.shadow_maintenance_pause(old, MAINTENANCE_DIGEST)
            for key, val in (("Running", True), ("Restarting", True)):
                items["shadow"]["State"][key] = val
                with self.assertRaisesRegex(host.Hold, "SHADOW_MAINTENANCE_RETIREMENT_UNVERIFIED"):
                    manager.confirm_shadow_maintenance_retired(old, MAINTENANCE_DIGEST, prepared)
                items["shadow"]["State"][key] = False
            items["observer"]["HostConfig"]["RestartPolicy"]["Name"] = "unless-stopped"
            with self.assertRaisesRegex(host.Hold, "SHADOW_MAINTENANCE_RETIREMENT_UNVERIFIED"):
                manager.confirm_shadow_maintenance_retired(old, MAINTENANCE_DIGEST, prepared)
            observe.assert_not_called()
            items["observer"]["HostConfig"]["RestartPolicy"]["Name"] = "no"
            manager.confirm_shadow_maintenance_retired(old, MAINTENANCE_DIGEST, prepared)
            receipt = manager.receipt["deferred_deploy_continuity"]
            self.assertEqual(receipt["state"], "ACTIVE_WINDOW")
            self.assertEqual(receipt["maintenance_pause"]["state"], "RETIRED_ZERO_EPOCHS")
            self.assertEqual(receipt["maintenance_pause"]["retired_roles"], ["dashboard", "observer", "shadow"])
            trusted.return_value = {**pause, "operator_comment_id": 999}
            with self.assertRaisesRegex(host.Hold, "SHADOW_MAINTENANCE_PAUSE_CHANGED"):
                manager.confirm_shadow_maintenance_retired(old, MAINTENANCE_DIGEST, prepared)

    def test_terminal_incomplete_custody_requires_exact_plan_and_all_retired_roles(self):
        # Resolve the very module that the host imports lazily. Package
        # attributes can outlive a sys.modules patch from another test.
        continuity = importlib.import_module("scripts.rc6_deferred_deploy_continuity")
        custody = importlib.import_module("scripts.rc6_deferred_incomplete_custody")
        manager = host.Host.__new__(host.Host)
        manager.root = self.base
        manager.receipt = {"source_sha": "e"*40, "source_tree": "f"*40}
        old = {"source_sha": SHA, "source_tree": TREE, "image_id": IMAGE, "attempt": "old",
               "state": "VALIDADO_RUNTIME", "shadow_isolated": True,
               "roles": {"shadow": "1"*64, "observer": "2"*64, "dashboard": "3"*64}}
        states = {r: {"Running": True, "Restarting": False} for r in old["roles"]}
        manager.check_role = lambda _, role: {"Config": {"Env": ["POROTA_SHADOW_DEFERRED_LEARNING=true"]},
                                              "State": states[role]}
        plan = {"state": "INCOMPLETE_CUSTODY_READY", "source_sha": SHA, "source_tree": TREE,
                "session": "2026-12-22", "producer_epoch": "a"*64, "plan_sha256": "b"*64}
        proof = {"state": "UNBRIDGED_EVIDENCE", "enabled": True, "phase": "CLOSED",
                 "unbridged": [{k: plan[k] for k in ("source_sha", "source_tree", "session", "producer_epoch")}]}
        image = {"source_sha": SHA, "source_tree": TREE, "image_id": IMAGE,
                 "release_manifest_sha256": "c"*64, "scope": "EXACT_PREDECESSOR_IMAGE_OFFLINE_ONLY"}
        verified = {**plan, "state": "INCOMPLETE_CUSTODY_VERIFIED", "receipt_sha256": "d"*64}
        with patch.object(continuity, "observe", side_effect=lambda *a, **kw: copy.deepcopy(proof)), \
             patch.object(custody, "plan_incomplete_custody", return_value=plan) as planner, \
             patch.object(custody, "commit_incomplete_custody", return_value=verified) as commit, \
             patch.object(custody, "verify_incomplete_custody", return_value=verified), \
             patch.object(host.Host, "deferred_image_custody", return_value=image), \
             patch("co_market_sessions_hf6.byma_paper_spot_phase", return_value="CLOSED"):
            entry = manager.deferred_preflight(old)
            self.assertEqual(entry["candidate_sha"], manager.receipt["source_sha"])
            self.assertEqual(entry["plan"], plan)
            self.assertEqual(manager.receipt["deferred_recovery_custody"], [image])
            manager.confirm_incomplete_preflight(old, entry)
            planner.return_value = {**plan, "plan_sha256": "c"*64}
            with self.assertRaisesRegex(host.Hold, "DEFERRED_INCOMPLETE_PLAN_CHANGED"):
                manager.confirm_incomplete_preflight(old, entry)
            planner.return_value = plan
            with self.assertRaisesRegex(host.Hold, "DEFERRED_INCOMPLETE_RETIREMENT_UNVERIFIED"):
                manager.commit_incomplete_handoff(old, entry)
            commit.assert_not_called()
            for state in states.values():
                state["Running"] = False
            states["shadow"]["Restarting"] = True
            with self.assertRaisesRegex(host.Hold, "DEFERRED_INCOMPLETE_RETIREMENT_UNVERIFIED"):
                manager.commit_incomplete_handoff(old, entry)
            commit.assert_not_called()
            states["shadow"]["Restarting"] = False
            old["deferred_incomplete_pending"] = entry
            manager.confirm_incomplete_preflight(old, entry)
            completed = manager.commit_incomplete_handoff(old, entry)
            commit.assert_called_once_with(self.base / host.DB_RELATIVE, plan=plan)
            self.assertEqual(completed["receipt"], verified)
            self.assertEqual(manager.receipt["deferred_deploy_continuity"]["recovery_state"],
                             "INCOMPLETE_CUSTODY_VERIFIED")
            old["deferred_incomplete_custody"] = [completed]
            old["deferred_recovery_custody"] = [image]
            manager.verify_incomplete_history(old)

    def test_deferred_incomplete_recoverable_or_foreign_epoch_still_blocks(self):
        # Resolve the very module that the host imports lazily. Package
        # attributes can outlive a sys.modules patch from another test.
        continuity = importlib.import_module("scripts.rc6_deferred_deploy_continuity")
        custody = importlib.import_module("scripts.rc6_deferred_incomplete_custody")
        manager = host.Host.__new__(host.Host)
        manager.root = self.base
        manager.receipt = {"source_sha": "e"*40, "source_tree": "f"*40}
        old = {"source_sha": SHA, "source_tree": TREE, "image_id": IMAGE, "attempt": "old",
               "state": "VALIDADO_RUNTIME", "shadow_isolated": True,
               "roles": {"shadow": "1"*64, "observer": "2"*64, "dashboard": "3"*64}}
        manager.check_role = lambda _, role: {"Config": {"Env": ["POROTA_SHADOW_DEFERRED_LEARNING=true"]},
                                              "State": {"Running": True, "Restarting": False}}
        proof = {"state": "UNBRIDGED_EVIDENCE", "enabled": True, "phase": "CLOSED",
                 "unbridged": [{"source_sha": SHA, "source_tree": TREE}]}
        with patch.object(continuity, "observe", return_value=proof), \
             patch.object(custody, "plan_incomplete_custody", side_effect=ValueError("recoverable")) as plan, \
             patch.object(host.Host, "deferred_image_custody") as image:
            with self.assertRaisesRegex(host.Hold, "DEFERRED_LEARNING_CONTINUITY_BLOCKED"):
                manager.deferred_preflight(old)
            plan.assert_called_once()
            image.assert_not_called()
            proof["unbridged"][0]["source_sha"] = "9"*40
            plan.reset_mock()
            with self.assertRaisesRegex(host.Hold, "DEFERRED_LEARNING_CONTINUITY_BLOCKED"):
                manager.deferred_preflight(old)
            plan.assert_not_called()

    def test_fi_admin_requires_all_explicit_digest_inputs(self):
        self.assertIsNone(host.fi_admin_request('', '', ''))
        request = host.fi_admin_request('a'*64, '123', 'b'*64)
        self.assertEqual(request['target_sha256'], 'a'*64)
        for values in ((None, '123', 'b'*64), ('PAPER-raw', '123', 'b'*64),
                       ('a'*64, '0', 'b'*64), ('a'*64, '123', 'x'*64)):
            with self.subTest(values=values), self.assertRaisesRegex(host.Hold, 'FI_ADMIN_REQUEST_INVALID'):
                host.fi_admin_request(*values)

    def test_fi_admin_window_requires_a_real_completed_session(self):
        # 22-Dec-2026 was a Tuesday; the actual PAPER close is 17:00 ART.
        host.fi_admin_window(datetime.fromisoformat('2026-12-22T20:01:00+00:00'))
        for at in ('2026-12-22T13:00:00+00:00', '2026-12-22T13:29:00+00:00',
                   '2026-12-22T19:59:59+00:00', '2026-12-20T20:01:00+00:00',
                   '2035-12-22T20:01:00+00:00'):
            with self.subTest(at=at), self.assertRaisesRegex(host.Hold, 'FI_ADMIN_CLOSED_WINDOW_REQUIRED'):
                host.fi_admin_window(datetime.fromisoformat(at))

    def test_incomplete_admin_retirement_cannot_use_ordinary_stopped_recovery(self):
        request = host.fi_admin_request('a'*64, '123', 'b'*64)
        admin = types.SimpleNamespace(request=request, receipt={'state': 'PLAN_VALIDATED'})
        failure = {'fix_forward_ready': True}
        host.guard_fi_admin_recovery(failure, admin)
        self.assertFalse(failure['fix_forward_ready'])
        self.assertEqual(failure['fi_admin_recovery']['state'], 'ADMIN_COMMIT_UNVERIFIED')
        for completed in (None, types.SimpleNamespace(request=request, receipt={'state': 'CANCELLED_ADMIN'})):
            failure = {'fix_forward_ready': True}
            host.guard_fi_admin_recovery(failure, completed)
            self.assertEqual(failure, {'fix_forward_ready': True})

    def test_fi_admin_retirement_and_commit_are_one_writer_reservation(self):
        self._fi_admin_handoff_case()

    def test_fi_admin_rollback_if_old_owner_not_retired(self):
        self._fi_admin_handoff_case(retire=False)

    def test_fi_admin_rollback_if_fund_changed(self):
        self._fi_admin_handoff_case(fund_change=True)

    def test_fi_admin_rejects_changed_plan_before_retiring(self):
        self._fi_admin_handoff_case(plan_change=True)

    def test_fi_admin_slow_docker_observations_do_not_consume_sql_budget(self):
        self._fi_admin_handoff_case(slow_roles=True)

    def test_fi_admin_actual_sql_deadline_still_interrupts_and_rolls_back(self):
        self._fi_admin_handoff_case(slow_roles=True, sql_over_budget=True)

    def _fi_admin_handoff_case(self, *, retire=True, fund_change=False, plan_change=False,
                               slow_roles=False, sql_over_budget=False):
        database = self.base/'paper.db'
        paper_id = 'PAPER-private'
        with sqlite3.connect(database) as db:
            db.executescript("""CREATE TABLE paper_positions(paper_id TEXT, status TEXT);
                CREATE TABLE observer_state(id INTEGER, mode TEXT, real_orders_sent INTEGER);
                INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
                CREATE TABLE paper_workspace(id INTEGER, dataset_id TEXT);
                INSERT INTO paper_workspace VALUES(1,'test-dataset');
                CREATE TABLE paper_cauciones(status TEXT);
                CREATE TABLE paper_future_positions(status TEXT);
                CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT, family TEXT, state TEXT);
                CREATE TABLE mock_admin_receipt(paper_id TEXT);
                INSERT INTO paper_positions VALUES('PAPER-private', 'OPEN');
                INSERT INTO paper_family_lifecycle VALUES('fund', 'FCI', 'NAV_MARKED');""")
        before = host.database_snapshot(database)
        current = {'source_sha': SHA, 'source_tree': TREE, 'attempt': 'old', 'roles': {'observer': 'dummy'}}
        successor = {'source_sha': 'f'*40, 'source_tree': 'e'*40, 'attempt': 'next'}
        predecessor = host.NativeFundTransfer(None, current, successor)
        state = {'Running': True, 'Restarting': False}
        monotonic = [100.0]

        def role_check(*_):
            if slow_roles:
                monotonic[0] += 4.0  # individually bounded Docker work, not SQL
            return {'State': state}

        manager = types.SimpleNamespace(check_role=role_check)
        request = host.fi_admin_request(hashlib.sha256(paper_id.encode()).hexdigest(), '123', 'd'*64)
        admin = host.FiAdminCancellation(manager, predecessor, request)
        proof = {'receipt_sha256': 'c'*64, 'state': 'CANCELLED_ADMIN',
                 'sell_simulated_created': False, 'real_orders_sent': 0}
        count = [0]

        def actual_sql(db):
            # Force real SQLite VM progress callbacks, not a mocked timeout.
            return db.execute('WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL '
                              'SELECT i+1 FROM n WHERE i<4096) SELECT SUM(i) FROM n').fetchone()[0]

        def plan(db, target, _at):
            self.assertEqual(target, paper_id)
            self.assertTrue(db.in_transaction)
            count[0] += 1
            if slow_roles:
                self.assertEqual(actual_sql(db), 8390656)
            return {'plan_sha256': 'e'*64 if plan_change and count[0] > 1 else 'd'*64}

        def cancel(db, target, _at, authority, *, expected_plan_sha256):
            self.assertTrue(db.in_transaction)
            self.assertEqual(expected_plan_sha256, 'd'*64)
            self.assertEqual(authority['paper_id'], target)
            self.assertFalse(state['Running'])
            with sqlite3.connect(database, timeout=0) as concurrent:
                with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'):
                    concurrent.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE paper_positions SET status='CANCELLED_ADMIN' WHERE paper_id=?", (target,))
            db.execute('INSERT INTO mock_admin_receipt VALUES(?)', (target,))
            if sql_over_budget:
                monotonic[0] += 3.01  # actual SQL stage exceeded, independent of role inspections
            if slow_roles:
                self.assertEqual(actual_sql(db), 8390656)
            if fund_change:
                db.execute("UPDATE paper_family_lifecycle SET state='REDEEMED'")
            proof.update(authority=authority, plan_sha256=expected_plan_sha256)
            return proof

        def validate(db, target):
            self.assertIsNotNone(db.execute('SELECT 1 FROM mock_admin_receipt WHERE paper_id=?', (target,)).fetchone())
            return proof

        module = importlib.import_module('rc6_fixed_income_admin_cancel')
        journal = [{'event': 'fund-prefix'}]
        prefix = host._fund_digest(journal)

        def fund_handoff(_db, _at, *, predecessor, transfer_receipt=None):
            predecessor.prefixes = (('fund', len(journal), prefix),)
            return 1

        with patch.object(module, 'plan_open_fi_admin_cancel', plan), \
                patch.object(module, 'cancel_open_fi_position', cancel), \
                patch.object(module, 'validate_cancellation', validate), \
                patch.object(host, 'fi_admin_window'), patch.object(predecessor, 'verify_owner'), \
                patch.object(host, 'pending_native_fund_handoff', side_effect=fund_handoff), \
                patch.object(host, '_fund_chain', return_value=(None, None, journal)), \
                patch.object(host.time, 'monotonic', side_effect=lambda: monotonic[0]):
            with host.paper_exit_handoff(database, before, allow_native_fund_handoff=True,
                    predecessor=predecessor, fi_admin=admin, read_only=True):
                pass
            self.assertEqual(admin.receipt['state'], 'PLAN_VALIDATED')

            def complete():
                with host.paper_exit_handoff(database, before, allow_native_fund_handoff=True,
                        predecessor=predecessor, fi_admin=admin):
                    with sqlite3.connect(database, timeout=0) as concurrent:
                        with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'):
                            concurrent.execute('BEGIN IMMEDIATE')
                    if retire:
                        state['Running'] = False

            if not retire or fund_change or plan_change or sql_over_budget:
                error = ('FI_ADMIN_RETIREMENT_UNVERIFIED' if not retire else
                         host._FUND_LEDGER if fund_change else
                         'PAPER_EXIT_CONTINUITY_LEDGER_UNVERIFIED' if sql_over_budget else 'FI_ADMIN_PLAN_CHANGED')
                with self.assertRaisesRegex(host.Hold, error) as stopped:
                    complete()
                if sql_over_budget:
                    diagnostics = host.failure_evidence(stopped.exception)['paper_exit_sqlite_failure']
                    self.assertEqual(diagnostics['stage'], 'FI_ADMIN_COMMIT')
                    self.assertEqual(diagnostics['sqlite_errorname'], 'SQLITE_INTERRUPT')
                with sqlite3.connect(database) as db:
                    self.assertEqual(db.execute('SELECT status FROM paper_positions').fetchone()[0], 'OPEN')
                    self.assertEqual(db.execute('SELECT state FROM paper_family_lifecycle').fetchone()[0], 'NAV_MARKED')
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM mock_admin_receipt').fetchone()[0], 0)
                self.assertEqual(admin.receipt['state'], 'PLAN_VALIDATED')
            else:
                complete()
                admin.confirm(database)
                self.assertEqual(admin.receipt['state'], 'CANCELLED_ADMIN')
                self.assertTrue(admin.receipt['verified_after_start'])
                self.assertNotIn(paper_id, json.dumps(admin.receipt))
                self.assertTrue(admin.receipt['fund_prefixes_unchanged_at_commit'])

    def test_performance_ingestion_is_not_an_expected_running_child(self):
        """Exact eight include singleton Gateway, never re-arm Performance."""
        self.assertNotIn("performance", host.CONTROLLER_CHILDREN)
        self.assertEqual(len(host.CONTROLLER_CHILDREN), 8)
        self.assertIn("ppi_gateway", host.CONTROLLER_CHILDREN)

    def test_isolated_shadow_requires_no_network_or_credentials_and_relative_cpu(self):
        operator = self.base / "operator"
        item = container_fixture(self.base, operator, "shadow", shadow_isolated=True)
        params = dict(role="shadow", image_id=IMAGE, source_sha=SHA, source_tree=TREE,
                      attempt="next", root=self.base, operator=operator, shadow_isolated=True)
        self.assertEqual(host.validate_container(item, **params), item["Id"])
        for scope, key, value, reason in (
                ("HostConfig", "NetworkMode", "private", "RUNTIME_ISOLATION"),
                ("HostConfig", "NanoCpus", 1_000_000_000, "RUNTIME_RESOURCE_POLICY"),
                ("HostConfig", "Memory", 1024**3, "RUNTIME_RESOURCE_POLICY"),
                ("HostConfig", "CpuShares", 1024, "RUNTIME_RESOURCE_POLICY"),
                ("Config", "Env", item["Config"]["Env"] + ["TELEGRAM_BOT_TOKEN=ci-not-real"],
                 "SHADOW_CREDENTIAL_BOUNDARY")):
            with self.subTest(key=key), self.assertRaisesRegex(host.Hold, reason):
                invalid = copy.deepcopy(item)
                invalid[scope][key] = value
                host.validate_container(invalid, **params)

    def test_resource_observation_rejects_effective_caps_and_unproven_worker(self):
        rows = {role: {"cpu_max": "max 100000", "memory_max": "max", "cpu_weight": weight}
                for role, weight in (("observer", 40), ("dashboard", 20), ("shadow", 10))}
        rows["shadow"]["worker"] = {"pid": 8, "pid_alive": True, "state": "RUNNING"}
        host.validate_resource_evidence(rows)
        with self.assertRaisesRegex(host.Hold, "RUNTIME_EFFECTIVE_RESOURCE_POLICY"):
            host.validate_resource_evidence({**rows, "observer": {**rows["observer"], "cpu_max": "100000 100000"}})
        with self.assertRaisesRegex(host.Hold, "RUNTIME_EFFECTIVE_CPU_WEIGHTS"):
            host.validate_resource_evidence({**rows, "observer": {**rows["observer"], "cpu_weight": 10}})
        with self.assertRaisesRegex(host.Hold, "SHADOW_WORKER_UNVERIFIED"):
            host.validate_resource_evidence({**rows, "shadow": {**rows["shadow"], "worker": {}}})

    def test_compose_offers_the_full_host_and_isolates_shadow_from_network(self):
        import yaml

        manifest = Path(host.__file__).resolve().parents[1] / "compose.rootless.yml"
        services = yaml.safe_load(manifest.read_text())["services"]
        self.assertEqual(set(services), set(host.runtime_roles({"shadow_isolated": True})))
        for role, config in services.items():
            self.assertEqual(config["cpu_shares"], host.CPU_SHARES[role])
            self.assertFalse({"cpus", "cpu_quota", "cpuset", "mem_limit", "memswap_limit"} & config.keys())
            self.assertEqual(config["image"], services["observer"]["image"])
        self.assertEqual(services["shadow"]["command"], list(host.SHADOW_COMMAND))
        self.assertEqual(services["shadow"]["network_mode"], "none")
        self.assertFalse(any(volume["target"].startswith("/run/secrets/")
                             for volume in services["shadow"]["volumes"]))

    def test_iol_preopen_observes_configured_pool_before_trading_and_preserves_registry(self):
        from rc6_iol_market_gateway import IOLGatewayClient
        from rc6_readonly_unix_transport import ReadOnlyUnixFeedServer

        current = {"owner_pid": 120, "authenticated": False, "wire_attempts": 0,
                   "registered_clients": {"scanner": {"pid": 121, "proc_starttime": "1000"},
                                          "exit_reader": {"pid": 122, "proc_starttime": "1000"}}}
        for stream_state, flag, expected in (
                ("WAITING_FOR_SESSION", {"trade_stream_configured": True}, True),
                ("SUBSCRIBED", {"trade_stream_configured": False}, False),
                ("WAITING_FOR_SCANNER", {}, True)):
            with self.subTest(stream_state=stream_state), \
                 patch.object(IOLGatewayClient, "owner_status",
                              return_value={**current, **flag, "trade_stream_state": stream_state}), \
                 patch.object(ReadOnlyUnixFeedServer, "process_starttime", return_value="1000"):
                result = host.observe_iol_owner(self.base / "paper.db")
                self.assertIs(result["trade_stream_configured"], expected)
                self.assertEqual(result["registered"], {"scanner": 121, "exit_reader": 122})
                self.assertIs(result["authenticated"], False)

    def test_cli_custody_failure_returns_one_and_its_existing_reason(self):
        stream = io.StringIO()
        with patch.object(host, "Host", side_effect=host.Hold("NONROOT_SSH_IDENTITY_REQUIRED")), \
             redirect_stdout(stream):
            code = host.main(["inspect"])
        self.assertEqual(code, 1)
        receipt = json.loads(stream.getvalue())
        self.assertEqual(receipt["phase"], "IDENTITY")
        self.assertEqual(receipt["failure_signature"], "NONROOT_SSH_IDENTITY_REQUIRED")

    def test_cli_unknown_failure_does_not_leak_exception_details(self):
        stream = io.StringIO()
        with patch.object(host, "Host", side_effect=ValueError("PRIVATE_HOST_CREDENTIAL")), \
             redirect_stdout(stream):
            code = host.main(["inspect"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stream.getvalue())["failure_signature"], "UNCLASSIFIED_HOST_FAILURE")
        self.assertNotIn("PRIVATE_HOST_CREDENTIAL", stream.getvalue())

    def test_rootful_daemon_is_refused_even_at_expected_socket(self):
        identity = host.Identity(1000, 1000, "porotaadmin", self.base)
        info = {"SecurityOptions": ["name=seccomp"], "CgroupVersion": "2",
                "CgroupDriver": "systemd", "DockerRootDir": str(identity.store), "ID": "daemon",
                "Driver": "overlay2", "DriverStatus": [["Backing Filesystem", "extfs"]]}
        with self.assertRaisesRegex(host.Hold, "ROOTLESS_DAEMON_REQUIRED"):
            host.validate_daemon(info, identity)

    def test_wrong_store_or_cgroup_is_rejected(self):
        identity = host.Identity(1000, 1000, "porotaadmin", self.base)
        info = {"SecurityOptions": ["name=rootless"], "CgroupVersion": "2",
                "CgroupDriver": "systemd", "DockerRootDir": str(identity.store), "ID": "daemon",
                "Driver": "overlay2", "DriverStatus": [["Backing Filesystem", "extfs"]]}
        self.assertEqual(host.validate_daemon(info, identity), "daemon")
        for key, value in (("DockerRootDir", "/var/lib/docker"), ("CgroupVersion", "1"),
                           ("CgroupDriver", "cgroupfs")):
            wrong = dict(info, **{key: value})
            with self.subTest(key=key), self.assertRaises(host.Hold):
                host.validate_daemon(wrong, identity)

    def test_classic_store_is_required_except_during_bounded_bootstrap_identity_check(self):
        identity = host.Identity(1000, 1000, "porotaadmin", self.base)
        info = {"SecurityOptions": ["name=rootless"], "CgroupVersion": "2", "CgroupDriver": "systemd",
                "DockerRootDir": str(identity.store), "ID": "daemon", "Driver": "overlayfs",
                "DriverStatus": [["driver-type", "io.containerd.snapshotter.v1"]]}
        with self.assertRaisesRegex(host.Hold, "ROOTLESS_CLASSIC_IMAGE_STORE_REQUIRED"):
            host.validate_daemon(info, identity)
        self.assertEqual(host.validate_daemon(info, identity, classic_store=False), "daemon")
        for change in ({"SecurityOptions": []}, {"DockerRootDir": "/var/lib/docker"}, {"CgroupVersion": "1"}):
            with self.subTest(change=change), self.assertRaises(host.Hold):
                host.validate_daemon(dict(info, **change), identity, classic_store=False)

    def test_effective_mapping_must_map_only_namespace_root_to_ssh_user(self):
        host.validate_zero_mapping("0 1000 1\n1 231072 65536\n", 1000)
        for value in ("0 0 4294967295\n", "0 1001 1\n1 231072 65536\n",
                      "0 1000 2\n1 231072 65536\n", "0 1000 1\n0 231072 65536\n",
                      "0 1000 1\n1 1000 65536\n", "0 1000 1\n1 10000 65536\n", "garbage"):
            with self.subTest(value=value), self.assertRaises(host.Hold):
                host.validate_zero_mapping(value, 1000)
        with self.assertRaisesRegex(host.Hold, "UID_MAPPING_HOST_IDENTITY_COLLISION"):
            host.validate_zero_mapping("0 1000 1\n1 231072 65536\n", 1000, forbidden_ids=[231090])

    def test_limits_must_be_effectively_enforced_inside_namespace(self):
        valid = {"cpu": "25000 100000", "memory": str(128 * 1024**2), "pids": "16"}
        host.validate_effective_limits(valid, memory=128 * 1024**2, pids=16, nanocpus=250_000_000)
        for key, value in (("cpu", "max 100000"), ("cpu", "100000 100000"), ("memory", "max"), ("pids", "512")):
            with self.subTest(key=key), self.assertRaisesRegex(host.Hold, "EFFECTIVE_CGROUP_LIMITS_REQUIRED"):
                host.validate_effective_limits(dict(valid, **{key: value}), memory=128 * 1024**2,
                                               pids=16, nanocpus=250_000_000)

    def test_runtime_config_reuses_frozen_paper_and_strips_dashboard_provider_secrets(self):
        observer, dashboard = host.runtime_environments(
            {"TELEGRAM_BOT_TOKEN": "private", "PAPER_MAX_OPEN_POSITIONS": "999"},
            {"DASHBOARD_ACCESS_TOKEN": "auth", "PPI_TOKEN": "must-not-copy", "PYTHONPATH": "/evil"},
            SHA, TREE)
        self.assertEqual(observer["PAPER_MAX_OPEN_POSITIONS"], "5")
        self.assertEqual(observer["PAPER_V17_DB_PATH"], "/app/data/paper_v17/observer_v17.db")
        self.assertEqual(observer["REAL_ORDER_CAPABILITY"], "BLOCKED")
        self.assertNotIn("POROTA_FI_HISTORICAL_PAPER_SALE", observer)
        self.assertEqual(observer["POROTA_RC6_MARKET_PROVIDER"], "IOL_REST")
        self.assertEqual(dashboard["DASHBOARD_OPERATION_MODE"], "PRODUCTION_PAPER")
        self.assertEqual(observer["PAPER_T1_FULL_DATE_RELEASE"], dashboard["PAPER_T1_FULL_DATE_RELEASE"])
        self.assertEqual(dashboard["PAPER_T1_FULL_DATE_RELEASE"], "true")
        self.assertEqual(dashboard["DASHBOARD_ACCESS_TOKEN"], "auth")
        self.assertNotIn("PPI_TOKEN", dashboard)
        self.assertNotIn("TELEGRAM_BOT_TOKEN", dashboard)
        self.assertNotIn("PYTHONPATH", dashboard)
        self.assertNotIn("POROTA_FI_HISTORICAL_PAPER_SALE", dashboard)

    def test_new_release_cannot_select_a_retired_provider(self):
        for provider in ("PPI", "", None, "UNKNOWN"):
            with self.subTest(provider=provider), self.assertRaisesRegex(host.Hold, "RELEASE_MARKET_PROVIDER_INVALID"):
                host.runtime_environments({}, {"DASHBOARD_ACCESS_TOKEN": "auth"}, SHA, TREE, provider=provider)

    def test_iol_release_mounts_only_its_minimal_readonly_secret(self):
        config = {"PPI_API_KEY": "legacy", "IOL_PASSWORD": "literal$()!", "IOL_USERNAME": "fixture",
                  "IOL_ENABLED": "true"}
        observer, dashboard = host.runtime_environments(config, {"DASHBOARD_ACCESS_TOKEN": "auth"}, SHA, TREE,
                                                         provider="IOL_REST")
        self.assertEqual(observer.get("POROTA_IOL_REST_CONFIG"), host.IOL_CREDENTIAL_MOUNT)
        self.assertNotIn("POROTA_IOL_REST_CONFIG", dashboard)
        for env in (observer, dashboard):
            self.assertEqual(env["POROTA_RC6_MARKET_PROVIDER"], "IOL_REST")
            self.assertTrue(config.keys().isdisjoint(env))
            self.assertFalse(any(key.startswith(host.RETIRED_PROVIDER_ENV_PREFIXES) for key in env))
            self.assertEqual({k: v for k, v in env.items() if k.startswith("POROTA_ARCHIVE_HISTORY_")},
                             host.ARCHIVE_LOCAL_HISTORY)
        attempts = self.base / "attempts"
        (attempts / "next").mkdir(parents=True, mode=0o700)
        secret = attempts / "next" / host.IOL_CREDENTIALS_FILE
        host.write_iol_credentials(secret, config)
        self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
        self.assertEqual(host.parse_env(secret.read_text()), {k: v for k, v in config.items() if k.startswith("IOL_")})

        operator = self.base / "operator"
        item = container_fixture(self.base, operator, "observer")
        item["Config"]["Env"] = [f"{key}={value}" for key, value in observer.items()]
        def validate():
            return host.validate_container(item, role="observer", image_id=IMAGE, source_sha=SHA, source_tree=TREE,
                attempt="next", root=self.base, operator=operator, market_provider="IOL_REST", attempts=attempts)
        with self.assertRaisesRegex(host.Hold, "RUNTIME_STORAGE_MISMATCH"):
            validate()
        item["Mounts"][-1].update(Destination=host.IOL_CREDENTIAL_MOUNT, Source=str(secret))
        self.assertEqual(validate(), "1" * 64)
        item["Config"]["Env"].append("POROTA_PPI_DIRECT_REST_RECOVERY=1")
        with self.assertRaisesRegex(host.Hold, "RUNTIME_PROVIDER_CREDENTIALS_BOUNDARY"):
            validate()

    def test_exact_predecessor_archive_environment_is_read_only_compatibility(self):
        source, tree, image, attempt = host._PREDECESSOR_ARCHIVE_IDENTITY
        identity = dict(source_sha=source, source_tree=tree, image_id=image, attempt=attempt)
        predecessor = dict(host._PREDECESSOR_ARCHIVE_ENV)
        current = dict(host.ARCHIVE_LOCAL_HISTORY)
        self.assertTrue(host._validate_archive_environment(predecessor, **identity))
        self.assertFalse(host._validate_archive_environment(current, **identity))
        for key, value in (("source_sha", SHA), ("source_tree", TREE), ("image_id", IMAGE),
                           ("attempt", "next")):
            revised = dict(identity, **{key: value})
            self.assertFalse(host._validate_archive_environment(predecessor, **revised))
            self.assertTrue(host._validate_archive_environment(current, **revised))
        self.assertFalse(host._validate_archive_environment(
            dict(predecessor, PPI_API_KEY="ci-not-real"), **identity))
        self.assertFalse(host._validate_archive_environment(
            dict(current, PAPER_PPI_CALL_BUDGET_SECONDS="2"), **dict(identity, attempt="next")))
        self.assertFalse(host._validate_archive_environment(
            dict(current, POROTA_ARCHIVE_HISTORY_EVIDENCE_ROOT="/elsewhere"), **dict(identity, attempt="next")))

    def test_iol_nominal_market_policy_pins_reach_only_the_observer(self):
        values = {"POROTA_FI_EVIDENCE_MANIFEST_SHA256": "a" * 64,
                  "POROTA_FI_IOL_MARKET_POLICY_SHA256": "b" * 64,
                  "POROTA_FI_EVIDENCE_DIRECTORY": "/unsupported/mount"}
        observer, dashboard = host.runtime_environments(
            values, {"DASHBOARD_ACCESS_TOKEN": "auth"}, SHA, TREE, provider="IOL_REST")
        self.assertEqual(observer["POROTA_FI_EVIDENCE_MANIFEST_SHA256"], "a" * 64)
        self.assertEqual(observer["POROTA_FI_IOL_MARKET_POLICY_SHA256"], "b" * 64)
        self.assertNotIn("POROTA_FI_EVIDENCE_DIRECTORY", observer)
        self.assertTrue(values.keys().isdisjoint(dashboard))

    def test_iol_closed_market_health_does_not_accept_ppi_session(self):
        now = datetime.now(timezone.utc)
        row = {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "NOT_ATTEMPTED",
               "process_state": "WAITING_MARKET", "session_state": "MARKET_CLOSED", "heartbeat_at": now.isoformat()}
        self.assertEqual(host.classify_runtime(row, now=now, started=now, provider="IOL_REST")["status"], "READY")
        with self.assertRaisesRegex(host.Hold, "IOL_RELEASE_PPI_ACCESS_DETECTED"):
            host.classify_runtime(dict(row, ppi_auth="OK"), now=now, started=now, provider="IOL_REST")

    def test_iol_open_rate_hold_keeps_runtime_available_and_other_degradation_blocking(self):
        now = datetime.now(timezone.utc)
        row = {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "NOT_ATTEMPTED",
               "process_state": "DEGRADED", "session_state": "MARKET_OPEN", "heartbeat_at": now.isoformat()}
        cycle = " instrumentos actualizados de 540 elegibles; rotación activa; operaciones solo simuladas."
        hold = ": observación sin nuevas aperturas PAPER. "
        for reason in ("IOL_GATEWAY_RATE_HOLD", "IOL_HTTP_429"):
            for counts in ("0/20", "4/20"):
                with self.subTest(reason=reason, counts=counts):
                    observed = dict(row, detail=reason + hold + counts + cycle)
                    self.assertEqual(host.classify_runtime(observed, now=now, started=now, provider="IOL_REST"),
                                     {"status": "READY", "source_alert": "AMBER_IOL_READ_LIMIT"})
        for detail in (
            "CAUCION_LEDGER_INVALID" + hold + "0/20" + cycle,
            "IOL_HTTP_401" + hold + "0/20" + cycle,
            "IOL_GATEWAY_RATE_HOLD" + hold + "0/0" + cycle,
            "IOL_GATEWAY_RATE_HOLD" + hold + "21/20" + cycle,
            "IOL_GATEWAY_RATE_HOLD",
        ):
            with self.subTest(detail=detail), self.assertRaisesRegex(host.Hold, "IOL_RUNTIME_UNCLASSIFIED_DEGRADED"):
                host.classify_runtime(dict(row, detail=detail), now=now, started=now, provider="IOL_REST")
        with self.assertRaisesRegex(host.Hold, "PAPER_RUNTIME_SAFETY"):
            host.classify_runtime(dict(row, real_orders_sent=1,
                                       detail="IOL_GATEWAY_RATE_HOLD" + hold + "0/20" + cycle),
                                  now=now, started=now, provider="IOL_REST")

    def test_real_configuration_is_refused_before_any_command(self):
        for values in ({"ALLOW_REAL_ORDERS": "true"}, {"REAL_ORDER_CAPABILITY": "ENABLED"},
                       {"EXECUTION_MODE": "REAL"}):
            with self.subTest(values=values), self.assertRaisesRegex(host.Hold, "REAL_ORDERS_CONFIG"):
                host.runtime_environments(values, {"DASHBOARD_ACCESS_TOKEN": "x"}, SHA, TREE)

    def test_environment_duplicates_and_control_characters_are_not_silently_overridden(self):
        for value in ("A=x\nA=y", "A=x\x00", "export A=foo", "bad line"):
            with self.subTest(value=value), self.assertRaises(host.Hold):
                host.parse_env(value)
        self.assertEqual(host.parse_env("# hi\nA='literal$()'\n"), {"A": "literal$()"})

    def test_missing_database_is_never_initialized(self):
        path = self.base / "absent.db"
        with self.assertRaisesRegex(host.Hold, "DATABASE_REQUIRED"):
            host.database_snapshot(path)
        self.assertFalse(path.exists())

    def test_database_snapshot_is_read_only_and_rejects_nonzero_real_orders(self):
        path = self.base / "observer_v17.db"
        with sqlite3.connect(path) as connection:
            connection.executescript("CREATE TABLE observer_state(id,mode,real_orders_sent);"
                                     "INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);"
                                     "CREATE TABLE paper_workspace(id,dataset_id);"
                                     "INSERT INTO paper_workspace VALUES(1,'dataset-a');")
        before = path.read_bytes()
        snapshot = host.database_snapshot(path)
        self.assertEqual(snapshot["real_orders_sent"], 0)
        self.assertEqual(snapshot["inode"], path.stat().st_ino)
        self.assertEqual(path.read_bytes(), before)
        with sqlite3.connect(path) as connection:
            connection.execute("UPDATE observer_state SET real_orders_sent=1")
        with self.assertRaisesRegex(host.Hold, "PAPER_DATABASE_SAFETY"):
            host.database_snapshot(path)

    def test_database_symlinks_and_hardlinks_are_refused(self):
        path = self.base / "data.db"
        path.write_bytes(b"data")
        alias = self.base / "alias.db"
        alias.symlink_to(path)
        with self.assertRaises(host.Hold):
            host.database_snapshot(alias)
        alias.unlink()
        os.link(path, alias)
        with self.assertRaises(host.Hold):
            host.database_snapshot(path)

    def test_user_lock_excludes_parallel_writer_and_rejects_alias(self):
        path = self.base / "deploy.lock"
        with host.user_lock(path):
            with self.assertRaisesRegex(host.Hold, "OWNER_BUSY"):
                with host.user_lock(path):
                    self.fail("second writer entered")
        alias = self.base / "alias.lock"
        alias.symlink_to(path)
        with self.assertRaises(host.Hold):
            with host.user_lock(alias):
                self.fail("symlink lock entered")

    def test_promotion_lock_waits_for_a_shared_scheduler_reader(self):
        path = self.base / "deploy.lock"
        path.touch(mode=0o600)
        with path.open("rb") as scheduler:
            host.fcntl.flock(scheduler, host.fcntl.LOCK_SH)

            def finish_scheduler(_seconds):
                host.fcntl.flock(scheduler, host.fcntl.LOCK_UN)

            with patch.object(host.time, "sleep", side_effect=finish_scheduler) as pause:
                with host.user_lock(path, wait_seconds=1):
                    with self.assertRaises(BlockingIOError):
                        host.fcntl.flock(scheduler, host.fcntl.LOCK_SH | host.fcntl.LOCK_NB)
                pause.assert_called_once()
            host.fcntl.flock(scheduler, host.fcntl.LOCK_SH | host.fcntl.LOCK_NB)

    def test_promotion_lock_wait_expires_without_entering_transaction(self):
        path = self.base / "deploy.lock"
        path.touch(mode=0o600)
        with path.open("rb") as scheduler:
            host.fcntl.flock(scheduler, host.fcntl.LOCK_SH)
            with patch.object(host.time, "monotonic", side_effect=[100, 101]):
                with self.assertRaisesRegex(host.Hold, "OWNER_BUSY"):
                    with host.user_lock(path, wait_seconds=1):
                        self.fail("promotion entered while the scheduler still held the lock")

    def test_evidence_json_crosses_former_character_boundary_without_truncation(self):
        identity = host.Identity(1000, 1000, "porotaadmin", self.base)
        for n in (1048575, 1048576, 1048577, 12263309):
            payload = '{"dato":"' + "á" * (n - 11) + '"}'
            self.assertEqual(len(payload), n)
            def call(cmd, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, payload, "")
            docker = host.Docker(identity, run=call)
            self.assertEqual(docker.json("container", "exec", "test")["dato"], "á" * (n - 11))
        payload = payload[:-1]
        with self.assertRaisesRegex(host.Hold, "JSON_EVIDENCE_INVALID"):
            docker.json("container", "exec", "test")
        payload = None
        with self.assertRaisesRegex(host.Hold, "DOCKER_RESPONSE_INVALID"):
            docker.call("container", "exec", "test")

    def test_docker_calls_always_pin_private_socket_without_ambient_context(self):
        calls = []
        def command(args, **kwargs):
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, "{}", "")
        identity = host.Identity(1000, 1000, "porotaadmin", self.base)
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://foreign", "DOCKER_CONTEXT": "evil"}):
            host.Docker(identity, run=command).call("info", "--format", "{{json .}}")
        args, kwargs = calls[0]
        self.assertEqual(args[:3], ("/usr/bin/docker", "--host", "unix:///run/user/1000/porota-rc6-docker.sock"))
        self.assertNotIn("DOCKER_CONTEXT", kwargs["env"])
        self.assertNotIn("tcp://foreign", str(kwargs))
        self.assertNotIn("sudo", args)

    def test_compose_uses_source_sibling_of_strict_release_directory(self):
        stage = self.base / "stage"
        release_dir = stage / "release"
        source = stage / "source"
        release_dir.mkdir(parents=True)
        source.mkdir()
        compose = source / "compose.rootless.yml"
        compose.write_text("services: {}\n")
        identity = host.Identity(os.getuid(), os.getgid(), "test", self.base)
        manager = host.Host(self.base, identity)
        manager.receipt["attempt"] = "23-1"
        with patch.object(manager.docker, "call", return_value="") as command:
            manager.compose(release_dir, self.base, "create", "--no-build", "--pull", "never")
        self.assertIn(compose, command.call_args.args)
        self.assertNotIn(release_dir / "source/compose.rootless.yml", command.call_args.args)
        self.assertIsNone(host.ATTEMPT.fullmatch("ABC"))

    def test_docker_failure_keeps_exit_identity_without_command_or_output(self):
        identity = host.Identity(1000, 1000, "porotaadmin", self.base)
        def failed(command, **kwargs):
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            return subprocess.CompletedProcess(command, 37, "private-stdout", "private-stderr")
        docker = host.Docker(identity, run=failed)
        for command, operation in ((('image', 'load', '--input', '/private-path'), 'IMAGE_LOAD'),
                                   (('private-verb', 'private-argument'), 'OTHER')):
            with self.subTest(operation=operation), self.assertRaisesRegex(host.Hold, "DOCKER_COMMAND_FAILED") as caught:
                docker.call(*command)
            evidence = getattr(caught.exception, "public_details", {})
            self.assertEqual(evidence, {"docker_failure": {
                "operation": operation, "result": "EXIT_NONZERO", "returncode": 37}})
            self.assertNotIn("private-", json.dumps(evidence))

    def test_docker_unavailable_distinguishes_timeout_without_exception_text(self):
        identity = host.Identity(1000, 1000, "porotaadmin", self.base)
        failures = ((subprocess.TimeoutExpired(['private-command'], 1, output='private-output'), 'TIMEOUT'),
                    (OSError('private-system-message'), 'UNAVAILABLE'))
        for error, result in failures:
            def failed(*_args, **_kwargs):
                raise error
            with self.subTest(result=result), self.assertRaisesRegex(host.Hold, "DOCKER_COMMAND_UNAVAILABLE") as caught:
                host.Docker(identity, run=failed).call('container', 'exec', 'private-cid', 'private-command')
            evidence = getattr(caught.exception, "public_details", {})
            self.assertEqual(evidence, {"docker_failure": {
                "operation": "CONTAINER_EXEC", "result": result, "returncode": None}})
            self.assertNotIn("private-", json.dumps(evidence))

    def test_probe_cleanup_cannot_replace_a_docker_or_identity_failure(self):
        identity = host.Identity(1000, 1000, "porotaadmin", self.base)
        for primary in ('PROBE_NOT_RUNNING', 'DOCKER_COMMAND_FAILED'):
            inspections = []
            def command(args, **_kwargs):
                operation = args[3:5]
                if operation == ('container', 'create'):
                    return subprocess.CompletedProcess(args, 0, 'a' * 64, '')
                if operation == ('container', 'start'):
                    return subprocess.CompletedProcess(args, 17 if primary == 'DOCKER_COMMAND_FAILED' else 0,
                                                       'private-start-output', '')
                if operation == ('container', 'inspect'):
                    inspections.append(True)
                    if primary == 'PROBE_NOT_RUNNING' and len(inspections) == 1:
                        return subprocess.CompletedProcess(args, 0, json.dumps([
                            {'Id': 'a' * 64, 'Image': IMAGE, 'State': {'Running': False}}]), '')
                    return subprocess.CompletedProcess(args, 29, 'private-cleanup-output', '')
                self.fail(f'Unexpected operation: {operation}')
            manager = host.Host(self.base, identity, host.Docker(identity, run=command))
            with self.subTest(primary=primary), self.assertRaisesRegex(host.Hold, primary) as caught:
                manager.effective_mapping_probe(IMAGE, 'next')
            if primary == 'DOCKER_COMMAND_FAILED':
                self.assertEqual(getattr(caught.exception, 'public_details', {}).get('docker_failure'),
                                 {'operation': 'CONTAINER_START', 'result': 'EXIT_NONZERO', 'returncode': 17})
            self.assertEqual(manager.receipt.get('probe_cleanup_failure'), {
                'failure_signature': 'DOCKER_COMMAND_FAILED',
                'docker_failure': {'operation': 'CONTAINER_INSPECT', 'result': 'EXIT_NONZERO', 'returncode': 29}})
            self.assertNotIn('private-', json.dumps(manager.receipt))

    def test_disk_requirement_preserves_executable_policy_formula(self):
        release = {"image_size_bytes": 200,
                   "members": {"porota-predeploy-image.tar.gz": {"bytes": 100},
                               "porota-deploy-bundle-v2.tgz": {"bytes": 30}}}
        self.assertEqual(host.required_free_bytes(release), 2147483648 + 100 + 400 + 60)

    def test_cleanup_refuses_candidate_referenced_by_any_container(self):
        class Commands:
            def __init__(self):
                self.calls = []
            def call(self, *args, **kwargs):
                self.calls.append(args)
                if args[:2] == ("container", "ls"):
                    return "f" * 64 + "\n"
                if args[:2] == ("container", "inspect"):
                    return json.dumps([{"Image": IMAGE}])
                raise AssertionError(args)
        docker = Commands()
        self.assertEqual(host.remove_unreferenced_image(docker, IMAGE), "RETAINED_REFERENCED")
        self.assertFalse(any(c[:2] == ("image", "rm") for c in docker.calls))

    def test_ambiguous_inspect_blocks_image_cleanup(self):
        class Commands:
            def call(self, *args, **kwargs):
                if args[:2] == ("container", "ls"):
                    return "f" * 64
                return "not-json"
        with self.assertRaises(host.Hold):
            host.remove_unreferenced_image(Commands(), IMAGE)

    def test_runtime_readiness_requires_new_fresh_heartbeat_and_known_paper_state(self):
        self.assertTrue(hasattr(host, "classify_runtime"), "runtime postflight must exist")
        now = datetime.now(timezone.utc)
        row = {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "OK",
               "process_state": "WAITING_MARKET", "session_state": "CLOSED",
               "heartbeat_at": now.isoformat(), "last_market_data_at": None, "detail": ""}
        self.assertEqual(host.classify_runtime(row, now=now, started=now - timedelta(seconds=1))["status"], "READY")
        self.assertEqual(host.classify_runtime(row, now=now, started=now + timedelta(seconds=1))["status"], "PENDING")
        row["process_state"] = "STARTING"
        self.assertEqual(host.classify_runtime(row, now=now, started=now)["status"], "PENDING")
        row["heartbeat_at"] = (now - timedelta(seconds=121)).isoformat()
        self.assertEqual(host.classify_runtime(row, now=now, started=now)["status"], "PENDING")
        for counter in (None, 1, "0"):
            row["real_orders_sent"] = counter
            with self.subTest(counter=counter), self.assertRaisesRegex(host.Hold, "PAPER_RUNTIME_SAFETY"):
                host.classify_runtime(row, now=now, started=now)

    def test_known_provider_outage_is_amber_but_unknown_degradation_is_rejected(self):
        self.assertTrue(hasattr(host, "classify_runtime"), "runtime postflight must exist")
        now = datetime.now(timezone.utc)
        row = {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "ERROR",
               "process_state": "DEGRADED", "session_state": "BOOT_PPI_LOGIN",
               "heartbeat_at": now.isoformat(), "detail": "Login local bloqueado por interlock persistente."}
        result = host.classify_runtime(row, now=now, started=now)
        self.assertEqual(result, {"status": "READY", "source_alert": "AMBER_PPI_LOGIN_UNAVAILABLE"})
        row["detail"] = "CAUCION_LEDGER_INVALID"
        with self.assertRaisesRegex(host.Hold, "RUNTIME_UNCLASSIFIED_DEGRADED"):
            host.classify_runtime(row, now=now, started=now)

    def test_empty_ready_scanner_receipt_classifies_amber_only_when_exact_and_safe(self):
        """Recovered 4ef52f9: zero eligible means data HOLD, not a dead observer.

        The resulting container health is amber, never instrument admission.
        """
        now = datetime.now(timezone.utc)
        row = {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "OK",
               "process_state": "DEGRADED", "session_state": "MARKET_OPEN",
               "heartbeat_at": now.isoformat(), "last_market_data_at": None,
               "detail": "0/0 instrumentos actualizados de 0 elegibles; rotación activa; operaciones solo simuladas."}
        self.assertEqual(
            host.classify_runtime(row, now=now, started=now),
            {"status": "READY", "source_alert": "AMBER_PPI_NO_READY_INSTRUMENTS"})
        for detail in (
            "0/1 instrumentos actualizados de 1 elegibles; rotación activa; operaciones solo simuladas.",
            "0/0 instrumentos actualizados de 1 elegibles; rotación activa; operaciones solo simuladas.",
            "CAUCION_LEDGER_INVALID: PAPER admission blocked",
            "La barrera bloqueo una ruta no permitida.",
        ):
            with self.subTest(detail=detail), self.assertRaisesRegex(
                    host.Hold, "RUNTIME_UNCLASSIFIED_DEGRADED"):
                host.classify_runtime({**row, "detail": detail}, now=now, started=now)
        for field, value in (("ppi_auth", "ERROR"), ("session_state", "MARKET_CLOSED")):
            with self.subTest(field=field), self.assertRaisesRegex(
                    host.Hold, "RUNTIME_UNCLASSIFIED_DEGRADED"):
                host.classify_runtime({**row, field: value}, now=now, started=now)
        self.assertEqual(host.classify_runtime(
            {**row, "heartbeat_at": (now - timedelta(seconds=121)).isoformat()},
            now=now, started=now - timedelta(seconds=122))["status"], "PENDING")
        with self.assertRaisesRegex(host.Hold, "PAPER_RUNTIME_SAFETY"):
            host.classify_runtime({**row, "real_orders_sent": 1}, now=now, started=now)

    def test_foreign_container_cannot_be_adopted_by_name_alone(self):
        self.assertTrue(hasattr(host, "validate_container"), "birth guard must exist")
        with self.assertRaisesRegex(host.Hold, "CONTAINER_SCOPE"):
            host.validate_container({"Id": "d" * 64, "Name": "/porota-rc6-observer-x",
                                     "Image": IMAGE, "Config": {"Labels": {}}},
                                    role="observer", image_id=IMAGE, source_sha=SHA,
                                    source_tree=TREE, attempt="x", root=self.base)

    def test_container_boundary_checks_command_mounts_image_and_hardening(self):
        valid = container_fixture(self.base, self.base / "operator", "dashboard")
        def check(value):
            return host.validate_container(value, role="dashboard", image_id=IMAGE, source_sha=SHA,
                source_tree=TREE, attempt="next", root=self.base, operator=self.base / "operator")
        self.assertEqual(check(valid), "2" * 64)
        edits = (("Image", "sha256:" + "d" * 64), ("Config.User", "1000:1000"),
                 ("Config.Cmd", ["python", "other.py"]), ("HostConfig.Privileged", True),
                 ("HostConfig.ReadonlyRootfs", False), ("HostConfig.NetworkMode", "host"),
                 ("HostConfig.PidMode", "host"), ("HostConfig.CapDrop", []),
                 ("HostConfig.SecurityOpt", []), ("HostConfig.Memory", 0),
                 ("HostConfig.PortBindings", {"8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8000"}]}),
                 ("State.OOMKilled", True), ("Mounts", []))
        for dotted, value in edits:
            bad = copy.deepcopy(valid)
            target = bad
            parts = dotted.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = value
            with self.subTest(field=dotted), self.assertRaises(host.Hold):
                check(bad)

    def test_observer_requires_the_controller_instead_of_the_scanner_alone(self):
        value = container_fixture(self.base, self.base / "operator", "observer")
        kwargs = dict(role="observer", image_id=IMAGE, source_sha=SHA, source_tree=TREE,
                      attempt="next", root=self.base, operator=self.base / "operator")
        value["Config"]["Cmd"] = ["python", "bv_paper_runtime.py"]
        self.assertEqual(host.validate_container(value, **kwargs), "1" * 64)
        value["Config"]["Cmd"] = ["python", "bf_production_paper_observer.py"]
        with self.assertRaisesRegex(host.Hold, "RUNTIME_COMMAND_MISMATCH"):
            host.validate_container(value, **kwargs)

    def test_requested_fi_activation_requires_live_exit_reader_and_exact_policy(self):
        now = datetime.now(timezone.utc)
        started = now - timedelta(seconds=10)
        children = {name: {"state": "RUNNING", "pid": number + 10,
                           "alive": True, "started_at": started.isoformat()}
                    for number, name in enumerate(host.CONTROLLER_CHILDREN)}
        health = {"schema": "rc6.runtime-child-health.v1", "source_sha": SHA,
                  "candidate_tree_sha": TREE, "recorded_at": now.isoformat(),
                  "roles_match": True, "children": children}
        expected = {"release_sha256": "a" * 64, "policy_sha256": "b" * 64, "variants": 6}
        kwargs = dict(source_sha=SHA, source_tree=TREE, now=now, started=started, expected_sale=expected)
        self.assertEqual(host.classify_controller(health, **kwargs)["reason"],
                         "FI_PAPER_SALE_ACTIVATION_PENDING")
        proved = dict(expected, state="ACTIVE_PAPER", model="NORMALIZED_HISTORICAL_PPI_VN",
                      signer_pid=children["exit_reader"]["pid"], signer_key_sha256="c" * 64)
        health["fixed_income_sale"] = proved
        result = host.classify_controller(health, **kwargs)
        self.assertEqual((result["status"], result["fixed_income_sale"]), ("READY", proved))
        for change in ({"signer_pid": children["scanner"]["pid"]}, {"policy_sha256": "d" * 64},
                       {"signer_key_sha256": None}):
            health["fixed_income_sale"] = dict(proved, **change)
            self.assertEqual(host.classify_controller(health, **kwargs)["reason"],
                             "FI_PAPER_SALE_ACTIVATION_PENDING")

    def test_postflight_starting_is_bounded_and_timeout_never_becomes_validated(self):
        identity = host.Identity(os.getuid(), os.getgid(), "test", self.base)
        manager = host.Host(self.base, identity)
        started = datetime.now(timezone.utc)
        row = {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "OK",
               "process_state": "STARTING", "heartbeat_at": started.isoformat()}
        times = iter((0, 0, 5, 10))
        document = {"source_sha": SHA, "source_tree": TREE, "roles": {"observer": "1" * 64}}
        with patch.object(manager, "check_role", return_value={"State": {"Running": True, "Health": {"Status": "healthy"}}}), \
             patch.object(manager.docker, "json", return_value=row):
            with self.assertRaisesRegex(host.Hold, "RUNTIME_STARTUP_TIMEOUT"):
                manager.postflight(document, started, budget=10, sleep=lambda seconds: None,
                                   clock=lambda: next(times))
        self.assertEqual(manager.receipt["state"], "NO_VERIFICADO")

    def test_isolated_postflight_executes_the_bounded_resource_probes(self):
        manager = host.Host(self.base, host.Identity(os.getuid(), os.getgid(), "test", self.base))
        now = datetime(2026, 12, 28, 21, 24, tzinfo=timezone.utc)
        class Clock(datetime):
            @classmethod
            def now(cls, _=None):
                return now
        started = now - timedelta(seconds=2)
        children = {role: {"state": "RUNNING", "pid": number + 10, "alive": True,
                           "started_at": now.isoformat()}
                    for number, role in enumerate(host.controller_roles("IOL_REST", shadow_isolated=True))}
        expected_sale = {"release_sha256": "a" * 64, "policy_sha256": "b" * 64, "variants": None,
                         "model": "VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS"}
        observed_sale = dict(expected_sale, state="ACTIVE_PAPER", signer_key_sha256="c" * 64,
                             signer_pid=children["exit_reader"]["pid"])
        row = {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "NOT_ATTEMPTED",
               "process_state": "WAITING_MARKET", "session_state": "MARKET_CLOSED", "heartbeat_at": now.isoformat(),
               "controller": {"schema": "rc6.runtime-child-health.v1", "source_sha": SHA,
                              "candidate_tree_sha": TREE, "market_provider": "IOL_REST",
                              "recorded_at": now.isoformat(), "roles_match": True, "children": children,
                              "fixed_income_sale": observed_sale},
               "expected_fixed_income_sale": expected_sale,
               "iol_gateway": {"owner_pid": children["iol_gateway"]["pid"], "reads_per_minute": 120,
                               "registered": {role: children[role]["pid"] for role in ("scanner", "exit_reader")}},
               "performance_capture": {"source_sha": SHA, "source_tree": TREE, "observed_at": now.isoformat(),
                                       "status": "CAPTURED", "report_bytes": 1024},
               "paper_operational_selection": {"source_sha": SHA, "source_tree": TREE,
                       "observed_at": now.isoformat(), "worker_started_at": children["paper_operational_selector"]["started_at"],
                       "current_worker_bound": True, "phase": "CLOSED", "state": "PAPER_SELECTION_NOT_DUE",
                       "source_observation_required": False, "at": None, "age_s": None}}
        resources = {role: {"cpu_max": "max 100000", "memory_max": "max", "cpu_weight": weight}
                     for role, weight in (("observer", 40), ("dashboard", 20), ("shadow", 10))}
        resources["shadow"]["worker"] = {"pid": 8, "pid_alive": True, "state": "RUNNING"}
        roles = {role: str(index) * 64 for index, role in enumerate(host.runtime_roles({"shadow_isolated": True}), 1)}
        document = {"source_sha": SHA, "source_tree": TREE, "roles": roles, "market_provider": "IOL_REST",
                    "shadow_isolated": True, "iol_reads_per_minute": 120}
        observed = []

        def run(command, *, timeout, **kwargs):
            if command[-1] == host.RUNTIME_PROBE:
                return subprocess.CompletedProcess(command, 0, json.dumps(row))
            role = command[-1]
            self.assertEqual(command[5], roles[role])
            self.assertEqual(command[-2], host.RESOURCE_PROBE)
            observed.append((role, timeout))
            return subprocess.CompletedProcess(command, 0, json.dumps(resources[role]))

        manager.docker.run = run
        # This test exercises the existing resource branch independently of
        # the calendar on the CI runner; the parked branch has separate tests.
        with patch.object(host, "datetime", Clock), \
             patch.object(manager, "check_role", return_value={
                "State": {"Running": True, "OOMKilled": False, "Health": {"Status": "healthy"}}}):
            result = manager.postflight(document, started, budget=1)
        self.assertEqual(observed, [(role, 10) for role in roles])
        self.assertEqual(result["resources"], resources)
        self.assertEqual(result["orders_guard"], "BLOCKED")
        self.assertEqual(manager.receipt["performance_capture"], row["performance_capture"])
        self.assertEqual(manager.receipt["controller"]["fixed_income_sale"], observed_sale)

    def test_postflight_zero_eligible_waits_for_delayed_controller_children(self):
        """Regression: initial controller grace must not turn 0/0 into a fatal deploy.

        This simulates the seven pending children observed in failed Deploy V2.
        It does not claim that their physical processes actually recovered.
        """
        manager = host.Host(self.base, host.Identity(os.getuid(), os.getgid(), "test", self.base))
        now = datetime.now(timezone.utc)
        started = now - timedelta(seconds=2)
        children = {name: {"state": "RUNNING", "pid": number + 100,
                           "alive": True, "started_at": (now - timedelta(seconds=1)).isoformat()}
                    for number, name in enumerate(host.CONTROLLER_CHILDREN)}
        startup_children = copy.deepcopy(children)
        for name in host.CONTROLLER_CHILDREN:
            if name != "scanner":
                startup_children[name] = {"state": "STARTUP_WAIT", "pid": None,
                                          "alive": False, "started_at": None}

        def scan(controller_children):
            return {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "OK",
                    "process_state": "DEGRADED", "session_state": "MARKET_OPEN",
                    "heartbeat_at": now.isoformat(), "last_market_data_at": None,
                    "detail": "0/0 instrumentos actualizados de 0 elegibles; rotación activa; operaciones solo simuladas.",
                    "controller": {"schema": "rc6.runtime-child-health.v1",
                                   "source_sha": SHA, "candidate_tree_sha": TREE,
                                   "recorded_at": now.isoformat(), "roles_match": True,
                                   "children": controller_children}}

        document = {"source_sha": SHA, "source_tree": TREE,
                    "roles": {"observer": "1" * 64, "dashboard": "2" * 64}}
        # The seven non-scanner children have a 25-second startup grace.
        # Keep them PENDING at each five-second poll before the deadline.
        clock = iter((0, 0, 5, 10, 15, 20, 25))
        observed_waits = []
        with patch.object(manager, "check_role", return_value={
                 "State": {"Running": True, "Health": {"Status": "healthy"}}}), \
             patch.object(manager.docker, "json", side_effect=[scan(startup_children)] * 5 + [scan(children)]):
            result = manager.postflight(document, started, budget=30,
                                        clock=lambda: next(clock), sleep=observed_waits.append)
        self.assertEqual(observed_waits, [5] * 5)
        self.assertEqual(result["source_alert"], "AMBER_PPI_NO_READY_INSTRUMENTS")
        self.assertEqual(result["paper_readiness"], "FAIL_CLOSED_PER_INSTRUMENT")
        self.assertEqual(manager.receipt["controller"]["status"], "READY")

        # A controller which never starts its children cannot pass just
        # because the zero-eligible scanner classification is amber.
        stalled = host.Host(self.base, host.Identity(os.getuid(), os.getgid(), "test", self.base))
        clock = iter((0, 0, 5, 10, 15, 20, 25, 30))
        with patch.object(stalled, "check_role", return_value={
                 "State": {"Running": True, "Health": {"Status": "healthy"}}}), \
             patch.object(stalled.docker, "json", return_value=scan(startup_children)):
            with self.assertRaisesRegex(host.Hold, "RUNTIME_STARTUP_TIMEOUT"):
                stalled.postflight(document, started, budget=30,
                                   clock=lambda: next(clock), sleep=lambda _: None)
        self.assertEqual(stalled.receipt["controller"]["reason"], "CONTROLLER_CHILDREN_NOT_RUNNING")

    def test_release_marker_is_accepted_only_after_real_postflight_signal(self):
        from scripts.rc6_operator_paper_rearm import _validated_paper_release
        (self.base / "data").mkdir()
        release = {"source_sha": SHA, "source_tree": TREE, "image_id": IMAGE,
                   "members": {"porota-predeploy-image.tar.gz": {"sha256": "e" * 64}}}
        kwargs = {"marker_path": self.base / "data/deploy/CURRENT_STATE_V2.json",
                  "frozen_path": self.base / "data/deploy/porota-frozen-candidate.json", "context": "runtime",
                  "candidate_sha": SHA, "candidate_tree_sha": TREE}
        physical = {"startup_verified": True, "data_free_bytes": 50, "docker_free_bytes": 100}
        host.publish_release_marker(self.base, release, validated=False, physical_evidence=physical)
        self.assertNotIn("physical_evidence", json.loads(kwargs["marker_path"].read_text()))
        with self.assertRaisesRegex(ValueError, "OPERATOR_REARM_RUNTIME_NOT_VALIDATED_PAPER0"):
            _validated_paper_release(**kwargs)
        host.publish_release_marker(self.base, release, validated=True, physical_evidence=physical)
        self.assertEqual(_validated_paper_release(**kwargs), (SHA, TREE, IMAGE))
        self.assertEqual(json.loads(kwargs["marker_path"].read_text())["physical_evidence"], physical)
        frozen = json.loads(kwargs["frozen_path"].read_text())
        self.assertEqual(frozen["image_tar_sha256"], "e" * 64)
        self.assertEqual(frozen["real_orders_sent_required"], 0)
        mode = json.loads((self.base / "data/operation_mode.json").read_text())
        self.assertEqual((mode["mode"], mode["execution"], mode["apis"]["ORDER_ROUTES"]),
                         ("PRODUCTION_PAPER", "SIMULATED", "BLOCKED"))
        self.assertEqual(mode["apis"], {"IOL_REST": "MARKET_DATA_READ_ONLY", "ORDER_ROUTES": "BLOCKED"})
        with self.assertRaisesRegex(host.Hold, "RELEASE_MARKET_PROVIDER_INVALID"):
            host.publish_release_marker(self.base, release, validated=True, provider="PPI")

    def test_private_release_state_rechecks_hash_identity_policy_and_directory_custody(self):
        identity = host.Identity(os.getuid(), os.getgid(), "test", self.base)
        host.private_dir(identity.state)
        directory = host.private_dir(identity.state / "releases" / SHA)
        release = {"schema": "porota.release.v1", "source_sha": SHA, "source_tree": TREE, "image_id": IMAGE,
                   "operating_mode": "PRODUCTION_PAPER", "execution_mode": "SIMULATION",
                   "real_orders_sent_required": 0, "real_order_capability": "BLOCKED"}
        host.write_json(directory / "release.json", release)
        raw = (directory / "release.json").read_bytes()
        current = {"schema": "porota.rootless.deploy.v1", "state": "VALIDADO_RUNTIME",
                   **{key: release[key] for key in ("source_sha", "source_tree", "image_id", "operating_mode", "execution_mode")},
                   "real_orders_sent": 0, "release_manifest_sha256": hashlib.sha256(raw).hexdigest()}
        host.write_json(identity.state / "current.json", current)
        self.assertEqual(host.read_release_state(identity), (current, release))
        directory.chmod(0o777)
        with self.assertRaisesRegex(host.Hold, "PRIVATE_RELEASE_DIRECTORY_UNSAFE"):
            host.read_release_state(identity)
        directory.chmod(0o700)
        (directory / "release.json").write_bytes(raw + b" ")
        with self.assertRaisesRegex(host.Hold, "PRIVATE_RELEASE_MANIFEST_CHANGED"):
            host.read_release_state(identity)
        release["real_order_capability"] = "ENABLED"
        host.write_json(directory / "release.json", release)
        current["release_manifest_sha256"] = hashlib.sha256((directory / "release.json").read_bytes()).hexdigest()
        host.write_json(identity.state / "current.json", current)
        with self.assertRaisesRegex(host.Hold, "PRIVATE_RELEASE_IDENTITY_MISMATCH"):
            host.read_release_state(identity)

    def test_tmpfs_mount_reporting_is_portable_but_extra_bind_mounts_are_rejected(self):
        value = container_fixture(self.base, self.base / "operator", "dashboard")
        kwargs = dict(role="dashboard", image_id=IMAGE, source_sha=SHA, source_tree=TREE,
                      attempt="next", root=self.base, operator=self.base / "operator")
        value["Mounts"].append({"Type": "tmpfs", "Destination": "/tmp"})
        host.validate_container(value, **kwargs)
        value["HostConfig"]["Tmpfs"]["/tmp"] = "rw,noexec,nosuid,size=134217728"
        host.validate_container(value, **kwargs)
        value["Mounts"].append({"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/docker.sock", "RW": True})
        with self.assertRaisesRegex(host.Hold, "RUNTIME_STORAGE_MISMATCH"):
            host.validate_container(value, **kwargs)

    def test_persisted_source_survives_staging_without_copying_or_creating_data(self):
        identity = host.Identity(os.getuid(), os.getgid(), "test", self.base)
        stage = self.base / "stage"
        stage.mkdir()
        content = b"print('source only')\n"
        manifest = json.dumps({"files": [{"path": "scripts/job.py", "bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest()}]}).encode()
        release = {"source_sha": SHA}
        (stage / "release.json").write_text(json.dumps(release))
        with tarfile.open(stage / "porota-deploy-bundle-v2.tgz", "w:gz") as archive:
            member = tarfile.TarInfo("scripts/job.py")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
        digest = host.persist_release(identity, stage, release, manifest)
        self.assertEqual(digest, hashlib.sha256((stage / "release.json").read_bytes()).hexdigest())
        path = identity.state / "releases" / SHA / "source/scripts/job.py"
        self.assertEqual(path.read_bytes(), content)
        self.assertFalse((self.base / "data").exists())
        host.persist_release(identity, stage, release, manifest)
        path.write_bytes(b"drift")
        with self.assertRaisesRegex(host.Hold, "PERSISTED_SOURCE_DRIFT"):
            host.persist_release(identity, stage, release, manifest)


class PreservedSourcesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        self.identity = host.Identity(os.getuid(), os.getgid(), "deploy-user", home)
        self.root = home / "project"
        self.source = self.identity.state / "releases" / SHA / "source"
        (self.root / "scripts").mkdir(parents=True)
        (self.source / "scripts").mkdir(parents=True)
        files = []
        for name in host.PRESERVED_RELEASE_SOURCES:
            data = f"verified {name}\n".encode()
            (self.source / name).write_bytes(data)
            files.append({"path": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
        self.manifest = json.dumps({"files": files}).encode()
        self.exporter = self.root / host.PRESERVED_RELEASE_SOURCES[1]
        self.publisher = self.root / host.PRESERVED_RELEASE_SOURCES[2]
        self.exporter.write_bytes(b"old exporter")
        self.publisher.write_bytes(b"old evidence publisher")
        self.unit_user = self.identity.name

    def unit_properties(self, arguments, **kwargs):
        wrapper = host.PRESERVED_SOURCE_UNITS[arguments[-1]]
        return types.SimpleNamespace(returncode=0, stdout=(
            f"User={self.unit_user}\nExecStart={{ argv[]=/bin/sh {self.root / wrapper} ; }}\n"
        ))

    def plan(self):
        with patch.object(host.subprocess, "run", side_effect=self.unit_properties):
            return host.preserved_source_plan(self.root, self.identity, {"source_sha": SHA}, self.manifest)

    def test_existing_units_use_exact_promoted_host_sources(self):
        plan = self.plan()
        self.assertEqual(self.exporter.read_bytes(), b"old exporter")
        result = host.install_preserved_sources(plan)
        self.assertEqual(tuple(result), host.PRESERVED_RELEASE_SOURCES)
        for name, facts in result.items():
            installed = self.root / name
            self.assertTrue(facts["updated"])
            self.assertEqual(installed.read_bytes(), (self.source / name).read_bytes())
            self.assertEqual(installed.stat().st_mode & 0o777, 0o644)
        self.assertFalse(any(x["updated"] for x in host.install_preserved_sources(self.plan()).values()))

    def test_privileged_unit_or_source_drift_blocks_source_replacement(self):
        self.unit_user = "root"
        with self.assertRaisesRegex(host.Hold, "HOST_SOURCE_UNIT_UNVERIFIED"):
            self.plan()
        self.unit_user = self.identity.name
        plan = self.plan()
        self.publisher.write_bytes(b"unrelated change")
        with self.assertRaisesRegex(host.Hold, "HOST_SOURCE_CHANGED_DURING_DEPLOY"):
            host.install_preserved_sources(plan)
        self.assertEqual(self.exporter.read_bytes(), b"old exporter")
        self.assertFalse((self.root / host.PRESERVED_RELEASE_SOURCES[0]).exists())


class AttemptsDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.identity = host.Identity(os.getuid(), os.getgid(), "test", self.home)
        host.private_dir(self.identity.state)
        self.attempts = self.identity.state / "attempts"

    def test_creation_is_private_under_umask_002_and_reentry_is_noop(self):
        previous = os.umask(0o002)
        try:
            self.assertEqual(host.private_attempts_dir(self.identity), self.attempts)
        finally:
            os.umask(previous)
        self.assertEqual(self.attempts.stat().st_mode & 0o777, 0o700)
        before = self.attempts.stat()
        with patch.object(host.os, "fchmod", side_effect=AssertionError("already private")):
            host.private_attempts_dir(self.identity)
        after = self.attempts.stat()
        self.assertEqual((after.st_ino, after.st_ctime_ns), (before.st_ino, before.st_ctime_ns))

    def test_only_the_owned_parent_descriptor_is_tightened_and_generic_guard_stays_strict(self):
        self.attempts.mkdir()
        self.attempts.chmod(0o775)
        journal = self.attempts / "1-1/receipt.json"
        journal.parent.mkdir(mode=0o700)
        journal.write_bytes(b"preserved journal bytes")
        journal.chmod(0o600)
        before_stat = journal.stat()
        before = (before_stat.st_ino, before_stat.st_mode, before_stat.st_mtime_ns, journal.read_bytes())
        with self.assertRaisesRegex(host.Hold, "PRIVATE_DIRECTORY_REQUIRED"):
            host.private_dir(self.attempts)
        original = os.fchmod
        observed = []
        def chmod_parent(fd, mode):
            self.assertEqual(os.fstat(fd).st_ino, self.attempts.stat().st_ino)
            observed.append(mode)
            return original(fd, mode)
        with patch.object(host.os, "fchmod", side_effect=chmod_parent), \
             patch.object(Path, "chmod", side_effect=AssertionError("descriptor required")), \
             patch.object(Path, "iterdir", side_effect=AssertionError("no journal traversal")):
            host.private_attempts_dir(self.identity)
        self.assertEqual(observed, [0o700])
        after = journal.stat()
        self.assertEqual((after.st_ino, after.st_mode, after.st_mtime_ns, journal.read_bytes()), before)
        self.assertEqual(self.attempts.stat().st_mode & 0o777, 0o700)

    def test_unsafe_state_is_rejected_before_creating_or_changing_attempts(self):
        self.identity.state.chmod(0o750)
        with patch.object(host.os, "fchmod", side_effect=AssertionError("unsafe state")), \
             self.assertRaisesRegex(host.Hold, "ATTEMPTS_STATE_CUSTODY"):
            host.private_attempts_dir(self.identity)
        self.assertFalse(self.attempts.exists())
        self.assertEqual(self.identity.state.stat().st_mode & 0o777, 0o750)

    def test_foreign_parent_or_state_owner_is_never_repaired(self):
        self.attempts.mkdir()
        self.attempts.chmod(0o775)
        original = os.fstat
        for target in (self.identity.state, self.attempts):
            with self.subTest(target=target.name):
                inode = target.stat().st_ino
                def foreign(fd):
                    value = original(fd)
                    return types.SimpleNamespace(st_mode=value.st_mode,
                        st_uid=value.st_uid + 1 if value.st_ino == inode else value.st_uid)
                with patch.object(host.os, "fstat", side_effect=foreign), \
                     patch.object(host.os, "fchmod", side_effect=AssertionError("foreign owner")), \
                     self.assertRaisesRegex(host.Hold, "ATTEMPTS_(STATE|DIRECTORY)_CUSTODY"):
                    host.private_attempts_dir(self.identity)
                self.assertEqual(self.attempts.stat().st_mode & 0o777, 0o775)

    def test_alias_or_regular_file_cannot_be_adopted_as_attempts_directory(self):
        target = self.home / "other"
        target.mkdir(mode=0o700)
        self.attempts.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(host.Hold, "ATTEMPTS_DIRECTORY_CUSTODY"):
            host.private_attempts_dir(self.identity)
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list(target.iterdir()), [])
        self.attempts.unlink()
        self.attempts.write_bytes(b"preserve")
        with self.assertRaisesRegex(host.Hold, "ATTEMPTS_DIRECTORY_CUSTODY"):
            host.private_attempts_dir(self.identity)
        self.assertEqual(self.attempts.read_bytes(), b"preserve")

    def test_alias_in_state_path_is_rejected_without_changing_target(self):
        target = self.home / "other"
        self.identity.state.rename(target)
        self.identity.state.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(host.Hold, "PATH_ALIAS"):
            host.private_attempts_dir(self.identity)
        self.assertFalse((target / "attempts").exists())
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)


class DeploymentFailureTests(unittest.TestCase):
    """Explicit fake Docker commands exercise host journaling, not real runtime."""
    def setUp(self):
        release_module = importlib.import_module('scripts.porota_release')

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "root"
        self.root.mkdir()
        self.home = Path(self.temp.name) / "home"
        self.home.mkdir()
        self.identity = host.Identity(os.getuid(), os.getgid(), "test", self.home)
        host.private_dir(self.identity.store)
        host.private_dir(self.identity.state)
        from scripts.porota_rootless_jobs import LAUNCHER
        host.atomic_write(self.identity.state / host.SCHEDULER_LAUNCHER, LAUNCHER.encode())
        (self.root / "data/paper_v17").mkdir(parents=True)
        with sqlite3.connect(self.root / host.DB_RELATIVE) as connection:
            connection.executescript("CREATE TABLE observer_state(id,mode,real_orders_sent);"
                "INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);"
                "CREATE TABLE paper_workspace(id,dataset_id);INSERT INTO paper_workspace VALUES(1,'existing');"
                "CREATE TABLE paper_positions(status TEXT NOT NULL);"
                "CREATE TABLE paper_cauciones(status TEXT NOT NULL);"
                "CREATE TABLE paper_future_positions(status TEXT NOT NULL);"
                "CREATE TABLE paper_family_lifecycle(family TEXT NOT NULL,state TEXT NOT NULL);")
        manifest = b'{"schema_version":1,"status":"GREEN","files":[]}'
        (self.root / "porota-deploy-bundle-v2-manifest.json").write_bytes(manifest)
        self.release = {"source_sha": SHA, "source_tree": TREE, "image_id": IMAGE, "image_size_bytes": 1,
            "members": {"porota-predeploy-image.tar.gz": {"bytes": 1, "sha256": "e" * 64},
                        "porota-deploy-bundle-v2.tgz": {"bytes": 1},
                        "porota-deploy-bundle-v2-manifest.json": {"sha256": hashlib.sha256(manifest).hexdigest()}}}
        # Patch only the one dependency; patch.dict(sys.modules) restores
        # the entire registry, evicting unrelated lazy imports and leaving
        # stale package attributes that invalidate later host-contract mocks.
        self.verifier = patch.object(release_module, "verify_release",
            side_effect=lambda *args, **kwargs: copy.deepcopy(self.release))
        self.verifier.start()
        self.addCleanup(self.verifier.stop)
        self.disk = patch.object(host.shutil, "disk_usage", return_value=types.SimpleNamespace(free=20 * 1024**3))
        self.disk.start()
        self.addCleanup(self.disk.stop)
        self.persistence = patch.object(host, "persist_release", return_value="e" * 64)
        self.persistence.start()
        self.addCleanup(self.persistence.stop)

    def iol_container_fixture(self, role, **kwargs):
        """Current fake Docker role: no credential material or provider calls."""
        item = container_fixture(self.root, self.identity.operator, role, **kwargs)
        env = item["Config"]["Env"]
        env.extend([f"{host.MARKET_PROVIDER_ENV}=IOL_REST",
                    *[f"{k}={v}" for k,v in host.ARCHIVE_LOCAL_HISTORY.items()]])
        if role == "observer":
            env.append(f"POROTA_IOL_REST_CONFIG={host.IOL_CREDENTIAL_MOUNT}")
            item["Mounts"][-1].update(
                Destination=host.IOL_CREDENTIAL_MOUNT,
                Source=str(self.identity.state / "attempts" /
                           item["Config"]["Labels"]["io.porota.attempt"] / host.IOL_CREDENTIALS_FILE))
        return item

    def manager(self, *, failure=None, previous=False, legacy_previous=False):
        test = self
        class FakeDocker:
            def __init__(self):
                self.containers, self.calls, self.images = {}, [], set()
            def json(self, *args):
                return json.loads(self.call(*args))
            def call(self, *args, **kwargs):
                self.calls.append(args)
                if args[:2] == ("image", "ls"):
                    return "\n".join(sorted(self.images))
                if args[:2] == ("image", "load"):
                    self.images.add(IMAGE)
                    return ""
                if args[:2] == ("image", "inspect"):
                    return json.dumps([{"Id": IMAGE, "Config": {"Env": [f"POROTA_BUILD_SHA={SHA}", f"POROTA_CANDIDATE_TREE_SHA={TREE}"]}}])
                if args[:2] == ("image", "rm"):
                    self.images.remove(args[-1])
                    return ""
                if args[:2] == ("container", "inspect"):
                    return json.dumps([self.containers[args[-1]]])
                if args[:2] == ("container", "ls"):
                    selected = self.containers.values()
                    if "--filter" in args:
                        attempt = next(arg.removeprefix("label=io.porota.attempt=")
                                       for arg in args if arg.startswith("label=io.porota.attempt="))
                        selected = [x for x in selected if x["Config"]["Labels"]["io.porota.attempt"] == attempt]
                    return "\n".join(x["Id"] for x in selected)
                if args[:2] == ("container", "start"):
                    self.containers[args[-1]]["State"].update(Running=True, Pid=123, Status="running")
                    return ""
                if args[:2] == ("container", "update"):
                    if "--restart=no" in args:
                        self.containers[args[-1]]["HostConfig"]["RestartPolicy"] = {"Name": "no"}
                    return ""
                if args[:2] == ("container", "stop"):
                    self.containers[args[-1]]["State"].update(Running=False, Restarting=False, Pid=0, Status="exited")
                    return ""
                if args[:2] == ("container", "rm"):
                    if failure == "cleanup" and self.containers[args[-1]]["Config"]["Labels"]["io.porota.attempt"] == "old":
                        raise host.Hold("FAKE_OLD_CLEANUP_FAILURE")
                    del self.containers[args[-1]]
                    return ""
                if args[:2] == ("network", "ls"):
                    return ""
                raise AssertionError(args)
        docker = FakeDocker()
        class FakeHost(host.Host):
            def boundary(self):
                return "daemon"
            def prepare_environment(self, directory, release):
                # The production owner always records the native IOL source
                # before marker publication. Skip only external preparation.
                self.receipt["market_provider"] = "IOL_REST"
            def effective_mapping_probe(self, image_id, attempt):
                return {"fake_test_mapping": True}
            def universe_preflight(self, image_id, attempt):
                return {"state": "VERIFIED_FIXTURE"}
            def compose(self, release_dir, directory, *args):
                if args[0] == "create":
                    for role in host.runtime_roles(self.receipt):
                        item = test.iol_container_fixture(role, attempt=directory.name,
                                                          shadow_isolated=self.receipt["shadow_isolated"])
                        item["State"].update(Running=False, Pid=0, Status="created")
                        docker.containers[item["Id"]] = item
                        if failure == "partial_create" and role == "shadow":
                            raise host.Hold("FAKE_PARTIAL_CREATE")
                    return ""
                return {"observer": "1", "dashboard": "2", "shadow": "5"}[args[-1]] * 64
            def postflight(self, document, started, **kwargs):
                if failure == "postflight":
                    raise host.Hold("FAKE_RUNTIME_TIMEOUT")
                return {"dashboard": "healthy", "observer": "running", "orders_guard": "BLOCKED"}
        manager = FakeHost(self.root, self.identity, docker)
        if previous:
            old = {"source_sha": SHA, "source_tree": TREE, "image_id": "sha256:" + "d" * 64,
                   "attempt": "old", "roles": {}, "state": "VALIDADO_RUNTIME", "daemon_id": "daemon"}
            if not legacy_previous:
                old["market_provider"] = "IOL_REST"
            for role, token in (("observer", "3"), ("dashboard", "4")):
                kwargs = {"attempt": "old", "image": old["image_id"], "cid": token * 64}
                item = (container_fixture(self.root, self.identity.operator, role, **kwargs)
                        if legacy_previous else self.iol_container_fixture(role, **kwargs))
                docker.containers[item["Id"]] = item
                old["roles"][role] = item["Id"]
            docker.images.add(old["image_id"])
            host.write_json(self.identity.state / "current.json", old)
        return manager

    def isolated_previous(self, manager):
        path = self.identity.state / "current.json"
        old = json.loads(path.read_text())
        old.update(source_sha="f"*40, source_tree="d"*40)
        old["shadow_isolated"] = True
        old["roles"]["shadow"] = "6" * 64
        for role, cid in old["roles"].items():
            item = self.iol_container_fixture(role, attempt="old", image=old["image_id"],
                                              cid=cid, shadow_isolated=True)
            item["Config"]["Env"] = [f"POROTA_BUILD_SHA={old['source_sha']}" if value.startswith("POROTA_BUILD_SHA=")
                                     else f"POROTA_CANDIDATE_TREE_SHA={old['source_tree']}"
                                     if value.startswith("POROTA_CANDIDATE_TREE_SHA=") else value
                                     for value in item["Config"]["Env"]]
            item["State"]["Restarting"] = False
            if role == "shadow":
                item["Config"]["Env"].append("POROTA_SHADOW_DEFERRED_LEARNING=true")
            manager.docker.containers[cid] = item
        host.write_json(path, old)
        return old

    def cold2_fixture(self, manager):
        """Real COLD namespace + fake labelled Docker, no provider or host I/O."""
        from scripts import rc6_cold2_quarantine as old_cold, rc6_cold2_successor as successor
        from tests.test_rc6_cold2_quarantine import put
        previous = self.isolated_previous(manager)
        previous["market_provider"] = manager.receipt["market_provider"] = "IOL_REST"
        with sqlite3.connect(self.root / host.DB_RELATIVE) as conn:
            conn.execute("ALTER TABLE observer_state ADD COLUMN session_state TEXT")
            conn.execute("UPDATE observer_state SET session_state='MARKET_CLOSED'")
            conn.execute("ALTER TABLE paper_family_lifecycle ADD COLUMN lifecycle_id TEXT")
        previous["database"] = host.database_snapshot(self.root / host.DB_RELATIVE)
        host.write_json(self.identity.state / "current.json", previous)
        host.private_dir(self.root / "data/deploy")
        shadow = self.root / "data/paper_v17/artifacts/observer_v17.db/dynamic-shadow"
        shadow.mkdir(parents=True, mode=0o700)
        source = shadow / "cold-audit"
        source.mkdir(mode=0o700)
        ident, cut = "9"*32, "8"*64
        pack = source / (ident+".pack")
        pack.write_bytes(b"immutable COLD pack"*200)
        pack.chmod(0o600)
        st = pack.stat()
        manifest = {"epoch": successor.EPOCH, "snapshot_id": ident, "pack": pack.name,
                    "pack_bytes": st.st_size, "pack_sha256": old_cold.sha(pack),
                    "pack_identity": [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns],
                    "sealed_at":100.0, "deadline_at":130.0, "source_as_of":"2026-12-23T21:01:00+00:00",
                    "configuration_fingerprint":"b"*64}
        digest = old_cold.digest(manifest)
        put(source / ("manifest-"+ident+".json"), manifest, cold=True)
        put(source / ("receipt-"+ident+".json"), {"state":"FAILED", "epoch":successor.EPOCH,
            "snapshot_id":ident, "manifest_sha256":digest, "error_class":"ValueError",
            "error_code":successor.CAPACITY_FAILURE[0], "error_phase":successor.CAPACITY_FAILURE[1],
            "failed_at":105.0}, cold=True)
        put(source / "queue.json", {"state":"FAILED", "snapshot_id":ident, "manifest_sha256":digest}, cold=True)
        put(shadow / "CURRENT.json", {"generation_id":cut, "file":"cut-"+cut+".json.gz"})
        put(shadow / ("cut-"+cut+".json.gz"), {"report":{"computed_report":{
            "schema":"rc6.computed-audit-reference.v2", "state":"PENDING", "epoch":successor.EPOCH,
            "snapshot_id":ident, "manifest_sha256":digest, "deadline_at":manifest["deadline_at"],
            "source_as_of":manifest["source_as_of"], "configuration_fingerprint":manifest["configuration_fingerprint"]}},
            "status":{"real_orders_sent":0, "real_routes":"NOT_CALLED"}}, zipped=True)
        put(shadow / "status.json", {"status":"FAIL_CLOSED", "real_orders_sent":0, "real_routes":"NOT_CALLED"})
        return previous, source, pack, self.root / "data/deploy" / ("rc6-failed-cold-"+ident)

    def test_capacity_cold2_actual_archive_after_three_role_stop_before_any_start(self):
        from rc6_shadow_runtime import cold_audit
        from scripts import rc6_cold2_successor as successor, rc6_operator_paper_rearm as intent
        import co_market_sessions_hf6 as market
        manager = self.manager(previous=True)
        old, source, pack, archive = self.cold2_fixture(manager)
        inode, raw = pack.stat().st_ino, pack.read_bytes()
        pause = maintenance_pause_fixture()
        checked = []
        def recover(files, *, directory, before_move, should_abort=None):
            self.assertIsNotNone(files.lock)
            self.assertTrue(all(not manager.docker.containers[cid]["State"]["Running"] for cid in old["roles"].values()))
            self.assertFalse(any(args[:2] == ("container", "start") for args in manager.docker.calls))
            self.assertFalse(should_abort())
            before_move()  # real host admission proves actual lock, PAPER db and all six owned states
            checked.append(True)
        # Quota recovery itself has separate retained-report fixtures. Here
        # exercise its real boundary with real successor archive filesystem.
        with patch.object(intent, "trusted_operator_pause", return_value=pause), \
             patch.object(market, "byma_paper_spot_phase", return_value="CLOSED"), \
             patch.object(cold_audit, "recover_report_capacity", side_effect=recover):
            result = manager.deploy(self.root, SHA, TREE, "next")
        self.assertEqual(checked, [True])
        self.assertEqual(result["state"], "VALIDADO_RUNTIME")
        self.assertNotIn("cold2_pending", result)
        proof, = result["cold2_custody"]
        self.assertEqual(proof["retired_roles"], ["dashboard", "observer", "shadow"])
        self.assertEqual(proof["archive_verification"]["state"], "PRESERVED")
        self.assertEqual(proof["paper_book"]["active_native_funds"], 0)
        self.assertEqual(proof["operator_pause"], pause)
        self.assertEqual((archive / pack.name).read_bytes(), raw)
        self.assertEqual((archive / pack.name).stat().st_ino, inode)
        self.assertFalse((source / "queue.json").exists())
        self.assertEqual(successor.verify_rootless_custody(self.root, proof["identity"])["state"], "PRESERVED")
        persisted = json.loads((self.identity.state / "current.json").read_text())
        self.assertEqual(persisted["cold2_custody"], result["cold2_custody"])
        calls = manager.docker.calls
        stops = [i for i,x in enumerate(calls) if x[:2] == ("container","stop")]
        starts = [i for i,x in enumerate(calls) if x[:2] == ("container","start")]
        self.assertEqual(len(stops), 3)
        self.assertLess(max(stops), min(starts))

    def test_capacity_cold2_changed_paper_counter_aborts_before_archive_and_start(self):
        from rc6_shadow_runtime import cold_audit
        from scripts import rc6_operator_paper_rearm as intent
        import co_market_sessions_hf6 as market
        manager = self.manager(previous=True)
        old, source, pack, archive = self.cold2_fixture(manager)
        raw = pack.read_bytes()
        def recover(files, *, directory, before_move, should_abort=None):
            before_move()
            with sqlite3.connect(self.root / host.DB_RELATIVE) as conn:
                conn.execute("UPDATE observer_state SET real_orders_sent=1")
            before_move()  # every destructive boundary must recheck DB safety
        with patch.object(intent, "trusted_operator_pause", return_value=maintenance_pause_fixture()), \
             patch.object(market, "byma_paper_spot_phase", return_value="CLOSED"), \
             patch.object(cold_audit, "recover_report_capacity", side_effect=recover):
            with self.assertRaisesRegex(host.Hold, "PAPER_DATABASE_SAFETY"):
                manager.deploy(self.root, SHA, TREE, "next")
        self.assertEqual(pack.read_bytes(), raw)
        self.assertFalse(archive.exists())
        self.assertTrue((source / "queue.json").exists())
        self.assertFalse(any(args[:2] == ("container", "start") for args in manager.docker.calls))
        current = json.loads((self.identity.state / "current.json").read_text())
        self.assertEqual(current["state"], "NO_VERIFICADO")
        self.assertEqual(current["cold2_pending"]["identity"]["failure_phase"], "REPORT_WRITE")
        self.assertEqual(manager.receipt["failure_signature"], "PAPER_DATABASE_SAFETY")
        self.assertTrue(all(not manager.docker.containers[cid]["State"]["Running"] for cid in old["roles"].values()))

    def test_capacity_cold2_native_book_requires_exact_fund_events_not_flat_claim(self):
        manager = self.manager(previous=True)
        old, _, _, _ = self.cold2_fixture(manager)
        manager.receipt["paper_exit_continuity"] = {"writer_reserved_through_retire":True}
        with sqlite3.connect(self.root / host.DB_RELATIVE) as conn:
            conn.execute("INSERT INTO paper_family_lifecycle VALUES('FCI','SUBSCRIBE_REQUESTED','f1')")
        before = host.database_snapshot(self.root / host.DB_RELATIVE)
        events = [{"to_state":"SUBSCRIBE_REQUESTED", "amount":"1000"}]
        transfer = host.NativeFundTransfer(self.identity, old, manager.receipt,
                                            (("f1", 1, host._fund_digest(events)),))
        binding = {"fund_handoff_policy":"RC6_NATIVE_PAPER_JOURNAL_V1", "native_ledger_sha256":host._fund_digest(transfer.prefixes)}
        with patch.object(host, "_fund_chain", return_value=({},None,events)):
            self.assertEqual(manager.cold2_book(before, transfer, binding)["active_native_funds"], 1)
            with self.assertRaisesRegex(host.Hold,"COLD2_ROOTLESS_PAPER_HANDOFF_UNVERIFIED"):
                manager.cold2_book(before, None, {})
        with patch.object(host, "_fund_chain", return_value=({},None,events + [{"to_state":"SETTLED"}])):
            with self.assertRaisesRegex(host.Hold,"COLD2_ROOTLESS_PAPER_HANDOFF_CHANGED"):
                manager.cold2_book(before, transfer, binding)

    def test_capacity_cold2_requires_actual_exclusive_deploy_lock(self):
        manager = self.manager(previous=True)
        with host.user_lock(self.identity.state / "deploy.lock") as fd:
            manager.cold2_lock_held(fd)
        fd = host.private_lock_fd(self.identity.state / "deploy.lock", self.identity.uid)
        try:
            with self.assertRaisesRegex(host.Hold,"COLD2_ROOTLESS_DEPLOY_LOCK_UNVERIFIED"):
                manager.cold2_lock_held(fd)
        finally:
            os.close(fd)

    def test_capacity_cold2_history_read_budget_holds_before_archive_io(self):
        from scripts import rc6_cold2_successor as successor
        manager = self.manager(previous=True)
        old, _, _, _ = self.cold2_fixture(manager)
        ident = manager.cold2_identity(successor.rootless_plan(self.root))
        old["cold2_custody"] = [{"state":"QUARANTINED_FAILED", "identity":ident}]
        with host.user_lock(self.identity.state / "deploy.lock") as fd:
            with patch.object(host, "COLD2_HISTORY_VERIFY_MAX_BYTES", ident["pack_bytes"]-1), \
                 patch.object(successor, "verify_rootless_custody") as verify:
                with self.assertRaisesRegex(host.Hold,"COLD2_ROOTLESS_HISTORY_VERIFY_BUDGET"):
                    manager.verify_cold2_history(old, fd)
                verify.assert_not_called()
            with patch.object(host.time, "monotonic", side_effect=[0,host.COLD2_HISTORY_VERIFY_MAX_SECONDS]), \
                 patch.object(successor, "verify_rootless_custody") as verify:
                with self.assertRaisesRegex(host.Hold,"COLD2_ROOTLESS_HISTORY_VERIFY_BUDGET"):
                    manager.verify_cold2_history(old, fd)
                verify.assert_not_called()

    def test_maintenance_late_journal_blocks_start_and_preserves_predecessor(self):
        manager = self.manager(previous=True)
        old = self.isolated_previous(manager)
        continuity = importlib.import_module("scripts.rc6_deferred_deploy_continuity")
        intent = importlib.import_module("scripts.rc6_operator_paper_rearm")
        proof = maintenance_zero_fixture(old)
        late = {**proof, "state": "UNBRIDGED_EVIDENCE", "epoch_count": 1, "bytes_total": 20,
                "unbridged": [{"source_sha": old["source_sha"], "source_tree": old["source_tree"]}]}
        raw = self.root / "data/market-evidence-sentinel"
        raw.write_bytes(b"must preserve")
        inside = False
        observations = []
        @contextmanager
        def handoff(*args, **kwargs):
            nonlocal inside
            inside = True
            try:
                yield 0
            finally:
                inside = False
        def observe(*args, **kwargs):
            self.assertFalse(inside, "do not scan custody under EXIT reservation")
            observations.append(True)
            if len(observations) == 3:
                self.assertTrue(all(not manager.docker.containers[cid]["State"]["Running"] for cid in old["roles"].values()))
                return copy.deepcopy(late)
            return copy.deepcopy(proof)
        with patch.object(continuity, "observe", side_effect=observe), \
             patch.object(intent, "trusted_operator_pause", return_value=maintenance_pause_fixture()), \
             patch.object(host, "paper_exit_handoff", side_effect=handoff):
            with self.assertRaisesRegex(host.Hold, "SHADOW_MAINTENANCE_EVIDENCE_PRESENT_OR_UNVERIFIED"):
                manager.deploy(self.root, SHA, TREE, "next", shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST)
        self.assertEqual(len(observations), 3)
        self.assertFalse(any(args[:2] == ("container", "start") for args in manager.docker.calls))
        failed = json.loads((self.identity.state / "current.json").read_text())
        self.assertEqual(failed["state"], "NO_VERIFICADO")
        self.assertTrue(failed["fix_forward_ready"])
        self.assertEqual(failed["shadow_maintenance_transition"]["state"], "PREPARED")
        self.assertIn(old["image_id"], manager.docker.images)
        self.assertEqual(raw.read_bytes(), b"must preserve")
        self.assertEqual(manager.receipt["deferred_deploy_continuity"]["state"], "UNBRIDGED_EVIDENCE")

    def test_maintenance_zero_window_keeps_exit_guard_and_verifies_after_retirement(self):
        manager = self.manager(previous=True)
        old = self.isolated_previous(manager)
        continuity = importlib.import_module("scripts.rc6_deferred_deploy_continuity")
        intent = importlib.import_module("scripts.rc6_operator_paper_rearm")
        with patch.object(continuity, "observe", side_effect=lambda *a, **kw: maintenance_zero_fixture(old)), \
             patch.object(intent, "trusted_operator_pause", return_value=maintenance_pause_fixture()), \
             patch.object(host, "paper_exit_handoff", side_effect=host.Hold("PAPER_EXIT_CONTINUITY_OPEN_SPOT")):
            with self.assertRaisesRegex(host.Hold, "PAPER_EXIT_CONTINUITY_OPEN_SPOT"):
                manager.deploy(self.root, SHA, TREE, "next", shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST)
        self.assertTrue(all(manager.docker.containers[cid]["State"]["Running"] for cid in old["roles"].values()))
        self.assertFalse(any(args[:2] == ("container", "stop") for args in manager.docker.calls))

        manager = self.manager(previous=True)
        old = self.isolated_previous(manager)
        with patch.object(continuity, "observe", side_effect=lambda *a, **kw: maintenance_zero_fixture(old)) as observe, \
             patch.object(intent, "trusted_operator_pause", return_value=maintenance_pause_fixture()), \
             patch.object(host, "paper_exit_handoff", return_value=nullcontext(0)):
            result = manager.deploy(self.root, SHA, TREE, "next2", shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST)
        self.assertEqual(observe.call_count, 3)
        self.assertEqual(result["deferred_deploy_continuity"]["state"], "ACTIVE_WINDOW")
        self.assertEqual(result["deferred_deploy_continuity"]["maintenance_pause"]["state"], "RETIRED_ZERO_EPOCHS")
        self.assertTrue(result["paper_exit_continuity"]["writer_reserved_through_retire"])
        self.assertEqual(result["state"], "VALIDADO_RUNTIME")

    def test_maintenance_interrupted_retirement_private_marker_is_fail_closed(self):
        manager = self.manager(previous=True)
        old = self.isolated_previous(manager)
        continuity = importlib.import_module("scripts.rc6_deferred_deploy_continuity")
        intent = importlib.import_module("scripts.rc6_operator_paper_rearm")
        with patch.object(continuity, "observe", side_effect=lambda *a, **kw: maintenance_zero_fixture(old)), \
             patch.object(intent, "trusted_operator_pause", return_value=maintenance_pause_fixture()), \
             patch.object(host, "paper_exit_handoff", return_value=nullcontext(0)), \
             patch.object(manager, "retire", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                manager.deploy(self.root, SHA, TREE, "next", shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST)
        private = json.loads((self.identity.state / "current.json").read_text())
        public = json.loads((self.root / "data/deploy/CURRENT_STATE_V2.json").read_text())
        self.assertEqual(private["state"], "NO_VERIFICADO")
        self.assertFalse(private["fix_forward_ready"])
        self.assertEqual(public["validation_status"], "NO_VERIFICADO")

    def test_maintenance_rejects_same_source_or_tree_before_predecessor_mutation(self):
        manager = self.manager(previous=True)
        path = self.identity.state / "current.json"
        original = self.isolated_previous(manager)
        for changed in ({**original, "source_sha": SHA}, {**original, "source_tree": TREE}):
            host.write_json(path, changed)
            with self.assertRaisesRegex(host.Hold, "SHADOW_MAINTENANCE_REPLACEMENT_REQUIRED"):
                manager.deploy(self.root, SHA, TREE, "next", shadow_maintenance_pause_sha256=MAINTENANCE_DIGEST)
        self.assertFalse(any(args[:2] in (("container", "stop"), ("container", "update"),
                                              ("image", "load")) for args in manager.docker.calls))

    def test_deploy_fixture_does_not_evict_unrelated_lazy_imports(self):
        # Regression for full-image CI #1654: a whole-sys.modules snapshot
        # in the release mock deleted modules loaded while a fixture ran.
        name = "_rc6_fixture_late_import_sentinel"
        self.assertNotIn(name, sys.modules)
        late = types.ModuleType(name)
        sys.modules[name] = late
        try:
            self.verifier.stop()
            self.assertIs(sys.modules.get(name), late)
        finally:
            sys.modules.pop(name, None)

    def test_validated_host_projects_distinct_deployment_sha_from_download_receipt(self):
        self.release.update(build_run_id=91, build_run_attempt=1)
        download = {"schema": "porota.release.download.v1", "source_sha": SHA, "source_tree": TREE,
                    "image_id": IMAGE, "deployment_sha": "f" * 40, "run_id": 91, "run_attempt": 1,
                    "artifact_id": 500, "artifact_digest": "sha256:" + "e" * 64}
        sidecar = self.root.parent / "download.json"
        sidecar.write_text(json.dumps({**download, "run_id": 92}))
        manager = self.manager(previous=True)
        with self.assertRaisesRegex(host.Hold, "DOWNLOAD_RECEIPT_MISMATCH"):
            manager.deploy(self.root, SHA, TREE, "next")
        self.assertFalse(manager.docker.calls)
        raw = json.dumps(download).encode()
        sidecar.write_bytes(raw)
        result = manager.deploy(self.root, SHA, TREE, "next")
        marker = json.loads((self.root / "data/deploy/CURRENT_STATE_V2.json").read_text())
        self.assertEqual(marker["candidate_sha"], SHA)
        self.assertEqual(result["source_sha"], SHA)
        self.assertEqual(marker["validation_status"], "VALIDATED_RUNTIME")
        for record in (result, marker):
            self.assertEqual(record["deployment_sha"], download["deployment_sha"])
            self.assertEqual(record["download_receipt_sha256"], hashlib.sha256(raw).hexdigest())

    def test_committed_receipt_keeps_pending_funds_after_retiring_previous_writer(self):
        manager = self.manager(previous=True)
        with patch.object(host, "paper_exit_handoff", return_value=nullcontext(5)):
            result = manager.deploy(self.root, SHA, TREE, "next")
        recorded = json.loads((self.identity.state / "current.json").read_text())
        continuity = result["paper_exit_continuity"]
        self.assertEqual(recorded["paper_exit_continuity"], continuity)
        self.assertEqual(continuity["pending_native_fund_subscriptions"], 5)
        self.assertFalse(continuity["paper_book_flat"])
        self.assertTrue(continuity["writer_reserved_through_retire"])
        self.assertIsNotNone(datetime.fromisoformat(continuity["checked_at"]).utcoffset())

    def test_incomplete_custody_failure_preserves_plan_and_never_starts_candidate(self):
        manager = self.manager(previous=True)
        pending = {"state": "INCOMPLETE_CUSTODY_PREPARED", "plan": {"plan_sha256": "b"*64}}
        inside = False
        @contextmanager
        def handoff(*args, **kwargs):
            nonlocal inside
            inside = True
            try:
                yield 0
            finally:
                inside = False
        def commit(old, entry):
            self.assertFalse(inside, "custody hashing must follow EXIT reservation")
            self.assertEqual(entry, pending)
            self.assertEqual(json.loads((self.identity.state / "current.json").read_text())["deferred_incomplete_pending"], pending)
            self.assertTrue(all(not manager.docker.containers[cid]["State"]["Running"] for cid in old["roles"].values()))
            raise host.Hold("DEFERRED_INCOMPLETE_CUSTODY_UNVERIFIED")
        with patch.object(manager, "deferred_preflight", return_value=pending), \
             patch.object(manager, "confirm_incomplete_preflight"), \
             patch.object(manager, "commit_incomplete_handoff", side_effect=commit), \
             patch.object(host, "paper_exit_handoff", side_effect=handoff):
            with self.assertRaisesRegex(host.Hold, "DEFERRED_INCOMPLETE_CUSTODY_UNVERIFIED"):
                manager.deploy(self.root, SHA, TREE, "next")
        failed = json.loads((self.identity.state / "current.json").read_text())
        self.assertEqual(failed["deferred_incomplete_pending"], pending)
        self.assertEqual(failed["state"], "NO_VERIFICADO")
        self.assertTrue(failed["fix_forward_ready"])
        self.assertFalse(any(args[:2] == ("container", "start") for args in manager.docker.calls))

    def test_partial_creation_is_cleaned_without_touching_legacy_runtime(self):
        manager = self.manager(failure="partial_create")
        touched = []
        with self.assertRaisesRegex(host.Hold, "FAKE_PARTIAL_CREATE"):
            manager.deploy(self.root, SHA, TREE, "next", transition=lambda: touched.append(True))
        self.assertEqual(touched, [])
        self.assertEqual(manager.docker.containers, {})
        self.assertEqual(manager.receipt["cleanup"]["state"], "COMPLETE")
        self.assertFalse((self.identity.state / "current.json").exists())

    def test_deploy_creates_private_attempts_parent_under_group_writable_umask(self):
        manager = self.manager(failure="partial_create")
        previous = os.umask(0o002)
        try:
            with self.assertRaisesRegex(host.Hold, "FAKE_PARTIAL_CREATE"):
                manager.deploy(self.root, SHA, TREE, "next", transition=lambda: None)
        finally:
            os.umask(previous)
        directory = self.identity.state / "attempts"
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual((directory / "next").stat().st_mode & 0o777, 0o700)
        self.assertTrue((directory / "next/receipt.json").is_file())

    def test_load_inspect_and_mapping_failures_keep_distinct_phases_and_public_details(self):
        failed_docker = host.Docker(self.identity, run=lambda args, **kwargs:
            subprocess.CompletedProcess(args, 71, 'private-failure-output', ''))
        cases = (('IMAGE_INSPECT', ('image', 'inspect'), 'IMAGE_INSPECT'),
                 ('MAPPING_PROBE', None, 'CONTAINER_CREATE'),
                 ('LOAD', ('image', 'load'), 'IMAGE_LOAD'))
        for phase, target, operation in cases:
            manager = self.manager()
            original = manager.docker.call
            def command(*args, **kwargs):
                if args[:2] == target:
                    return failed_docker.call(*args, **kwargs)
                return original(*args, **kwargs)
            def mapping(*_args):
                return failed_docker.call('container', 'create', 'private-probe-argument')
            attempt = phase.lower()
            transitions = []
            with self.subTest(phase=phase), patch.object(manager.docker, 'call', side_effect=command), \
                    patch.object(manager, 'effective_mapping_probe', side_effect=mapping):
                with self.assertRaisesRegex(host.Hold, 'DOCKER_COMMAND_FAILED') as caught:
                    manager.deploy(self.root, SHA, TREE, attempt, transition=lambda: transitions.append(True))
            receipt = json.loads((self.identity.state / 'attempts' / attempt / 'receipt.json').read_text())
            expected = {'operation': operation, 'result': 'EXIT_NONZERO', 'returncode': 71}
            self.assertEqual(receipt['phase'], phase)
            self.assertEqual(receipt.get('docker_failure'), expected)
            self.assertEqual(getattr(caught.exception, 'public_details', {}).get('docker_failure'), expected)
            self.assertEqual(receipt['cleanup']['state'], 'COMPLETE')
            self.assertFalse(receipt['transition_started'])
            self.assertEqual(transitions, [])
            self.assertNotIn('private-', json.dumps(receipt))

    def test_cleanup_failure_is_secondary_to_the_original_docker_failure(self):
        manager = self.manager()
        original = manager.docker.call
        def failed(args, **_kwargs):
            return subprocess.CompletedProcess(args, 41 if args[3:5] == ('image', 'load') else 59,
                                               'private-failure-output', '')
        docker = host.Docker(self.identity, run=failed)
        def command(*args, **kwargs):
            if args[:2] in (('image', 'load'), ('network', 'ls')):
                return docker.call(*args, **kwargs)
            return original(*args, **kwargs)
        with patch.object(manager.docker, 'call', side_effect=command):
            with self.assertRaisesRegex(host.Hold, 'DOCKER_COMMAND_FAILED') as caught:
                manager.deploy(self.root, SHA, TREE, 'next', transition=lambda: self.fail('Unexpected transition'))
        receipt = manager.receipt
        self.assertEqual(receipt.get('docker_failure'), {
            'operation': 'IMAGE_LOAD', 'result': 'EXIT_NONZERO', 'returncode': 41})
        self.assertEqual(getattr(caught.exception, 'public_details', {}).get('docker_failure'), receipt['docker_failure'])
        self.assertEqual(receipt['cleanup'], {'state': 'INCOMPLETE', 'reclaimed_bytes': 0,
            'failure_signature': 'DOCKER_COMMAND_FAILED',
            'docker_failure': {'operation': 'NETWORK_LS', 'result': 'EXIT_NONZERO', 'returncode': 59}})
        self.assertFalse(receipt['transition_started'])
        self.assertNotIn('private-', json.dumps(receipt))

    def test_data_disk_is_independently_checked_before_load_or_quiescence(self):
        manager = self.manager(previous=True)
        with patch.object(host.shutil, "disk_usage", side_effect=lambda path:
                types.SimpleNamespace(free=1 if Path(path) == self.root / "data" else 20 * 1024**3)):
            with self.assertRaisesRegex(host.Hold, "DATA_DISK_CAPACITY"):
                manager.deploy(self.root, SHA, TREE, "next")
        self.assertFalse(any(command[:2] in (("image", "load"), ("container", "stop"))
                             for command in manager.docker.calls))
        self.assertEqual(manager.receipt["storage"]["data_free_before"], 1)
        current = json.loads((self.identity.state / "current.json").read_text())
        self.assertEqual(current["state"], "VALIDADO_RUNTIME")

    def test_failed_quiescence_is_not_recorded_as_no_transition(self):
        manager = self.manager()
        def transition():
            raise host.Hold("FAKE_PARTIAL_QUIESCE")
        with self.assertRaisesRegex(host.Hold, "FAKE_PARTIAL_QUIESCE"):
            manager.deploy(self.root, SHA, TREE, "next", transition=transition)
        self.assertTrue(manager.receipt["transition_started"])
        current = json.loads((self.identity.state / "current.json").read_text())
        self.assertEqual(current["state"], "NO_VERIFICADO")
        self.assertFalse(current["fix_forward_ready"])

    def test_lost_legacy_lock_after_quiescence_prevents_candidate_start(self):
        manager = self.manager()
        alive = [True]
        def transition():
            alive[0] = False
            return {"state": "QUIESCENT"}
        def guard():
            host.require(alive[0], "LEGACY_LOCK_LOST")
        with self.assertRaisesRegex(host.Hold, "LEGACY_LOCK_LOST"):
            manager.deploy(self.root, SHA, TREE, "next", transition=transition, guard=guard)
        self.assertFalse(any(command[:2] == ("container", "start") for command in manager.docker.calls))
        self.assertEqual(manager.receipt["state"], "NO_VERIFICADO")

    def test_routine_deploy_refuses_unrestored_initial_migration_before_loading_image(self):
        manager = self.manager(previous=True)
        path = self.identity.state / "current.json"
        current = json.loads(path.read_text())
        current["migration_pending"] = True
        host.write_json(path, current)
        with self.assertRaisesRegex(host.Hold, "INITIAL_MIGRATION_INCOMPLETE_USE_MIGRATE"):
            manager.deploy(self.root, SHA, TREE, "next")
        self.assertFalse(any(command[:2] in (("image", "load"), ("container", "stop"))
                             for command in manager.docker.calls))

    def test_resumed_migration_retires_its_existing_private_pair_before_new_start(self):
        manager = self.manager(previous=True)
        path = self.identity.state / "current.json"
        current = json.loads(path.read_text())
        current["migration_pending"] = True
        host.write_json(path, current)
        result = manager.deploy(self.root, SHA, TREE, "next", transition=lambda: {"state": "QUIESCENT"})
        self.assertEqual(result["state"], "VALIDADO_RUNTIME")
        self.assertTrue(result["migration_pending"], "only setup may record timer restoration")
        starts = [i for i, command in enumerate(manager.docker.calls) if command[:2] == ("container", "start")]
        stops = [i for i, command in enumerate(manager.docker.calls) if command[:2] == ("container", "stop")]
        self.assertTrue(starts and stops and max(stops) < min(starts))
        self.assertTrue(result["shadow_isolated"])
        self.assertEqual(set(result["roles"]), {"observer", "dashboard", "shadow"})
        self.assertEqual(set(manager.docker.containers), set(result["roles"].values()))

    def test_partial_initial_quiescence_can_retry_only_through_real_migration_producer(self):
        manager = self.manager()
        def failed():
            raise host.Hold("FAKE_PARTIAL_QUIESCE")
        with self.assertRaisesRegex(host.Hold, "FAKE_PARTIAL_QUIESCE"):
            manager.deploy(self.root, SHA, TREE, "next", transition=failed)
        current = json.loads((self.identity.state / "current.json").read_text())
        self.assertTrue(current["migration_pending"])
        self.assertEqual(current["roles"], {})
        self.assertFalse(current["fix_forward_ready"])
        manager = self.manager()
        produced = []
        def quiesce():
            produced.append(True)
            return {"state": "QUIESCENT"}
        result = manager.deploy(self.root, SHA, TREE, "retry", transition=quiesce)
        self.assertEqual(result["state"], "VALIDADO_RUNTIME")
        self.assertEqual(produced, [True])

    def test_cutover_preserves_active_observer_and_marker_when_exit_is_outstanding(self):
        with sqlite3.connect(self.root / host.DB_RELATIVE) as ledger:
            ledger.execute("INSERT INTO paper_family_lifecycle VALUES('FCI', 'REDEEM_REQUESTED')")
        # This is deliberately the historical cross-provider predecessor;
        # the replacement remains the native IOL candidate.
        manager = self.manager(previous=True, failure="postflight", legacy_previous=True)
        current = self.identity.state / "current.json"
        previous = current.read_bytes()
        marker = self.root / "data/deploy/CURRENT_STATE_V2.json"
        marker.parent.mkdir()
        marker.write_text('{"validation_status":"VALIDADO_RUNTIME"}\n')
        with self.assertRaisesRegex(host.Hold, "PAPER_EXIT_CONTINUITY_OPEN_FUND"):
            manager.deploy(self.root, SHA, TREE, "next")
        self.assertEqual(current.read_bytes(), previous)
        self.assertEqual(marker.read_text(), '{"validation_status":"VALIDADO_RUNTIME"}\n')
        self.assertFalse(manager.receipt["transition_started"])
        self.assertTrue(manager.docker.containers["3" * 64]["State"]["Running"])
        self.assertEqual(manager.receipt["phase"], "PAPER_EXIT_CONTINUITY_PREFLIGHT")
        self.assertNotIn(("image", "load"), [command[:2] for command in manager.docker.calls])

    def test_open_window_does_not_close_reader_admission(self):
        manager = self.manager(previous=True)
        with patch("co_market_sessions_hf6.byma_paper_spot_phase", return_value="OPEN"), \
             patch.object(manager, "deferred_preflight",
                          side_effect=host.Hold("DEFERRED_LEARNING_CONTINUITY_BLOCKED")):
            with self.assertRaisesRegex(host.Hold, "DEFERRED_LEARNING_CONTINUITY_BLOCKED"):
                manager.deploy(self.root, SHA, TREE, "next")
        self.assertFalse(manager.receipt["scheduler_admission"]["writer_intent"])
        self.assertFalse((self.identity.state / host.DEPLOY_ADMISSION_LOCK).exists())
        self.assertTrue(manager.docker.containers["3" * 64]["State"]["Running"])
        self.assertNotIn(("image", "load"), [command[:2] for command in manager.docker.calls])

    def test_open_spot_blocks_before_docker_load(self):
        manager = self.manager(previous=True)
        with sqlite3.connect(self.root / host.DB_RELATIVE) as ledger:
            ledger.execute("INSERT INTO paper_positions VALUES('OPEN')")

        with self.assertRaisesRegex(host.Hold, "PAPER_EXIT_CONTINUITY_OPEN_SPOT"):
            manager.deploy(self.root, SHA, TREE, "next")

        self.assertEqual(manager.receipt["phase"], "PAPER_EXIT_CONTINUITY_PREFLIGHT")
        self.assertFalse(manager.receipt["transition_started"])
        self.assertNotIn(("image", "load"), [command[:2] for command in manager.docker.calls])
        self.assertTrue(manager.docker.containers["3" * 64]["State"]["Running"])

    def test_spot_opening_after_read_only_preflight_still_blocks_cutover(self):
        manager = self.manager(previous=True)
        load = manager.docker.call

        def open_spot_during_load(*args, **kwargs):
            if args[:2] == ("image", "load"):
                with sqlite3.connect(self.root / host.DB_RELATIVE, timeout=0) as ledger:
                    ledger.execute("INSERT INTO paper_positions VALUES('OPEN')")
            return load(*args, **kwargs)

        with patch.object(manager.docker, "call", side_effect=open_spot_during_load):
            with self.assertRaisesRegex(host.Hold, "PAPER_EXIT_CONTINUITY_OPEN_SPOT"):
                manager.deploy(self.root, SHA, TREE, "next")

        self.assertEqual(manager.receipt["phase"], "PAPER_EXIT_CONTINUITY")
        self.assertFalse(manager.receipt["transition_started"])
        self.assertTrue(manager.docker.containers["3" * 64]["State"]["Running"])
        self.assertEqual(manager.receipt["cleanup"]["state"], "COMPLETE")

    def test_flat_cutover_holds_paper_writer_reservation_until_observer_stops(self):
        manager = self.manager(previous=True)
        original = manager.docker.call

        def check_reservation(*args, **kwargs):
            if args[:2] == ("container", "stop") and args[-1] == "3" * 64:
                with sqlite3.connect(self.root / host.DB_RELATIVE, timeout=0) as concurrent:
                    with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                        concurrent.execute("BEGIN IMMEDIATE")
            return original(*args, **kwargs)

        with patch.object(manager.docker, "call", side_effect=check_reservation):
            receipt = manager.deploy(self.root, SHA, TREE, "next")
        self.assertEqual(receipt["state"], "VALIDADO_RUNTIME")
        with sqlite3.connect(self.root / host.DB_RELATIVE, timeout=0) as ledger:
            ledger.execute("BEGIN IMMEDIATE")

    def test_fix_forward_can_recover_a_stopped_observer_with_open_exposure(self):
        manager = self.manager(previous=True)
        manager.docker.containers["3" * 64]["State"]["Running"] = False
        with sqlite3.connect(self.root / host.DB_RELATIVE) as ledger:
            ledger.execute("INSERT INTO paper_positions VALUES('OPEN')")
        receipt = manager.deploy(self.root, SHA, TREE, "next")
        self.assertEqual(receipt["state"], "VALIDADO_RUNTIME")
        self.assertEqual(receipt["real_orders_sent"], 0)

    def test_fix_forward_requires_rca_after_incomplete_admin_retirement(self):
        manager = self.manager(previous=True)
        manager.docker.containers["3" * 64]["State"]["Running"] = False
        current_path = self.identity.state / "current.json"
        current = json.loads(current_path.read_text())
        current.update(state="NO_VERIFICADO", fix_forward_ready=True,
                       fi_admin_recovery={"state": "ADMIN_COMMIT_UNVERIFIED"})
        host.write_json(current_path, current)
        with self.assertRaisesRegex(host.Hold, "FI_ADMIN_RECOVERY_REQUIRED"):
            manager.deploy(self.root, SHA, TREE, "next")
        self.assertNotIn(("image", "load"), [command[:2] for command in manager.docker.calls])

    def test_failed_postflight_invalidates_previous_marker_and_does_not_rollback(self):
        manager = self.manager(failure="postflight", previous=True)
        with self.assertRaisesRegex(host.Hold, "FAKE_RUNTIME_TIMEOUT"):
            manager.deploy(self.root, SHA, TREE, "next")
        current = json.loads((self.identity.state / "current.json").read_text())
        self.assertEqual(current["state"], "NO_VERIFICADO")
        self.assertTrue(current["fix_forward_ready"])
        self.assertEqual(set(manager.docker.containers), {"3" * 64, "4" * 64})
        self.assertTrue(all(not x["State"]["Running"] for x in manager.docker.containers.values()))
        marker = json.loads((self.root / "data/deploy/CURRENT_STATE_V2.json").read_text())
        self.assertEqual(marker["validation_status"], "NO_VERIFICADO")
        started = [x[-1] for x in manager.docker.calls if x[:2] == ("container", "start")]
        self.assertNotIn("3" * 64, started)
        phases = manager.receipt["deployment_phases"]
        self.assertEqual(phases["physical_installation"]["state"], "BLOQUEADO")
        self.assertEqual(phases["initial_health"]["state"], "BLOQUEADO")

    def test_cleanup_failure_preserves_validated_replacement_and_evidence(self):
        manager = self.manager(failure="cleanup", previous=True)
        with self.assertRaisesRegex(host.Hold, "FAKE_OLD_CLEANUP_FAILURE"):
            manager.deploy(self.root, SHA, TREE, "next")
        current = json.loads((self.identity.state / "current.json").read_text())
        self.assertEqual(current["state"], "VALIDADO_RUNTIME")
        self.assertEqual(current["cleanup"]["state"], "INCOMPLETE")
        self.assertTrue(all(manager.docker.containers[cid]["State"]["Running"] for cid in current["roles"].values()))
        self.assertEqual(current["cleanup_pending"]["attempt"], "old")
        self.assertEqual(current["source_sha"], SHA)
        self.assertEqual(current["market_provider"], "IOL_REST")
        marker = json.loads((self.root / "data/deploy/CURRENT_STATE_V2.json").read_text())
        self.assertEqual(marker["market_provider"], "IOL_REST")
        self.assertEqual(marker["validation_status"], "VALIDATED_RUNTIME")
        self.assertEqual(marker["real_orders_sent"], 0)
        self.assertTrue(any(command[:2] == ("container", "rm") and command[-1] in {"3"*64, "4"*64}
                            for command in manager.docker.calls))
        self.assertTrue(all(not manager.docker.containers[cid]["State"]["Running"]
                            for cid in current["cleanup_pending"]["roles"].values()))
        phases = current["deployment_phases"]
        self.assertEqual(phases["physical_installation"]["state"], "DESPLEGADO")
        self.assertEqual(phases["initial_health"]["state"], "VALIDADO_RUNTIME")
        self.assertEqual(phases["integral_audit"]["state"], "NO_VERIFICADO")
        self.assertLessEqual(phases["physical_installation"]["containers_started_at"],
                             phases["initial_health"]["observed_at"])


if __name__ == "__main__":
    unittest.main()
