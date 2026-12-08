import json

from cg_paper_workspace import runtime_store
import bi_operational_services as services
import rc6_monthly_learning as monthly


def _store(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    store = runtime_store(path)
    services.init_schema(store)
    monkeypatch.setattr(services, "now_iso", lambda: "2026-12-15T16:11:00-03:00")
    return path, store


def test_cached_macro_job_publishes_a_received_ipc_once_without_network(tmp_path, monkeypatch):
    path, store = _store(tmp_path, monkeypatch)
    with store.connect() as db:
        db.execute("""INSERT INTO financial_series VALUES(
            'INDEC / datos.gob.ar','IPC mensual INDEC','2026-11-01',1.9,'% mensual','2026-12-15T16:10:00-03:00')""")
    monkeypatch.setattr(services, "_job_due", lambda *_: False)
    monkeypatch.setattr(services, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network")))
    result = services.refresh_financial(store)
    assert result == {"state": "CACHED", "monthly_benchmarks": {"state":"COMPLETE", "published":1}}
    assert services.refresh_financial(store)["monthly_benchmarks"]["published"] == 0
    ipc = monthly.read_benchmarks(path, "2026-12-15T16:11:00-03:00", ["2026-11"])
    assert len(ipc) == 1 and ipc[0][1] == "1.9"


def test_benchmark_failure_does_not_override_successful_financial_refresh(tmp_path, monkeypatch):
    _, store = _store(tmp_path, monkeypatch)
    monkeypatch.setattr(services, "_job_due", lambda *_: True)
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def read(self):
            return json.dumps({"data": [["2026-11-01", 1.9]]}).encode()
    calls = []
    def read(*args, **kwargs):
        calls.append(1)
        return Response()
    monkeypatch.setattr(services, "urlopen", read)
    monkeypatch.setattr(monthly, "materialize_benchmarks",
                        lambda **_: (_ for _ in ()).throw(PermissionError("private source path")))
    result = services.refresh_financial(store)
    assert result["state"] == "VERDE" and result["failures"] == [] and len(calls) == len(services.DATOS_AR_SERIES)
    assert result["monthly_benchmarks"] == {"state":"BLOCKED", "reason":"PERMISSIONERROR", "published":0}


def test_empty_financial_table_cannot_claim_received_ipc(tmp_path, monkeypatch):
    _, store = _store(tmp_path, monkeypatch)
    monkeypatch.setattr(services, "_job_due", lambda *_: False)
    result = services.refresh_financial(store)
    assert result["state"] == "CACHED"
    assert result["monthly_benchmarks"] == {"state":"NO_VERIFICADO", "reason":"IPC_MACRO_SOURCE_NOT_RECEIVED", "published":0}
