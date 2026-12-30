"""Successor regression for #315: exact retired-history custody under owner lock.

The historic execution test remains in Git at its original fix commit. This
test deliberately cannot run any retired learner or restore a retired image.
"""
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from scripts import porota_rootless_host as host


@pytest.fixture
def transition(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    database = tmp_path / host.DB_RELATIVE
    database.parent.mkdir(parents=True)
    database.write_bytes(b"factual-paper-fixture")
    # Exact former on-disk path is historical custody only.
    evidence = database.parent / "artifacts" / database.name / "dynamic-shadow-deferred-incomplete"
    evidence.mkdir(parents=True)
    saved = evidence / "opaque-receipt"
    saved.write_bytes(b"old-incomplete-archive")
    old = {"source_sha":"a"*40, "source_tree":"b"*40, "image_id":"sha256:"+"c"*64,
           "attempt":"old-1", "roles":{"dashboard":"d"*64,"observer":"e"*64}}
    release = {"schema":"porota.release.v1", "operating_mode":"PRODUCTION_PAPER",
               "execution_mode":"SIMULATION", "real_order_capability":"BLOCKED",
               "real_orders_sent_required":0, **{k:old[k] for k in ("source_sha","source_tree","image_id")}}
    raw = json.dumps(release).encode()
    manifest = state / "releases" / old["source_sha"] / "release.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(raw)
    manifest.chmod(0o600)
    old["release_manifest_sha256"] = hashlib.sha256(raw).hexdigest()
    called = []
    def docker_json(*args):
        called.append(args)
        assert args == ("image", "inspect", old["image_id"])
        return [{"Id": old["image_id"], "Config": {"Env": [
          "POROTA_BUILD_SHA="+old["source_sha"],"POROTA_CANDIDATE_TREE_SHA="+old["source_tree"]]}}]
    manager = host.Host(tmp_path, SimpleNamespace(state=state,uid=os.getuid()),
                        SimpleNamespace(json=docker_json))
    manager.receipt.update(source_sha="1"*40,source_tree="2"*40)
    stopped = {"State":{"Running":False,"Restarting":False,"Pid":0},
               "HostConfig":{"RestartPolicy":{"Name":"no"}}}
    monkeypatch.setattr(manager,"check_role",lambda *_: stopped)
    # The fixture exercises retired-history custody, not the rootless
    # operator file reader. A historical market clock no longer grants
    # permission to enter this path: supply explicit PAUSE fixture evidence.
    pause = {"status":"PAPER_PAUSED_BY_OPERATOR","receipt_sha256":"6"*64,
             "operator_comment_id":1,"rearm_run_id":2,
             "issued_at_ar":"2026-12-29T09:00:00-03:00",
             "candidate_sha":"7"*40,"candidate_tree_sha":"8"*40}
    monkeypatch.setattr(manager,"read_operator_pause",lambda: dict(pause))
    import co_market_sessions_hf6 as market
    monkeypatch.setattr(market,"byma_paper_spot_phase",lambda *_:"OPEN")
    return manager, old, saved, stopped, called, manifest


@pytest.mark.parametrize("key", ["deferred_incomplete_pending","shadow_maintenance_transition"])
def test_unfinished_historical_transition_fails_before_inventory_or_image_reads(transition, key):
    mgr,old,saved,_,called,_=transition
    with host.user_lock(mgr.identity.state/"deploy.lock") as fd:
        with pytest.raises(host.Hold,match="RETIRED_HISTORY_PENDING_MUTATION"):
            mgr.retired_history_preflight(dict(old, **{key:{"state":"PREPARED"}}),fd)
    assert called == [] and saved.read_bytes()==b"old-incomplete-archive"


def test_retired_history_missing_pause_fails_before_inventory(transition, monkeypatch):
    mgr,old,saved,_,called,_=transition
    monkeypatch.setattr(mgr,"read_operator_pause",lambda: None)
    from scripts import rc6_retired_runtime_custody as custody
    def must_not_inventory(*_args, **_kwargs):
        pytest.fail("Missing PAUSE must be held before historical inventory")
    monkeypatch.setattr(custody, "inventory", must_not_inventory)
    with host.user_lock(mgr.identity.state/"deploy.lock") as fd:
        with pytest.raises(host.Hold,match="PAPER_TRANSITION_PAUSE_UNVERIFIED"):
            mgr.retired_history_preflight(old,fd)
    assert called == [] and saved.read_bytes()==b"old-incomplete-archive"


def test_retired_history_lock_fence_and_exact_readonly_custody(transition):
    mgr,old,saved,stopped,called,_=transition
    # Decommissioned COLD2 coordinates may exist on a historical predecessor,
    # but never become admission requirements or successor custody.
    old = dict(old, cold2_pending={"state":"PREPARED"}, cold2_custody=[{"state":"HISTORICAL"}])
    with pytest.raises(host.Hold,match="RETIRED_RUNTIME_DEPLOY_LOCK_UNVERIFIED"):
        mgr.retired_history_preflight(old,None)
    with host.user_lock(mgr.identity.state/"deploy.lock") as fd:
        mgr.retired_history_preflight(old,fd)
        stopped["State"]["Running"]=True
        with pytest.raises(host.Hold,match="RETIRED_RUNTIME_FENCE_UNVERIFIED"):
            mgr.retain_retired_history(old,fd)
        assert called==[]
        stopped["State"]["Running"]=False
        mgr.retain_retired_history(old,fd)
        assert mgr.receipt["retired_runtime_history"]["state"] == "RETIRED_NON_COLD2_HISTORY_PRESERVED"
        observed = mgr.receipt["retired_runtime_history"]["inventory"]
        assert observed["schema"] == "rc6.retired-history.v3"
        assert observed["cold2_archive_policy"] == "DECOMMISSIONED_OUT_OF_SCOPE"
        assert "cold2_pending" not in mgr.receipt and "cold2_custody" not in mgr.receipt
        assert mgr.receipt["retired_runtime_history"]["historical_files_modified"] is False
        assert mgr.receipt["retired_runtime_history"]["analytical_completion"]=="NO_VERIFICADO"
        assert mgr.receipt["deferred_recovery_custody"][0]["scope"]=="EXACT_PREDECESSOR_IMAGE_OFFLINE_ONLY"
        assert mgr.confirm_retired_history(fd) is True
        saved.write_bytes(b"changed")
        with pytest.raises(host.Hold,match="RETIRED_HISTORY_CHANGED"):
            mgr.confirm_retired_history(fd)
    assert called==[("image","inspect",old["image_id"])]


def test_invalid_predecessor_manifest_rejected_without_image_command(transition):
    mgr,old,_,_,called,manifest=transition
    manifest.write_bytes(b"{}")
    with pytest.raises(host.Hold,match="DEFERRED_RECOVERY_MANIFEST_UNVERIFIED"):
        mgr.deferred_image_custody(old)
    assert called==[]
