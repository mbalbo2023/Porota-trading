from pathlib import Path

import rc6_report_retention as retention


def test_plan_is_dry_run_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("REPORT_RETENTION_APPLY", raising=False)
    (tmp_path / "daily.html").write_text("report", encoding="utf-8")
    plan = retention.plan(tmp_path)
    assert plan["apply"] is False
    assert plan["deletion"] == "DISABLED_UNTIL_CONSOLIDATED_ARTIFACT_VERIFIED"


def test_compression_round_trip(tmp_path):
    source = tmp_path / "daily.html"
    destination = tmp_path / "archive" / "daily.html.gz"
    source.write_bytes(b"paper report")
    result = retention.compress_verified(source, destination)
    assert result["source_sha256"]
    assert result["restored_sha256"] == result["source_sha256"]
    assert result["verified"] is True
    assert destination.exists()



def test_atomic_report_gzip_preserves_exact_json_and_counts_as_an_archive(tmp_path):
    import gzip
    import json

    payload = {"instrumento": "acción", "detalle": ["sin novedades"] * 32}
    original = tmp_path / "lecciones_ia_diario_2026-11-29.json"
    archived = original.with_suffix(".json.gz")
    retention.write_report_json(archived, payload)
    assert gzip.decompress(archived.read_bytes()) == json.dumps(
        payload, ensure_ascii=False, indent=2, default=str).encode("utf-8")
    assert retention.report_json_path(original) == archived
    assert {item['name'] for item in retention.inventory(tmp_path)} == {archived.name}
