"""Fixtures contain no production data."""
import json
from datetime import datetime, timezone

try:
    from scripts import rc6_host_session_audit as audit
except ModuleNotFoundError:
    import rc6_host_session_audit as audit


def test_late_source_journal_attributes_only_allowlisted_effects_and_uses_local_day():
    collector = "porota-iol-shadow-collector-rc6.service"
    foreign = "porota-ppi-watch.service"
    start = datetime.fromisoformat("2026-12-04T03:00:00+00:00")
    end = datetime.fromisoformat("2026-12-05T03:00:00+00:00")
    def event(when, unit, body):
        at = datetime.fromisoformat(when).replace(tzinfo=timezone.utc)
        return json.dumps({"_SYSTEMD_UNIT":unit,"__REALTIME_TIMESTAMP":str(int(at.timestamp()*1_000_000)),
            "MESSAGE":json.dumps(body),"PRIVATE":"DO_NOT_EXPORT"})

    receipt = {"schema":"porota.rootless.job.v1","state":"EXECUTED","unit":collector,"exit_code":0,
        "commands":[{"source_cycle":{"status":"NOT_DUE","reason":"COM19031_EXACT_LATE_T1_OBSERVE_ONLY",
            "stages":{"iol":"NOT_DUE_LATE_EXACT_CONTRACT","private":"DO_NOT_EXPORT"}},
            "stdout":"DO_NOT_EXPORT","http":42}],"private":"DO_NOT_EXPORT"}
    rows = [event("2026-12-04T20:11:07",collector,receipt),event("2026-12-05T03:00:00",collector,receipt),
        event("2026-12-04T20:11:08",foreign,receipt),event("2026-12-04T20:55:05",collector,{"private":"DO_NOT_EXPORT"})]
    result = audit._ha_journal(rows,[collector],start,end)
    item = result['by_unit'][collector]
    assert item["records"]==2 and item["receipts"]=={"EXECUTED":1}
    assert item["phase_receipts"]=={"late_1700_1800":{"EXECUTED":1}}
    assert item["first_receipt"]["at_utc"]==result["iol_1711"][0]["at_utc"]
    assert result["iol_1711"][0]["source_cycle"]["stages"]=={"iol":"NOT_DUE_LATE_EXACT_CONTRACT"}
    assert result["iol_1711"][0]["provider_requests"] is None
    assert "DO_NOT_EXPORT" not in json.dumps(result)
    assert foreign not in json.dumps(result)


def test_inventory_cron_only_returns_schedule_and_excludes_external_or_env():
    text = """CRON_TZ=America/Argentina/Buenos_Aires
PRIVATE=porota-secret
10 17 * * 1-5 root /opt/porota-trading/job DO_NOT_EXPORT
@reboot root /opt/porota-ppi-watch DO_NOT_EXPORT
@hourly root /opt/rc6-task DO_NOT_EXPORT
"""
    assert audit._ha_cron_lines(text,True)==[
        {"ordinal":1,"schedule":"10 17 * * 1-5","zone":"America/Argentina/Buenos_Aires"},
        {"ordinal":2,"schedule":"@hourly","zone":"America/Argentina/Buenos_Aires"}]
    row = """Id=porota-iol-shadow-collector-rc6.timer
LoadState=loaded
Unit=porota-iol-shadow-collector-rc6.service
TimersCalendar={ OnCalendar=Mon..Fri *-*-* 11..16:*:00 America/Argentina/Buenos_Aires ; next_elapse=Fri 2026-12-04 20:00:00 UTC }
DropInPaths=/etc/systemd/DO_NOT_EXPORT.conf
ExecStart={ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 DO_NOT_EXPORT scheduler-dispatch.py ; }
FragmentPath=/etc/systemd/system/porota-iol-shadow-collector-rc6.timer
"""
    _,unit = audit._ha_props(row)
    assert unit["TimersCalendar"]==["OnCalendar=Mon..Fri *-*-* 11..16:*:00 America/Argentina/Buenos_Aires"]
    assert unit["exec_classes"]==["scheduler-dispatch.py"]
    assert unit["dropin_count"]==1 and "DO_NOT_EXPORT" not in json.dumps(unit)


def test_verifier_and_cache_have_independent_clocks_and_no_raw_data(tmp_path):
    location = tmp_path/"data/validation";location.mkdir(parents=True)
    (location/"candle_inmarket_latest.json").write_text(json.dumps({"source":"porota-rc6-candle-inmarket-verify",
        "observed_at":"2026-12-04T19:50:00Z","status":"RED","collection_error":"ValueError:DO_NOT_EXPORT",
        "checks":{"dirty_due_bars_zero":False,"DO_NOT_EXPORT":False}}))
    market=tmp_path/"data/market";market.mkdir()
    (market/"iol_shadow_latest.json").write_text(json.dumps({"source":"IOL_REST","refreshed_at":"2026-12-04T20:59:10Z",
        "previous_publication_at":"2026-12-04T20:58:09Z","telemetry":{"calls_total":"NO_VERIFICADO","batch_symbols":12},
        "symbols":["DO_NOT_EXPORT"]}))
    candle,cache=audit._ha_candles(tmp_path),audit._ha_market_cache(tmp_path)
    assert candle["collection_error_class"]=="ValueError" and candle["checks"]=={"dirty_due_bars_zero":False}
    assert cache["last_batch"]=={"batch_symbols":12}
    assert cache["refreshed_at"]!="2026-12-04T20:11:07+00:00"
    assert "DO_NOT_EXPORT" not in json.dumps([candle,cache])


def test_system_journal_uses_visible_view_and_typed_unit_fallback(monkeypatch):
    unit = "porota-iol-shadow-collector-rc6.service"
    start = datetime.fromisoformat("2026-12-04T03:00:00+00:00")
    end = datetime.fromisoformat("2026-12-05T03:00:00+00:00")
    now = datetime.fromisoformat("2026-12-04T20:11:04+00:00")
    body = {"schema":"porota.rootless.job.v1","unit":unit,"state":"SKIPPED","failure_signature":"DEPLOY_IN_PROGRESS"}
    calls = []
    def command(args,env,deadline,limit):
        calls.append(args)
        return 0,json.dumps({"MESSAGE":json.dumps(body),"__REALTIME_TIMESTAMP":int(now.timestamp()*1000000)}),None
    monkeypatch.setattr(audit,"_ha_command",command)
    result=audit._ha_journals("system",{},[unit],start,end,123.0)
    assert all("--system" not in args and "--unit" in args for args in calls)
    assert "--since=@"+str(int(now.timestamp())-14) in calls[0]
    assert result["focused_1711"]["iol_1711"][0]["reason"]=="DEPLOY_IN_PROGRESS"
    row = "Id=porota-preopen-rc6.timer\nTimersCalendar={ OnCalendar=Mon..Fri *-*-* 09:45:00 UTC ; next=x }\nTimersCalendar={ OnCalendar=Mon..Fri *-*-* 10:20:00 UTC ; next=x }"
    assert len(audit._ha_props(row)[1]["TimersCalendar"])==2
