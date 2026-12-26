"""Keep current receipts without fsync for unchanged closed-session state."""
from types import SimpleNamespace
from bv_paper_runtime import _child_health_due


def test_quiet_health_write_only_on_change_or_watchdog():
    state = {"scanner": {"pid": 5, "state": "RUNNING"}}
    signer = {"signer_pid": 10, "state": "ACTIVE_PAPER"}
    children = SimpleNamespace(snapshot=lambda: {k: dict(v) for k, v in state.items()},
                               exit_sale=SimpleNamespace(status=lambda: dict(signer)))
    old = {"children": children.snapshot(), "fixed_income_sale": dict(signer)}

    assert _child_health_due(children, quiet=False, now=5, last_at=0, previous=old)
    assert not _child_health_due(children, quiet=True, now=5, last_at=0, previous=old)
    assert not _child_health_due(children, quiet=True, now=14, last_at=0, previous=old)
    assert _child_health_due(children, quiet=True, now=15, last_at=0, previous=old)
    assert _child_health_due(children, quiet=True, now=5, last_at=None, previous=None)
    state["scanner"]["pid"] = 6
    assert _child_health_due(children, quiet=True, now=5, last_at=0, previous=old)
    state["scanner"]["pid"] = 5
    signer["signer_pid"] = 11
    assert _child_health_due(children, quiet=True, now=5, last_at=0, previous=old)
