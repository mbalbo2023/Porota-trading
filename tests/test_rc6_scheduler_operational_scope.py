"""Scheduler rows may describe receipts, but never infer liveness or fills."""

from de_scheduler_catalog_hf6 import internal_rows, WORKER_RECEIPT_JOBS

STAMP = "2026-12-21T17:00:00-03:00"
ATTEMPT = "2026-12-21T16:55:00-03:00"


def test_historical_non_runtime_rows_stay_excluded():
    keys = ["CAUCION_CASH_SWEEP", "CAUCION_OLD", "SCALPING_IOL", "SCALP_OLD",
            "FCI_PAPER_TICK", "CONTRACT_EVIDENCE_CAUCIONES"]
    rows = internal_rows([{"job_key": key, "last_run_at": STAMP, "state": "VERDE"} for key in keys])
    assert not set(keys).intersection(row["key"] for row in rows)


def test_explicit_worker_receipts_not_confused_with_legacy_jobs_or_proven_liveness():
    receipts = [
        {"job_key": key, "receipt_at": STAMP, "last_run_at": ATTEMPT, "detail": "HOLD",
         "evidence_table": table} for key, table in WORKER_RECEIPT_JOBS.items()
    ]
    receipts.extend([{"job_key": "CONTRACT_EVIDENCE_CAUCIONES", "receipt_at": STAMP,
                      "evidence_table": "paper_caucion_cash_sweep_state"},
                     {"job_key": "CAUCION_OLD", "receipt_at": STAMP,
                      "evidence_table": "paper_caucion_cash_sweep_state"}])
    by = {row["key"]: row for row in internal_rows([], worker_receipts=receipts)}
    assert set(WORKER_RECEIPT_JOBS) <= by.keys()
    assert "CONTRACT_EVIDENCE_CAUCIONES" not in by
    assert "CAUCION_OLD" not in by
    for key, source in WORKER_RECEIPT_JOBS.items():
        row = by[key]
        assert row["state"] == "RECIBO_PERSISTIDO"
        assert row["last_run_at"] == ATTEMPT
        assert row["last_success_at"] is None and row["next_run_at"] is None
        assert row["evidence_table"] == source and "liveness NO_VERIFICADO" in row["detail"]
    assert "30 s" in by["CAUCION_CASH_SWEEP"]["description"]
    assert "5 min" in by["FCI_PAPER_TICK"]["description"] and "Subtarea" in by["FCI_PAPER_TICK"]["description"]


def test_no_attempt_clock_inferred_from_heartbeat():
    receipts = [{"job_key": "CAUCION_CASH_SWEEP", "receipt_at": STAMP, "last_run_at": None,
                 "evidence_table": WORKER_RECEIPT_JOBS["CAUCION_CASH_SWEEP"]},
                {"job_key": "SCALPING_IOL", "receipt_at": STAMP, "last_run_at": "2026-12-21T17:05:00-03:00",
                 "evidence_table": WORKER_RECEIPT_JOBS["SCALPING_IOL"]},
                {"job_key": "FCI_PAPER_TICK", "receipt_at": STAMP, "last_run_at": ATTEMPT,
                 "evidence_table": "wrong"}]
    by = {row["key"]: row for row in internal_rows([], worker_receipts=receipts)}
    assert by["CAUCION_CASH_SWEEP"]["last_run_at"] is None
    assert by["SCALPING_IOL"]["last_run_at"] is None
    assert "FCI_PAPER_TICK" not in by


def test_old_provider_receipts_cannot_reenter_current_job_discovery():
    retired = ("PPI_BACKGROUND_INGEST", "PPI_PRODUCTION_HISTORY", "PPI_PRODUCTION_CATALOG",
               "PPI_FOCUS_QUOTES", "PPI_UNIVERSE_COVERAGE", "PPI_PRODUCTION_MARKETDATA",
               "PPI_PRODUCTION_AUTH", "IOL_MISSING_FIELDS")
    db_rows = [{"job_key": key, "last_run_at": STAMP, "state": "VERDE"} for key in retired]
    sync_rows = [{"source": key, "last_attempt_at": STAMP, "status": "VERDE"} for key in retired]
    health_rows = [{"component": key, "checked_at": STAMP, "state": "VERDE"} for key in retired]
    run_rows = [{"job_key": key, "started_at": STAMP, "state": "VERDE"} for key in retired]
    for inputs in ({"db_rows": db_rows}, {"db_rows": [], "source_sync_rows": sync_rows},
                   {"db_rows": [], "api_health_rows": health_rows},
                   {"db_rows": [], "contract_run_rows": run_rows}):
        assert not set(retired) & {row["key"] for row in internal_rows(**inputs)}
    # Preserve factual native receipts and the single public BYMA reader.
    sync_rows.append({"source": "BYMA_STRUCTURED_CAPTURE", "last_attempt_at": STAMP,
                      "last_success_at": STAMP, "status": "VERDE"})
    health_rows.append({"component": "IOL_REST_MARKETDATA", "checked_at": STAMP,
                        "state": "VERDE"})
    by = {row["key"]: row for row in internal_rows([], source_sync_rows=sync_rows,
                                                  api_health_rows=health_rows)}
    assert by["BYMA_STRUCTURED_CAPTURE"]["evidence_table"] == "source_sync"
    assert by["BYMA_STRUCTURED_CAPTURE"]["last_run_at"] == STAMP
    assert by["IOL_REST_MARKETDATA"]["source"] == "INTERNAL_DISCOVERED"
    assert by["IOL_REST_MARKETDATA"]["next_run_at"] is None
