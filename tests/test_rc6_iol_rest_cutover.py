from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest

from iol_rest_readonly_rc6 import AUTH_RETRY_SECONDS, IOLRestError, IOLRestReadOnly
from iol_shadow_collector_rc6 import run_batch
from iol_shadow_decision_input_rc6 import read_for_decision
from rc6_broker_parity_evidence import iol_structured_records
from rc6_source_consolidation import consolidate
from scripts import rc6_iol_rest_units as units
from scripts import rc6_source_cycle_dispatch as dispatch
from scripts.porota_rootless_host import database_snapshot


def _collector_drain_fixture(tmp_path, monkeypatch, *, active="active",
                             child_code=0, service_busy=1, child_timeout=False,
                             pause=True, timer_drift=False, restore_fail=False,
                             enabled="enabled"):
    # Real timer seal and effective service identity, no real systemd/host IO.
    unit_root = tmp_path / "units"
    unit_root.mkdir()
    account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="porotaadmin",
                              pw_dir=str(tmp_path / "home"))
    service_fragment = unit_root / units.IOL_COLLECTOR
    service_fragment.write_text("collector fixture")
    override = unit_root / (units.IOL_COLLECTOR + ".d") / units.OVERRIDE
    override.parent.mkdir()
    override.write_bytes(units.definition(account, units.IOL_COLLECTOR))
    timer_fragment = unit_root / units.IOL_COLLECTOR_TIMER
    timer_fragment.write_text("timer fixture")
    stage = Path(account.pw_dir) / ".local/state/porota-rc6/stage.X123"
    stage.mkdir(parents=True, mode=0o700)
    (stage / "source/scripts").mkdir(parents=True)
    (stage / "release").mkdir()
    for name in ("source/scripts/porota_rootless_host.py",
                 "source/scripts/rc6_operator_paper_rearm.py", "release/release.json"):
        (stage / name).write_text("{}")
    now = [0.]
    model = {"active": active, "busy": service_busy, "stopped": False}
    events = []

    def properties(unit, _keys):
        if unit == units.IOL_COLLECTOR_TIMER:
            return {"LoadState": "loaded", "ActiveState": model["active"], "UnitFileState": enabled,
                    "Triggers": units.IOL_COLLECTOR, "TimersCalendar": "{ OnCalendar=Mon..Fri *-*-* 11..16:*:00 America/Argentina/Buenos_Aires ; next_elapse=n/a }",
                    "AccuracyUSec": "5s", "Persistent": "no", "FragmentPath": str(timer_fragment),
                    "DropInPaths": "", "NeedDaemonReload": "no"}
        assert unit == units.IOL_COLLECTOR
        busy = model["busy"] > 0
        if model["stopped"] and busy:
            model["busy"] -= 1
        return {"LoadState": "loaded", "ActiveState": "activating" if busy else "inactive",
                "MainPID": "7654" if busy else "0", "ControlPID": "0",
                "FragmentPath": str(service_fragment), "DropInPaths": str(override),
                "NeedDaemonReload": "no", "ExecStart": "{ argv[]=" +
                units.launcher_command(account, units.IOL_COLLECTOR) + " ; }",
                "User": account.pw_name, "Group": str(account.pw_gid), "Conditions": "",
                "WorkingDirectory": str(units.PRODUCT_ROOT), "TimeoutStartUSec": "3min 30s",
                "StopWhenUnneeded": "no"}

    def control(*command):
        assert command[1:] == (units.IOL_COLLECTOR_TIMER,)
        assert command[0] in ("stop", "start")
        events.append(command[0])
        if command[0] == "stop":
            model.update(active="inactive", stopped=True)
            if timer_drift:
                timer_fragment.write_text("foreign drift")
        else:
            if restore_fail:
                raise ValueError("IOL_SYSTEMD_COMMAND_FAILED")
            model["active"] = "active"

    def run(command, **kwargs):
        assert command[:4] == ["/usr/sbin/runuser", "-u", account.pw_name, "--"]
        assert command[4:6] == ["/usr/bin/env", "-i"]
        assert "POROTA_RUNTIME_BACKEND=ROOTLESS" in command
        assert kwargs["stderr"] is subprocess.DEVNULL
        if units.COLLECTOR_PAUSE_PROBE in command:
            assert kwargs["stdout"] is subprocess.DEVNULL
            assert command[-3:] == ["a"*40, "b"*40, "c"*64]
            assert "issued_at_ar" in units.COLLECTOR_PAUSE_PROBE
            events.append("pause")
            return SimpleNamespace(returncode=0 if pause else 1)
        assert model["active"] == "inactive"
        assert model["busy"] == 0
        assert command[-2:] == ["--shadow-maintenance-pause-sha256", "c"*64]
        assert command[-14:] == [str(stage / "source/scripts/porota_rootless_host.py"), "deploy",
            "--root", str(units.PRODUCT_ROOT), "--release-dir", str(stage / "release"),
            "--source-sha", "a"*40, "--source-tree", "b"*40,
            "--attempt", "1234-1", "--shadow-maintenance-pause-sha256", "c"*64]
        assert kwargs["stdout"] is subprocess.PIPE
        assert 0 < kwargs["timeout"] <= units.COLLECTOR_DEPLOY_SECONDS
        events.append("child")
        if child_timeout:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return SimpleNamespace(returncode=child_code,
            stdout=json.dumps({"state": "VALIDADO_RUNTIME" if child_code == 0 else "NO_VERIFICADO",
                               "phase": "COMPLETE" if child_code == 0 else "POSTFLIGHT"}).encode())

    monkeypatch.setattr(units, "UNIT_ROOT", unit_root)
    monkeypatch.setattr(units, "checked_path", lambda *a, **kw: None)
    monkeypatch.setattr(units, "properties", properties)
    monkeypatch.setattr(units, "systemctl", control)
    monkeypatch.setattr(units.subprocess, "run", run)

    def execute():
        return units.deploy_drained(account, str(stage), "a"*40, "b"*40, "1234-1", "c"*64,
            clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
    return execute, events, model


@pytest.mark.parametrize("child_code", (0, 1))
def test_collector_drain_active_restores_exact_timer_even_if_rootless_child_fails(tmp_path, monkeypatch, child_code):
    execute, events, model = _collector_drain_fixture(tmp_path, monkeypatch, child_code=child_code)
    result, code = execute()
    assert code == child_code
    assert events == ["pause", "stop", "pause", "child", "start"]
    assert model["active"] == "active"
    drain = result["collector_drain"]
    assert drain == {"state": "RESTORED", "unit": units.IOL_COLLECTOR_TIMER,
                     "timer_active_before": "active", "timer_active_after": "active",
                     "timer_config_sha256": drain["timer_config_sha256"], "service_drained": True,
                     "service_force_stopped": False, "timer_enabled_before": "enabled",
                     "timer_enabled_after": "enabled"}
    assert len(drain["timer_config_sha256"]) == 64


def test_collector_drain_inactive_timer_is_not_started(tmp_path, monkeypatch):
    execute, events, model = _collector_drain_fixture(tmp_path, monkeypatch,
        active="inactive", service_busy=0, enabled="disabled")
    result, code = execute()
    assert code == 0
    assert events == ["pause", "pause", "child"]
    assert result["collector_drain"]["timer_active_after"] == model["active"] == "inactive"
    assert result["collector_drain"]["timer_enabled_after"] == "disabled"


@pytest.mark.parametrize("enabled", ("enabled", "enabled-runtime"))
def test_collector_drain_refuses_enabled_but_inactive_initial_timer(tmp_path, monkeypatch, enabled):
    execute, events, _model = _collector_drain_fixture(tmp_path, monkeypatch,
        active="inactive", service_busy=0, enabled=enabled)
    with pytest.raises(ValueError, match="IOL_COLLECTOR_TIMER_INITIAL_STATE_UNVERIFIED"):
        execute()
    assert events == ["pause"]


def test_collector_drain_timeout_never_kills_busy_service_and_restores_timer(tmp_path, monkeypatch):
    execute, events, model = _collector_drain_fixture(tmp_path, monkeypatch, service_busy=10000)
    result, code = execute()
    assert code == 1
    assert result["failure_signature"] == "IOL_COLLECTOR_DRAIN_TIMEOUT"
    assert events == ["pause", "stop", "start"]
    assert result["collector_drain"]["state"] == "RESTORED"
    assert result["collector_drain"]["service_drained"] is False
    assert result["collector_drain"]["service_force_stopped"] is False
    assert model["active"] == "active" and model["busy"] > 0


def test_collector_drain_child_timeout_is_transport_unknown_and_timer_restored(tmp_path, monkeypatch):
    execute, events, model = _collector_drain_fixture(tmp_path, monkeypatch, child_timeout=True)
    result, code = execute()
    assert code == 255
    assert result["phase"] == "TRANSPORT"
    assert result["collector_drain"]["state"] == "RESTORED"
    assert events == ["pause", "stop", "pause", "child", "start"]
    assert model["active"] == "active"


def test_collector_drain_requires_trusted_pause_before_systemd_mutation(tmp_path, monkeypatch):
    execute, events, _model = _collector_drain_fixture(tmp_path, monkeypatch, pause=False)
    with pytest.raises(ValueError, match="IOL_COLLECTOR_PAUSE_UNVERIFIED"):
        execute()
    assert events == ["pause"]


def test_collector_drain_external_timer_config_drift_is_not_forcibly_restarted(tmp_path, monkeypatch):
    execute, events, _model = _collector_drain_fixture(tmp_path, monkeypatch, timer_drift=True)
    result, code = execute()
    assert code == 1
    assert result["failure_signature"] == "IOL_COLLECTOR_TIMER_RESTORE_UNVERIFIED"
    assert result["collector_drain"]["state"] == "BLOQUEADO"
    assert events == ["pause", "stop"]


def test_collector_drain_restore_failure_does_not_hide_rootless_receipt(tmp_path, monkeypatch):
    execute, events, _model = _collector_drain_fixture(tmp_path, monkeypatch, restore_fail=True)
    result, code = execute()
    assert code == 1
    assert result["state"] == "VALIDADO_RUNTIME"
    assert result["phase"] == "COMPLETE"
    assert result["failure_signature"] == "IOL_COLLECTOR_TIMER_RESTORE_UNVERIFIED"
    assert result["collector_drain"]["state"] == "BLOQUEADO"
    assert events == ["pause", "stop", "pause", "child", "start"]


def test_systemctl_multiline_timer_properties_preserve_all_declared_rules(monkeypatch):
    calendars = sorted(units.POSTCLOSE_CALENDARS)
    raw = "LoadState=loaded\n" + "\n".join(
        "TimersCalendar={ OnCalendar=" + value + " ; next_elapse=Wed 2026-12-09 21:23:00 UTC }"
        for value in calendars)
    raw += ("\nTimersMonotonic={ OnBootUSec=2min ; next_elapse=2min }"
            "\nTimersMonotonic={ OnUnitActiveUSec=10min ; next_elapse=12min }\n")
    monkeypatch.setattr(units, "systemctl", lambda *args: raw)
    state = units.properties(units.POSTCLOSE_TIMER, units.TIMER_KEYS)
    assert units.postclose_calendar_effective(state)
    assert units.timer_declarations(state["TimersMonotonic"], {"OnBootUSec", "OnUnitActiveUSec"}) == [
        ("OnBootUSec", "2min"), ("OnUnitActiveUSec", "10min")]
    monkeypatch.setattr(units, "systemctl", lambda *args: "User=root\nUser=porotaadmin\n")
    with pytest.raises(ValueError, match="IOL_SYSTEMD_DUPLICATE_PROPERTY"):
        units.properties(units.POSTCLOSE, units.SERVICE_KEYS)


@pytest.mark.parametrize("mode", ("without_all", "with_all"))
def test_physical_timer_wire_accepts_omitted_empty_vectors_and_seals_every_rule(tmp_path, monkeypatch, mode):
    captured = json.loads((Path(__file__).parent / "fixtures/rc6_systemd_timer_wire_20261208.json").read_text())
    assert captured["source_run"] == 48162691703 and captured["artifact_id"] == 16217736475
    monkeypatch.setattr(units, "UNIT_ROOT", tmp_path)
    monkeypatch.setattr(units, "checked_path", lambda *args, **kwargs: None)
    for row in captured["units"]:
        timer = row["unit"]
        fragment = tmp_path / timer
        fragment.write_text("[Timer]\nUnit=" + timer.removesuffix(".timer") + ".service\n")
        raw = row[mode]
        monkeypatch.setattr(units, "systemctl", lambda *args: raw)
        state = units.properties(timer, units.TIMER_KEYS)
        state.update(LoadState="loaded", ActiveState="active", FragmentPath=str(fragment), NeedDaemonReload="no")
        if timer == "porota-iol-oauth-health-rc6.timer":
            assert len(units.timer_declarations(state["TimersMonotonic"], {"OnUnitActiveUSec", "OnBootUSec"})) == 2
        else:
            assert "TimersMonotonic" not in state  # actual empty-vector wire, even with --all
        seal = units.timer_configuration(timer, state)
        later = {key: value.replace("Wed 2026-12-09", "Thu 2026-12-10") if isinstance(value, str) else value
                 for key, value in state.items()}
        assert units.timer_configuration(timer, later) == seal
        assert units.timer_configuration(timer, dict(state, TimersCalendar="")) != seal
        with pytest.raises(ValueError, match="IOL_TIMER_DECLARATION_UNVERIFIED"):
            units.timer_configuration(timer, dict(state, TimersMonotonic=None))


NOW = datetime(2026, 11, 24, 14, 0, tzinfo=timezone.utc)
QUOTE_AT = "2026-11-24T13:59:48+00:00"
BOOK_AT = "2026-11-24T13:59:50+00:00"
ASSET = {"symbol": "GGAL", "market": "BCBA", "currency": "ARS", "asset_type": "ACCIONES"}


def test_rest_collects_explicit_clocks_and_keeps_legacy_rows_historical(tmp_path):
    cache = tmp_path / "iol_shadow_latest.json"
    cache.write_text(json.dumps({"source": "IOL_MCP", "symbols": [{"symbol": "YPFD", "state": "READY",
                     "captured_at": NOW.isoformat(), "quote": {"last": 30}}]}))
    config = tmp_path / "fixture.env"
    config.write_text("IOL_ENABLED=true\nIOL_USERNAME=fixture\nIOL_PASSWORD=fixture\n")
    calls = []
    def open_request(request, timeout):
        path = urlsplit(request.full_url)
        assert path.scheme == "https" and path.netloc == "api.iolinversiones.com"
        calls.append((request.get_method(), path.path))
        if path.path == "/auth/token":
            assert json.loads(request.data)["grant_type"] == "password"
            data = {"access_token": "fixture-access-token", "refresh_token": "fixture-refresh-token", "expires_in": 900}
        else:
            assert request.get_header("Authorization") == "Bearer fixture-access-token"
            identity = {"symbol": "GGAL", "market": "BCBA", "settlement_term": "T1"}
            data = {
                "/broker/market-data/GGAL/quote": {**identity, "last_updated": QUOTE_AT, "prices": {"current": 100}},
                "/broker/market-data/GGAL/depth": {**identity, "last_updated": BOOK_AT,
                    "bids": [{"price": 99, "size": 5}], "asks": [{"price": 101, "size": 2}]},
                "/broker/assets/GGAL": ASSET,
            }[path.path]
        return BytesIO(json.dumps({"data": data, "error": None}).encode())

    governor = SimpleNamespace(acquire=lambda: None, calls_total=0, calls_429=0)
    client = IOLRestReadOnly(tmp_path / "private", config=config, opener=SimpleNamespace(open=open_request),
                             governor=governor)
    out = run_batch(["GGAL"], client, root=tmp_path, governor=governor, now=lambda: NOW)
    row, prior = out["symbols"]
    assert out["source"] == row["source"] == "IOL_REST"
    assert (row["quote"]["provider_observed_at"], row["quote"]["provider_book_at"]) == (QUOTE_AT, BOOK_AT)
    assert calls == [("POST", "/auth/token"), ("GET", "/broker/market-data/GGAL/quote"),
                     ("GET", "/broker/market-data/GGAL/depth"), ("GET", "/broker/assets/GGAL")]
    assert client.store.stat().st_mode & 0o777 == 0o600
    assert "fixture-access-token" not in cache.read_text()
    assert prior["source"] == "IOL_MCP" and prior["state"] == "CACHE_STALE"
    assert read_for_decision("GGAL", root=tmp_path, now=NOW)["age_seconds"] == 12
    with pytest.raises(IOLRestError, match="IOL_REST_CAPABILITY_UNVERIFIED"):
        client.call("place_order", {})
    with pytest.raises(IOLRestError, match="IOL_REST_MARKET_IDENTITY_UNSUPPORTED"):
        client.call("get_asset_info", {"symbol": "../account"})


def test_gateway_owner_recovers_401_and_keeps_403_local_to_the_read(tmp_path):
    config = tmp_path / "fixture.env"
    config.write_text("IOL_ENABLED=true\nIOL_USERNAME=fixture\nIOL_PASSWORD=fixture\n")
    calls = []
    attempts = [0]
    clock = [NOW.timestamp()]
    status = [401, None, 403, None, 401, None]

    def open_request(request, timeout):
        path = urlsplit(request.full_url).path
        assert timeout == 8
        calls.append((request.get_method(), path))
        if path == "/auth/token":
            attempt = attempts[0]
            auth = json.loads(request.data)
            if attempt == 0:
                assert auth["grant_type"] == "password"
            else:
                assert auth == {"grant_type": "refresh_token", "refresh_token": f"fixture-refresh-{attempt}"}
            attempts[0] += 1
            data = {"access_token": f"fixture-access-{attempts[0]}",
                    "refresh_token": f"fixture-refresh-{attempts[0]}", "expires_in": 900}
        else:
            assert request.get_method() == "GET"
            assert request.get_header("Authorization") == f"Bearer fixture-access-{attempts[0]}"
            outcome = status.pop(0)
            if outcome:
                raise HTTPError(request.full_url, outcome, "fixture", {}, BytesIO())
            data = ASSET
        return BytesIO(json.dumps({"data": data, "error": None}).encode())

    def owner():
        return IOLRestReadOnly(tmp_path / "private", config=config, clock=lambda: clock[0],
                               opener=SimpleNamespace(open=open_request), owner_managed_auth=True)

    def read(client):
        return client.call("get_asset_info", {"symbol": "GGAL", "market": "BCBA"})

    client = owner()
    with pytest.raises(IOLRestError) as rejected:
        read(client)
    assert rejected.value.status_code == 401
    assert len(calls) == 2 and not client.session_current
    assert read(client)["symbol"] == "GGAL" and attempts == [2]
    with pytest.raises(IOLRestError) as forbidden:
        read(client)
    assert forbidden.value.status_code == 403 and client.session_current
    assert read(client)["symbol"] == "GGAL" and attempts == [2]
    with pytest.raises(IOLRestError) as repeated:
        read(client)
    assert repeated.value.status_code == 401 and not client.session_current
    count = len(calls)
    client = owner()
    with pytest.raises(IOLRestError, match="IOL_REST_AUTH_ON_HOLD"):
        read(client)
    assert len(calls) == count  # provider cooldown survives an owner restart
    clock[0] += AUTH_RETRY_SECONDS
    assert read(client)["symbol"] == "GGAL" and attempts == [3]


def test_rest_fallback_needs_exact_ppi_and_field_native_clock():
    identity = {"symbol": "GGAL", "family": "ACCIONES", "market": "BYMA", "currency": "ARS", "term": "T1"}
    ppi = {**identity, "last": 100, "provider_observed_at": QUOTE_AT, "captured_at": NOW.isoformat()}
    rest = {**identity, "source": "IOL_REST", "bid": 99, "ask": 101, "last": 100,
            "provider_observed_at": QUOTE_AT, "captured_at": NOW.isoformat()}
    fields = consolidate([ppi], [rest], as_of=NOW)["rows"][0]["validated_effective_fields"]
    assert fields["last"] == {"value": 100, "source": "PPI"}
    assert fields["bid"] == {"value": None, "source": None}
    rest["provider_book_at"] = BOOK_AT
    fields = consolidate([ppi], [rest], as_of=NOW)["rows"][0]["validated_effective_fields"]
    assert fields["bid"] == {"value": 99, "source": "IOL_REST"}
    fields = consolidate([], [rest], as_of=NOW)["rows"][0]["validated_effective_fields"]
    assert fields["bid"] == {"value": None, "source": None}
    for row in (ppi, rest):
        row.update(symbol="GD30", family="BONOS")
    assert consolidate([ppi], [rest], as_of=NOW)["rows"][0]["validated_effective_fields"]["bid"]["value"] is None


@pytest.mark.parametrize(("transport", "expected"), [("IOL_MCP", "IOL_PREVIOUS_TRANSPORT_REFERENCE"),
                                                   ("IOL_REST", "IOL_REST_REPO_BOOK_CLOCK_UNVERIFIED")])
def test_reference_rates_cannot_inherit_new_rest_capture_clock(transport, expected):
    rate = {"transport": transport, "term_days": 1, "tna": 30, "minimum_amount": 100000}
    payload = {"source": "IOL_REST", "schema": "rc6-iol-family-reference-v1",
               "refreshed_at": NOW.isoformat(), "cauciones": {"ARS": [rate]}}
    result = iol_structured_records(payload, [])
    assert result["accepted"] == []
    assert result["blocked"][0]["blocker"] == expected


def test_source_dispatch_requires_release_database_identity_before_children(tmp_path):
    db, market = tmp_path / "paper.db", tmp_path / "market"
    market.mkdir()
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE observer_state(id, mode, real_orders_sent);
            INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', 0);
            CREATE TABLE paper_workspace(id, dataset_id);
            INSERT INTO paper_workspace VALUES(1, 'fixture-dataset');
        """)
    sealed = database_snapshot(db)
    calls = []
    def runner(command, **kwargs):
        name, _, _, output = dispatch.STAGES[len(calls)]
        calls.append(name)
        assert kwargs["env"]["POROTA_IOL_OPERATIONAL_DB"] == str(db)
        (market / output).write_text("{}")
        return SimpleNamespace(returncode=0, stdout="IOL_SHADOW_COLLECTION=COMPLETE READY=1")
    kwargs = {"now": NOW, "db": db, "market_root": market, "lock": tmp_path / "lock", "runner": runner}
    with pytest.raises(dispatch.SourceCycleBlocked, match="PAPER_DATABASE_IDENTITY_UNVERIFIED"):
        dispatch.run_cycle(**kwargs, release_database={**sealed, "inode": 0})
    assert calls == []
    assert dispatch.run_cycle(**kwargs, release_database=sealed)["status"] == "COMPLETE"
    assert calls == ["iol", "public", "evidence"]


@pytest.mark.parametrize("already_installed", [False, True])
@pytest.mark.parametrize("postclose_user", ["porotaadmin", "root"])
@pytest.mark.parametrize("postclose_drift", [None, "fragment", "dropin", "iol_calendar", "iol_monotonic", "iol_fragment", "iol_dropin"])
def test_iol_unit_cutover_is_idempotent_and_preserves_timers(tmp_path, monkeypatch, already_installed,
                                                           postclose_user, postclose_drift):
    monkeypatch.setattr(units, "UNIT_ROOT", tmp_path)
    monkeypatch.setattr(units, "checked_path", lambda *a, **kw: None)
    account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="porotaadmin", pw_dir="/home/porotaadmin")
    health = "porota-iol-oauth-health-rc6.service"
    postclose_base = _writer_postclose_properties(tmp_path, account, postclose_user,
                                                "1000" if postclose_user == account.pw_name else "")
    postclose_fragment = tmp_path / units.POSTCLOSE
    fragment_before = postclose_fragment.read_bytes()
    postclose_dropin = tmp_path / (units.POSTCLOSE + ".d") / "90-postclose.conf"
    postclose_dropin.parent.mkdir()
    postclose_dropin.write_bytes(b"[Service]\nTimeoutStartSec=5min\n")
    postclose_base["DropInPaths"] = str(postclose_dropin)
    iol_timers = {}
    for service_unit in units.LEGACY:
        timer = service_unit.removesuffix(".service") + ".timer"
        fragment = tmp_path / timer
        fragment.write_bytes((units.Path(__file__).resolve().parents[1] / "systemd" / timer).read_bytes())
        dropin = tmp_path / (timer + ".d") / "90-preserved.conf"
        dropin.parent.mkdir()
        dropin.write_bytes(b"[Timer]\nAccuracySec=30s\n")
        iol_timers[timer] = (fragment, dropin)
    if already_installed:
        for unit in units.LEGACY:
            path = tmp_path / (unit + ".d") / units.OVERRIDE
            path.parent.mkdir()
            path.write_bytes(units.definition(account, unit).replace(b"WorkingDirectory=/opt/porota-trading\n", b""))
        timer_path = tmp_path / (units.POSTCLOSE_TIMER + ".d") / units.OVERRIDE
        timer_path.parent.mkdir()
        timer_path.write_bytes(units.POSTCLOSE_TIMER_CONTENT)
    commands, updated = [], False
    def control(*args):
        nonlocal updated
        commands.append(args)
        if args == ("daemon-reload",):
            updated = True
            if postclose_drift == "fragment":
                postclose_fragment.write_bytes(fragment_before + b"\n# unexpected source drift\n")
            elif postclose_drift == "dropin":
                postclose_dropin.write_bytes(b"[Service]\nTimeoutStartSec=7min\n")
            elif postclose_drift == "iol_fragment":
                next(iter(iol_timers.values()))[0].write_bytes(b"[Timer]\nOnBootSec=7min\n")
            elif postclose_drift == "iol_dropin":
                next(iter(iol_timers.values()))[1].write_bytes(b"[Timer]\nAccuracySec=60s\n")
    def properties(unit, keys):
        if keys == units.TIMER_KEYS:
            state = {"LoadState": "loaded", "ActiveState": "active", "Triggers": unit.removesuffix(".timer") + ".service"}
            if unit == units.POSTCLOSE_TIMER:
                installed = updated or already_installed
                path = tmp_path / (unit + ".d") / units.OVERRIDE
                calendar = units.POSTCLOSE_CALENDARS if installed else {"Mon..Fri *-*-* 17:08:00 America/Argentina/Buenos_Aires", "Mon..Fri *-*-* 18:08:00 America/Argentina/Buenos_Aires"}
                state.update(FragmentPath=str(tmp_path / unit), DropInPaths=str(path) if installed else "",
                             NeedDaemonReload="no", TimersCalendar=" ".join("{ OnCalendar=" + value + " ; }" for value in sorted(calendar)))
            else:
                fragment, dropin = iol_timers[unit]
                calendar = "Mon..Fri *-*-* 10:30..59:00 America/Argentina/Buenos_Aires"
                if updated and postclose_drift == "iol_calendar":
                    calendar = calendar.replace("10:30..59", "10:31..59")
                monotonic = ""
                if unit == health.removesuffix(".service") + ".timer":
                    offset = "11min" if updated and postclose_drift == "iol_monotonic" else "10min"
                    monotonic = "{ OnUnitActiveUSec=" + offset + " ; next_elapse=" + ("1h 20min" if updated else "1h 10min") + " } { OnBootUSec=2min ; next_elapse=2min }"
                state.update(FragmentPath=str(fragment), DropInPaths=str(dropin), NeedDaemonReload="no",
                             UnitFileState="enabled", AccuracyUSec="30s", Persistent="no", TimersMonotonic=monotonic,
                             TimersCalendar="{ OnCalendar=" + calendar + " ; next_elapse=" +
                                ("Tue 2026-12-08 10:31:00 -03" if updated else "Tue 2026-12-08 10:30:00 -03") + " }")
            return state
        if unit == units.POSTCLOSE:
            # Activation and execution traces can change while a timer is
            # legitimately firing; neither is persistent service configuration.
            trace = " ; pid=456 ; start_time=new ; code=exited ; status=0 ; }" if updated else " ; pid=123 ; start_time=old ; code=(null) ; }"
            budget_path = tmp_path / (units.POSTCLOSE + ".d") / units.POSTCLOSE_BUDGET_OVERRIDE
            installed_budget = updated and budget_path.exists()
            return postclose_base | {"ActiveState":"active" if updated else "inactive",
                                     "DropInPaths":postclose_base["DropInPaths"] + (" " + str(budget_path) if installed_budget else ""),
                                     "TimeoutStartUSec":"7min" if installed_budget else "5min",
                                     "ExecStart":postclose_base["ExecStart"].replace(" ; }", trace)}
        path = tmp_path / (unit + ".d") / units.OVERRIDE
        installed = updated or already_installed
        directory = "/opt/porota-trading" if unit != health or updated else "/fixture/restricted"
        return {"LoadState": "loaded", "FragmentPath": str(tmp_path / unit), "NeedDaemonReload": "no",
                "Conditions": "", "WorkingDirectory": directory, "DropInPaths": str(path) if installed else "",
                "User": account.pw_name if installed else "", "Group": "1000" if installed else "",
                "ExecStart": "{ argv[]=" + units.launcher_command(account, unit) + " ; }"
                if installed else "/opt/porota-trading" + units.LEGACY[unit][0]}
    monkeypatch.setattr(units, "systemctl", control)
    monkeypatch.setattr(units, "properties", properties)
    assert units.reconcile(account, install=False)["state"] == "PREFLIGHT_OK"
    assert commands == []
    if postclose_drift:
        reason = "IOL_TIMER_STATE_CHANGED" if postclose_drift.startswith("iol_") else "IOL_POSTCLOSE_SERVICE_CHANGED"
        check = "same_timer_config" if postclose_drift.startswith("iol_") else "same_service_config"
        with pytest.raises(units.UnitVerificationError, match=reason) as error:
            units.reconcile(account, install=True)
        assert error.value.checks == {check:False}
        return
    receipt = units.reconcile(account, install=True)
    assert receipt["state"] == "EFFECTIVE"
    assert receipt["postclose_timer"]["same_service_config"] is False
    assert receipt["postclose_timer"]["same_legacy_service_config"] is True
    assert receipt["postclose_timer"]["postclose_budget_effective"] is True
    assert receipt["postclose_timer"]["service_changed"] is True
    assert (tmp_path / (units.POSTCLOSE + ".d") / units.POSTCLOSE_BUDGET_OVERRIDE).read_bytes() == units.POSTCLOSE_BUDGET_CONTENT
    assert receipt["postclose_timer"]["execution_profile"] == ("ROOT_RUNUSER" if postclose_user == "root" else "DIRECT_ACCOUNT")
    assert set(receipt["iol_timer_configuration"]) == set(iol_timers)
    assert all(item["same_timer_config"] and len(item["sha256"]) == 64 for item in receipt["iol_timer_configuration"].values())
    assert postclose_fragment.read_bytes() == fragment_before
    assert postclose_dropin.read_bytes() == b"[Service]\nTimeoutStartSec=5min\n"
    changing = (health,) if already_installed else tuple(units.LEGACY)
    assert commands == [("stop", *changing), ("daemon-reload",)] + ([] if already_installed else [("restart", units.POSTCLOSE_TIMER)])
    assert not (tmp_path / (units.POSTCLOSE + ".d") / units.OVERRIDE).exists()
    assert (tmp_path / (units.POSTCLOSE_TIMER + ".d") / units.OVERRIDE).read_bytes() == units.POSTCLOSE_TIMER_CONTENT
    assert all((tmp_path / (unit + ".d") / units.OVERRIDE).read_bytes() == units.definition(account, unit)
               for unit in units.LEGACY)
    assert b"WorkingDirectory=/opt/porota-trading\n" in (tmp_path / (health + ".d") / units.OVERRIDE).read_bytes()
    commands.clear()
    second = units.reconcile(account, install=True)
    assert second["state"] == "EFFECTIVE"
    assert second["postclose_timer"]["same_service_config"] is True
    assert second["postclose_timer"]["service_changed"] is False
    assert commands == []


def test_postclose_timer_rejects_unreviewed_dropin_and_calendar_drift(tmp_path, monkeypatch):
    monkeypatch.setattr(units, "UNIT_ROOT", tmp_path)
    monkeypatch.setattr(units, "checked_path", lambda *args, **kwargs: None)
    path = tmp_path / (units.POSTCLOSE_TIMER + ".d") / units.OVERRIDE
    path.parent.mkdir()
    path.write_bytes(b"[Timer]\nOnCalendar=*:*:00\n")
    state = {"FragmentPath": str(tmp_path / units.POSTCLOSE_TIMER), "DropInPaths":str(path)}
    with pytest.raises(ValueError, match="IOL_POSTCLOSE_TIMER_OVERRIDE_DRIFT"):
        units.postclose_timer_plan(state)
    with pytest.raises(ValueError, match="IOL_POSTCLOSE_TIMER_DROPIN_UNREVIEWED"):
        units.postclose_timer_plan(state | {"DropInPaths":str(path.with_name("unreviewed.conf"))})


def _writer_postclose_properties(tmp_path, account, user, group):
    """Reconstruct the real bootstrap writer, including its retained root User."""
    from scripts.porota_rootless_setup import SchedulerPlan

    plan = SchedulerPlan.__new__(SchedulerPlan)
    home = units.Path(account.pw_dir)
    plan.identity = SimpleNamespace(name=account.pw_name, home=home, state=home / ".local/state/porota-rc6")
    source = (units.Path(__file__).resolve().parents[1] / "systemd" / units.POSTCLOSE).read_bytes()
    source = source.replace(b"[Service]\n", (f"[Service]\nUser={user}\nGroup={group}\n").encode())
    row = {"name": units.POSTCLOSE, "runtime_properties": {"User": user}, "source_fragment": source}
    fragment = plan.fragment(row)
    command = next(line.removeprefix("ExecStart=") for line in fragment.decode().splitlines() if line.startswith("ExecStart="))
    path = tmp_path / units.POSTCLOSE
    path.write_bytes(fragment)
    return {"LoadState":"loaded", "FragmentPath":str(path), "NeedDaemonReload":"no",
            "User":user, "Group":group, "WorkingDirectory":str(units.PRODUCT_ROOT), "DropInPaths":"",
            "ExecStart":"{ argv[]=" + command + " ; }"}


@pytest.mark.parametrize(("user", "group"), [("", ""), ("root", "root"), ("root", "0"),
                                                  ("porotaadmin", "1000"), ("porotaadmin", "")])
def test_postclose_accepts_both_exact_real_scheduler_writer_profiles(tmp_path, monkeypatch, user, group):
    monkeypatch.setattr(units, "UNIT_ROOT", tmp_path)
    checked = []
    monkeypatch.setattr(units, "checked_path", lambda path, owner, **_: checked.append((path, owner)))
    account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="porotaadmin", pw_dir="/home/porotaadmin")
    service = _writer_postclose_properties(tmp_path, account, user, group)
    before = (tmp_path / units.POSTCLOSE).read_bytes()
    monkeypatch.setattr(units, "properties", lambda *_: service)
    assert units.verified_postclose_service(account) == service
    assert checked == [(tmp_path / units.POSTCLOSE, 0)]
    assert (tmp_path / units.POSTCLOSE).read_bytes() == before


@pytest.mark.parametrize("mutation", ["root_direct", "account_wrapped", "other_account", "extra_argument", "two_commands", "other_group"])
def test_postclose_rejects_noncanonical_execution_profiles_with_boolean_diagnostics(tmp_path, monkeypatch, mutation):
    monkeypatch.setattr(units, "UNIT_ROOT", tmp_path)
    monkeypatch.setattr(units, "checked_path", lambda *_args, **_kwargs: None)
    account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="porotaadmin", pw_dir="/home/porotaadmin")
    service = _writer_postclose_properties(tmp_path, account, "root", "")
    direct = units.launcher_command(account, units.POSTCLOSE)
    command = f"/usr/sbin/runuser -u {account.pw_name} -- " + direct
    if mutation == "root_direct":
        command = direct
    elif mutation == "account_wrapped":
        service.update(User=account.pw_name, Group="1000")
    elif mutation == "other_account":
        command = command.replace("runuser -u porotaadmin", "runuser -u other")
    elif mutation == "extra_argument":
        command += " --unsafe-option"
    elif mutation == "other_group":
        service["Group"] = "other"
    service["ExecStart"] = "{ argv[]=" + command + " ; }"
    if mutation == "two_commands":
        service["ExecStart"] += service["ExecStart"]
    monkeypatch.setattr(units, "properties", lambda *_: service)
    with pytest.raises(units.UnitVerificationError, match="IOL_POSTCLOSE_ROOTLESS_SERVICE_UNVERIFIED") as error:
        units.verified_postclose_service(account)
    assert error.value.checks["canonical_execution_profile"] is False
    assert all(type(value) is bool for value in error.value.checks.values())


@pytest.mark.parametrize("content", [b"[Service]\nEnvironment=PYTHONDONTWRITEBYTECODE=1\nTimeoutStartSec=5min\n",
                                     b"[Service]\nExecStart=/bin/true\n",
                                     b"[Unit]\nRequires=docker.service\n"])
def test_postclose_preserves_named_bootstrap_dropins_with_writer_contract(tmp_path, monkeypatch, content):
    monkeypatch.setattr(units, "UNIT_ROOT", tmp_path)
    checked = []
    monkeypatch.setattr(units, "checked_path", lambda path, owner, **_: checked.append((path, owner)))
    account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="porotaadmin", pw_dir="/home/porotaadmin")
    service = _writer_postclose_properties(tmp_path, account, "root", "")
    dropin = tmp_path / (units.POSTCLOSE + ".d") / "90-postclose.conf"
    dropin.parent.mkdir()
    dropin.write_bytes(content)
    service["DropInPaths"] = str(dropin)
    monkeypatch.setattr(units, "properties", lambda *_: service)
    if b"ExecStart=" in content or b"docker.service" in content:
        with pytest.raises(units.UnitVerificationError, match="IOL_POSTCLOSE_SERVICE_DROPIN_UNREVIEWED"):
            units.verified_postclose_service(account)
    else:
        assert units.verified_postclose_service(account) == service
    assert checked == [(tmp_path / units.POSTCLOSE, 0), (dropin, 0)]
    assert dropin.read_bytes() == content


def test_unit_failure_receipt_contains_only_safe_boolean_predicates(monkeypatch, capsys):
    monkeypatch.setattr(units.os, "geteuid", lambda: 0)
    monkeypatch.setattr(units.sys, "argv", ["installer", "preflight"])
    monkeypatch.setenv("SUDO_UID", "1000")
    monkeypatch.setattr(units.pwd, "getpwuid", lambda _: SimpleNamespace())
    def rejected(*_args, **_kwargs):
        raise units.UnitVerificationError("IOL_POSTCLOSE_ROOTLESS_SERVICE_UNVERIFIED", {"canonical_execution_profile":False})
    monkeypatch.setattr(units, "reconcile", rejected)
    assert units.main() == 1
    assert json.loads(capsys.readouterr().out) == {"state":"BLOQUEADO", "reason":"IOL_POSTCLOSE_ROOTLESS_SERVICE_UNVERIFIED",
                                               "checks":{"canonical_execution_profile":False}}
