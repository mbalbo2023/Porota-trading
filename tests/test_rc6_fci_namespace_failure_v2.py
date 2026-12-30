from scripts import rc6_fci_namespace_failure_v2 as f
import pytest

def test_all_fixed_launcher_hold_stages_are_not_current_host_evidence():
    for code in f.STAGES:
        row=f.receipt(code,123,"a"*40,"b"*40)
        assert row["role"]==f.ROLE and row["stage"]==code and row["state"]=="HOLD"
        assert row["current_binding"]==row["current_runtime_state"]=="NO_VERIFICADO"
        assert row["real_orders_sent"] is None and row["historical_host_procedure"]=="BLOQUEADO"
        assert all(row[k] is False for k in f.FALSE_FIELDS)

@pytest.mark.parametrize("stage,run,source,tree",[
    ("raw private exception",123,"a"*40,"b"*40),
    ("RUNNER_CONTEXT",True,"a"*40,"b"*40),
    ("RUNNER_CONTEXT",123,"/private/path","b"*40),
    ("RUNNER_CONTEXT",123,"a"*40,"0"*40),
])
def test_runner_hold_rejects_untyped_input(stage,run,source,tree):
    with pytest.raises(f.Hold):f.receipt(stage,run,source,tree)
