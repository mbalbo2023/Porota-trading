"""Source-only family observation remains eligible without spot symbols."""
from datetime import datetime, timezone
AT = datetime(2026, 12, 5, 17, tzinfo=timezone.utc)

def test_regular_collector_still_reads_family_sources_with_empty_spot_universe(tmp_path, monkeypatch, capsys):
    from scripts import rc6_iol_observation_collect as collector
    from types import SimpleNamespace

    calls = []
    gateway = SimpleNamespace(calls_total=0, calls_oauth=0, owner_status=lambda: {})
    monkeypatch.setattr(collector, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_SCOPE", "AUDIT_ALL")
    monkeypatch.setattr(collector, "_evidence_universe_with_source", lambda: ([], "ALL_AUDITABLE_CATALOG"))
    monkeypatch.setattr(collector, "IOLGatewayReferenceClient", lambda *args, **kwargs: gateway)
    monkeypatch.setattr(collector.family_reference, "collect", lambda client, **kw: calls.append(client))
    assert collector.main(datetime(2026, 12, 9, 13, 32, tzinfo=timezone.utc)) == 0
    assert calls == [gateway]
    assert "FAMILY_REFERENCE_ONLY" in capsys.readouterr().out
    assert collector.main(AT) == 0
    assert calls == [gateway]
