"""Offline owner clock, with deterministic fixture responses and no outbound network."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly

NOW = datetime(2026, 12, 15, 14, 25, 37, tzinfo=timezone.utc).timestamp()


def owner(tmp_path, clock, calls, fields, *, renew=True):
    class Reply:
        status = 200

        def __init__(self, obj):
            self.body = json.dumps(dict(data=obj)).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self, size):
            return self.body[:size]

    def transport(request, timeout):
        path = urlsplit(request.full_url).path
        if path == "/auth/token":
            calls.append(json.loads(request.data)["grant_type"])
            n = len(calls)
            return Reply(dict(access_token=f"fixture-access-{n}", refresh_token=f"fixture-refresh-{n}", **fields))
        assert path == "/broker/market-data/GGAL/depth"
        calls.append("depth")
        return Reply(dict(symbol="GGAL"))

    client = IOLRestReadOnly(tmp_path / "private", opener=SimpleNamespace(open=transport),
                             clock=lambda: clock[0], owner_managed_auth=True, allow_renew=renew)
    client._credentials = lambda: dict(grant_type="password")
    return client


@pytest.mark.parametrize("fields, renewal", [
    ({"expires_in": 3600}, 840),
    ({"expires_in": 900}, 840),
    ({"expires_in": 960, "expires_at": "2026-12-15T14:41:37Z"}, 840),
    ({"expires_in": 900, "expires_at": "2026-12-15T11:35:37-03:00"}, 540),
    ({"expires_in": 120}, 90),
    ({"expires_in": 120, "expires_at": "2026-12-15T14:26:37Z"}, 45),
])
def test_renew_by_earliest_lifetime_across_restart_and_never_grant_from_ws(tmp_path, fields, renewal):
    calls, clock = [], [NOW]
    client = owner(tmp_path, clock, calls, fields)
    client.authenticate()
    assert client.active["renew_at"] == NOW + renewal
    assert client.session_current and client.stream_bearer()
    clock[0] += renewal - 0.5
    next_owner = owner(tmp_path, clock, calls, fields)
    next_owner.authenticate()
    assert next_owner.active == client.active
    assert calls == ["password"]
    clock[0] += 0.5
    assert not next_owner.session_current and next_owner.stream_bearer() is None
    assert calls == ["password"]
    fields.pop("expires_at", None)
    next_owner.read_market_data("depth", "GGAL", "BCBA", "T1")
    assert calls == ["password", "refresh_token", "depth"]
    assert next_owner.session_current
    status = next_owner.access_window
    assert set(status) == {"relative_over_cap", "absolute", "renew_after_s", "limit_s"}
    assert status["relative_over_cap"] == (fields["expires_in"] > 900)
    assert all(type(v) in (bool, int) for v in status.values())


@pytest.mark.parametrize("invalid", ["2026-12-15T14:25:30Z", "2026-12-15T15:35:37", "bad", True])
def test_invalid_explicit_access_deadline_holds_before_get(tmp_path, invalid):
    calls, clock = [], [NOW]
    client = owner(tmp_path, clock, calls, dict(expires_in=900, expires_at=invalid))
    with pytest.raises(IOLRestError, match="IOL_REST_TOKEN_UNVERIFIED"):
        client.read_market_data("depth", "GGAL", "BCBA", "T1")
    assert calls == ["password"] and not client.session_current


def test_legacy_cache_has_no_renewable_age_and_late_reader_cannot_mint_one(tmp_path):
    calls, clock = [], [NOW]
    client = owner(tmp_path, clock, calls, dict(expires_in=3600))
    client.authenticate()
    legacy = dict(client.active)
    legacy.pop("grant_started_at", None)
    client.store.write_text(json.dumps(legacy))
    legacy_body = client.store.read_bytes()
    late = owner(tmp_path, clock, calls, dict(expires_in=3600), renew=False)
    with pytest.raises(IOLRestError, match="IOL_REST_AUTH_ON_HOLD"):
        late.authenticate()
    assert calls == ["password"] and client.store.read_bytes() == legacy_body
    restarted = owner(tmp_path, clock, calls, dict(expires_in=3600))
    restarted.authenticate()
    assert calls == ["password", "refresh_token"]
    assert restarted.active["grant_started_at"] == NOW


def test_gateway_reports_only_bounded_relative_metadata(tmp_path, tmp_path_factory):
    from tests.test_rc6_iol_migration_offhost import GGAL, open_fixture_iol_gateway, register
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (gateway, client, transport, _):
        register(client, "exit_reader")
        client.market_read("asset", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
        gateway._rest.access_window["unrecognized"] = "fixture"
        status = client.owner_status()
        assert status["access_window"] == dict(relative_over_cap=False, absolute=False,
                                                renew_after_s=840, limit_s=900)
        assert transport.calls == ["token", GGAL[0]]


def test_a_response_received_after_renewal_time_cannot_open_the_session(tmp_path):
    clock = [NOW]
    client = owner(tmp_path, clock, [], dict(expires_in=3))
    request = client._request
    def slow(*args, **kwargs):
        clock[0] += 4
        return request(*args, **kwargs)
    client._request = slow
    with pytest.raises(IOLRestError, match="IOL_REST_TOKEN_UNVERIFIED"):
        client.authenticate()
    assert not client.session_current and client.stream_bearer() is None
