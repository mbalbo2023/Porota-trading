import subprocess
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from scripts import porota_rootless_jobs as jobs
from scripts import rc6_iol_rest_units as units
from scripts.rc6_source_cycle_dispatch import postclose_window
from co_market_sessions_hf6 import TZ


def test_postclose_budget_matches_existing_calendar_and_installer():
    start, end = postclose_window(datetime(2026, 12, 21, tzinfo=TZ).date())
    assert (end-start).total_seconds() == jobs.POSTCLOSE_BUDGET_SECONDS == units.POSTCLOSE_BUDGET_SECONDS
    assert jobs.postclose_deadline(100, start, clock=lambda:100) == 510
    assert jobs.postclose_deadline(100, end, clock=lambda:100) is None
    assert jobs.postclose_deadline(100, start.replace(hour=11), clock=lambda:100) is None
    assert jobs.postclose_deadline(100, start.replace(day=20), clock=lambda:100) is None
    last = end.replace(second=0)-timedelta(seconds=11)
    assert jobs.postclose_deadline(100, last, clock=lambda:100) == 101
    assert units.POSTCLOSE_BUDGET_CONTENT == b"[Service]\nTimeoutStartSec=7min\n"


def test_budget_dropin_drift_busy_and_effective_readback(tmp_path, monkeypatch):
    monkeypatch.setattr(units,"UNIT_ROOT",tmp_path)
    monkeypatch.setattr(units,"checked_path",lambda *_args, **_kw:None)
    path = tmp_path / (units.POSTCLOSE + ".d") / units.POSTCLOSE_BUDGET_OVERRIDE
    service = {"ActiveState":"inactive", "TimeoutStartUSec":"2min", "NeedDaemonReload":"no"}
    assert units.postclose_budget_plan(service) == (path, True)
    with pytest.raises(ValueError,match="IOL_POSTCLOSE_SERVICE_BUSY"):
        units.postclose_budget_plan(service|{"ActiveState":"activating"})
    path.parent.mkdir()
    path.write_bytes(units.POSTCLOSE_BUDGET_CONTENT)
    service |= {"DropInPaths":str(path)}
    assert units.postclose_budget_plan(service) == (path,True)
    assert units.postclose_budget_plan(service|{"TimeoutStartUSec":"7min"}) == (path, False)
    path.write_bytes(b"[Service]\nTimeoutStartSec=8min\n")
    with pytest.raises(ValueError,match="IOL_POSTCLOSE_BUDGET_OVERRIDE_DRIFT"):
        units.postclose_budget_plan(service)


def test_partial_postclose_stops_sequence_without_claiming_success(monkeypatch):
    calls=[]
    def call(_manager,_current,_role,command,_deadline):
        calls.append(command)
        if len(calls)==2:
            raise jobs.Hold("POSTCLOSE_CHILD_TIMEOUT")
    monkeypatch.setattr(jobs,"postclose_call",call)
    monkeypatch.setattr(jobs,"publish_validation",lambda *a,**kw:pytest.fail("validation after incomplete sequence"))
    result, failure = jobs.execute_postclose(None,{},None,None,jobs.monotonic()+20)
    assert len(calls)==2
    assert len(result)==1 and result[0]["command"]=="SNAPSHOT"
    assert failure=={"stage":"REVIEW","reason":"POSTCLOSE_CHILD_TIMEOUT"}


def test_no_remaining_stage_budget_does_not_dispatch(monkeypatch):
    manager=SimpleNamespace(check_role=lambda *a:{"State":{"Running":True}},
                            docker=SimpleNamespace(command_result=lambda *a,**kw:pytest.fail("late stage started")))
    with pytest.raises(jobs.Hold,match="POSTCLOSE_TIME_BUDGET_EXHAUSTED"):
        jobs.postclose_call(manager,{"roles":{"dashboard":"fixture"}},"dashboard",("python","fixture"),jobs.monotonic()+1)


def test_timeout_wrapper_does_not_start_late_child(tmp_path):
    path=tmp_path/"forbidden"
    deadline=str(time.monotonic_ns()-1)
    result=subprocess.run([sys.executable,"-c",jobs.POSTCLOSE_CHILD_BUDGET,deadline,
                           sys.executable,"-c",f"open({str(path)!r},'w').close()"],
                         timeout=5)
    assert result.returncode==124
    assert not path.exists()


def test_timeout_wrapper_cancels_process_group_inside_container_contract(tmp_path):
    # This local subprocess validates actual GNU timeout semantics; Dockerfile
    # separately checks its presence in the immutable image.
    marker=tmp_path/"ran"
    code=f"import time; time.sleep(10); open({str(marker)!r},'w').close()"
    deadline=str(time.monotonic_ns()+4_000_000_000)
    start=time.monotonic()
    result=subprocess.run([sys.executable,"-c",jobs.POSTCLOSE_CHILD_BUDGET,deadline,
                           sys.executable,"-c",code],timeout=7)
    assert result.returncode in (124,137)
    assert time.monotonic()-start<6
    assert not marker.exists()

def test_validation_not_due_during_admitted_sequence_is_not_success(monkeypatch):
    monkeypatch.setattr(jobs,"postclose_call",lambda *a,**kw:None)
    monkeypatch.setattr(jobs,"publish_validation",lambda *a,**kw:{"result":"NOT_DUE"})
    results, failure = jobs.execute_postclose(None,{},None,None,jobs.monotonic()+20)
    assert len(results)==3
    assert failure=={"stage":"VALIDATION","reason":"POSTCLOSE_VALIDATION_NOT_DUE"}
