"""Catalogue demand admission must be cheap until a valid applicable request."""
from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from threading import Lock

import rc6_iol_market_gateway as gateway
from iol_rest_readonly_rc6 import IOLRestError

KEY = ("GD30", "BONOS", "BYMA", "ARS", "A-24HS")
GENERATION = "9" * 64
CLOSED = datetime.fromisoformat("2026-12-26T09:00:00-03:00")
OPEN = datetime.fromisoformat("2026-12-28T11:00:00-03:00")
PREOPEN = datetime.fromisoformat("2026-12-28T10:20:00-03:00")
LATE = datetime.fromisoformat("2026-12-28T17:30:00-03:00")


class TestGatewayScopeDemand(TestCase):
    def setUp(self):
        self.now = CLOSED
        self.refresh_calls = []
        self.native_calls = []
        self.owner = gateway.IOLMarketGateway.__new__(gateway.IOLMarketGateway)
        o = self.owner
        o._clock = lambda: self.now
        o._generation = GENERATION
        o._role_permitted = lambda role,pid: pid == 17
        o._reference_permitted = lambda pid: pid == 17
        o._response = lambda state, **kw: {"state":state, **kw}
        o._demand = lambda **kw: self.native_calls.append(kw) or {"state":"QUEUED"}
        o.scope_refresh_on_demand = lambda: self.refresh_calls.append(self.now) or True
        o._scope = SimpleNamespace(state="CURRENT", allowed={"scanner":frozenset({KEY}),
                      "exit_reader":frozenset({KEY})}, daily_symbols={}, reference_symbols={}, verified_t1=frozenset())
        # Validated request capture's rest object is a non-provider stand-in.
        o._rest = SimpleNamespace(governor=object(), wire_attempts=0, oauth_attempts=0, allow_renew=True)
        o._wire_reserves = lambda *_: (0,0)
        o._exit_wire_plan = lambda *_: 0
        o._shared_entry_reserves = lambda *_: (0,0,0)
        o._scanner_wire = None
        o._read_reference = lambda *args: self.native_calls.append(args) or {"synthetic":True}
        o._prepare_trades = lambda identities: {"state":"STREAM_ACCEPTED","identities":identities}
        o._trade_coverage = o._prepare_trades

    def request(self, op, **args):
        return self.owner._dispatch({"op":op, "session_generation":GENERATION, **args},peer_pid=17)

    def reference(self, method, arguments, *, consumer="collector"):
        return self.request("iol_scheduled_reference", consumer=consumer, method=method,
                            arguments=arguments,allow_renew=True)

    def capture(self, method, arguments, consumer="collector"):
        return self.owner._capture(endpoint=method, identity=None,priority="DISCOVERY",consumer=consumer,
                                   peer_pid=17,arguments=arguments)

    def test_closed_stream_and_scanner_dont_restore_catalogue_or_queue(self):
        def assert_closed(row):
            self.assertEqual(row["state"],"IOL_GATEWAY_MARKET_WINDOW_CLOSED")
        for op in ("iol_prepare_trades","iol_trade_coverage"):
            assert_closed(self.request(op,consumer="scanner",identities=[list(KEY)]))
        assert_closed(self.request("iol_recent_trades",consumer="scanner",limit=1))
        assert_closed(self.request("iol_scalping_trades",consumer="scalping",identity=list(KEY)))
        assert_closed(self.request("iol_trade_activity",consumer="scanner",identities=[list(KEY)],after=None,wait_ms=0))
        co = self.owner
        role_endpoint=next(iter(gateway.ROLE_ENDPOINTS["scanner"]))
        role_priority=next(iter(gateway.ROLE_PRIORITIES["scanner"]))
        assert_closed(self.request("iol_market_read",consumer="scanner",identity=list(KEY),endpoint=role_endpoint,
                                   priority=role_priority))
        self.assertEqual(co._capture(endpoint=role_endpoint,identity=KEY,priority=role_priority,
                         consumer="scanner",peer_pid=17)["state"],"IOL_GATEWAY_MARKET_WINDOW_CLOSED")
        self.assertEqual(self.refresh_calls,[])
        self.assertEqual(self.native_calls,[])

    def test_preopen_and_open_stream_controls_validate_payload_first(self):
        for at in (PREOPEN,OPEN):
            self.now=at
            self.refresh_calls.clear()
            self.assertEqual(self.request("iol_prepare_trades",consumer="scanner",identities=[])["state"],
                             "IOL_GATEWAY_SUBSCRIPTION_LIMIT")
            self.assertEqual(self.request("iol_recent_trades",consumer="scanner",limit=True)["state"],
                             "IOL_GATEWAY_SUBSCRIPTION_LIMIT")
            self.assertEqual(self.request("iol_scalping_trades",consumer="scalping",identity=["malformed"])["state"],
                             "IOL_GATEWAY_EXACT_IDENTITY_REQUIRED")
            self.assertEqual(self.refresh_calls,[])
            self.assertEqual(self.request("iol_prepare_trades",consumer="scanner",identities=[list(KEY)])["state"],
                             "STREAM_ACCEPTED")
            self.assertEqual(len(self.refresh_calls),1)

    def test_daily_date_precheck_before_projection_then_native_guard_rechecks_identity(self):
        from rc6_iol_daily_eod import latest_complete_session
        # Use the actual calendar implementation and exact latest valid session.
        complete=latest_complete_session(self.now, "BCBA")
        self.assertIsNotNone(complete)
        real={"symbol":KEY[0],"market":"BCBA","session":complete.isoformat()}
        wrong={**real,"session":"2026-12-31"}
        self.assertEqual(self.reference("get_daily_eod_reference",wrong)["state"],
                         "IOL_DAILY_SESSION_NOT_COMPLETE")
        self.assertEqual(self.capture("get_daily_eod_reference",wrong)["state"],
                         "IOL_DAILY_SESSION_NOT_COMPLETE")
        self.assertEqual(self.refresh_calls,[])
        self.assertEqual(self.native_calls,[])
        self.assertEqual(self.reference("get_daily_eod_reference",real)["state"],"QUEUED")
        self.assertEqual(self.refresh_calls,[])
        # Callback success alone does not authorize this symbol; actual wire
        # guard rejects absent/ambiguous native identity before read_reference.
        self.assertEqual(self.capture("get_daily_eod_reference",real)["state"],
                         "IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
        self.assertEqual(len(self.refresh_calls),1)
        self.owner._scope.daily_symbols={(KEY[0],"BCBA"):(KEY,)}
        self.assertEqual(self.capture("get_daily_eod_reference",real)["state"],"OK")
        self.assertEqual(len(self.refresh_calls),2)
        self.assertEqual(self.native_calls[-1][0],"get_daily_eod_reference")
        self.assertEqual(self.owner._rest.wire_attempts,0) # synthetic, no provider

    def test_native_late_reference_precheck_preserves_exact_t1_proof(self):
        self.now=LATE
        args={"symbol":KEY[0],"market":"BCBA"}
        self.assertEqual(self.reference("get_asset_info",args)["state"],"QUEUED")
        self.assertEqual(self.refresh_calls,[])
        self.assertEqual(self.capture("get_asset_info",args)["state"],"IOL_GATEWAY_LATE_REFERENCE_SCOPE_DENIED")
        # Bonds are excluded after regular BYMA closure, even when attested.
        self.owner._scope.reference_symbols={(KEY[0],"BCBA"):(KEY,)}
        self.owner._scope.verified_t1=frozenset({KEY})
        self.assertEqual(self.capture("get_asset_info",args)["state"],"IOL_GATEWAY_LATE_REFERENCE_SCOPE_DENIED")
        # Only the verified T+1 late equities/CEDEAR/option class can read.
        late_key=("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
        args={"symbol":late_key[0],"market":"BCBA"}
        self.owner._scope.reference_symbols={(late_key[0],"BCBA"):(late_key,)}
        self.owner._scope.verified_t1=frozenset({late_key})
        self.assertEqual(self.capture("get_asset_info",args)["state"],"OK")
        self.assertEqual(self.native_calls[-1][-1],late_key)
        self.assertEqual(len(self.refresh_calls),3)

    def test_scope_independent_routes_keep_existing_calendar_without_refresh(self):
        from rc6_fund_nav_history import required_valuation_date
        date=required_valuation_date(self.now)
        args={"symbol":"FUNDX","market":"BCBA"}
        for method,values in (("get_fci_asset_info",args),("get_fci_daily_closes",{**args,"valuation_date":date.isoformat()})):
            self.assertEqual(self.reference(method,values)["state"],"QUEUED")
            self.assertEqual(self.capture(method,values)["state"],"OK")
        self.assertEqual(self.reference("authenticate",{},consumer="health")["state"],"QUEUED")
        self.assertEqual(self.capture("authenticate",{},consumer="health")["state"],"OK")
        # Explicit release probe is not the ordinary authentication call.
        self.assertEqual(self.reference("verify_rest",{},consumer="health")["state"],"QUEUED")
        self.assertEqual(self.refresh_calls,[])
        self.assertEqual(self.capture("verify_rest",{},consumer="health")["state"],"OK")
        self.assertEqual(len(self.refresh_calls),1)
        self.now=OPEN
        repo={"currency":"ARS","caucion_type":"colocadora"}
        self.assertEqual(self.reference("get_caucion_terms",repo)["state"],"QUEUED")
        self.assertEqual(self.capture("get_caucion_terms",repo)["state"],"OK")
        self.assertEqual(len(self.refresh_calls),1)
        self.now=CLOSED
        self.assertEqual(self.reference("get_caucion_rate",{**repo,"term_days":"7"})["state"],
                         "IOL_GATEWAY_MARKET_WINDOW_CLOSED")
        self.assertEqual(len(self.refresh_calls),1)

    def test_failed_scope_refresh_never_calls_read_reference_and_exit_bypasses_refresh(self):
        self.now=OPEN
        self.owner.scope_refresh_on_demand=lambda: self.refresh_calls.append(self.now) or False
        args={"symbol":KEY[0],"market":"BCBA"}
        self.assertEqual(self.capture("get_asset_info",args)["state"],"IOL_GATEWAY_CATALOG_SCOPE_UNVERIFIED")
        self.assertEqual(self.native_calls,[])
        self.assertEqual(len(self.refresh_calls),1)
        # Existing EXIT control still uses its exact independently held scope;
        # the original market and provider validation remain in _capture.
        role_endpoint=next(iter(gateway.ROLE_ENDPOINTS["exit_reader"]))
        role_priority=next(iter(gateway.ROLE_PRIORITIES["exit_reader"]))
        self.assertEqual(self.request("iol_market_read",consumer="exit_reader",identity=list(KEY),
                                      endpoint=role_endpoint,priority=role_priority)["state"],"QUEUED")
        self.assertEqual(len(self.refresh_calls),1)


    def test_actual_scope_retirement_releases_old_daily_and_exit_cache_pins(self):
        o=self.owner
        o._scope_lock=Lock()
        o._scope=None
        o.trade_stream=None
        o._assets={}
        o._fi_exit_assets={}
        o._fi_assets={}
        allowed={"scanner":(KEY,),"exit_reader":(KEY,)}
        o.refresh_scope(allowed,opened=(KEY,),reference_allowed=(KEY,))
        old=o._scope
        fresh=SimpleNamespace(scope=old,book_sha256="")
        reused=SimpleNamespace(scope=old,book_sha256="a"*64)
        raw_asset=object()
        o._pending_daily_asset=(old,"daily",object())
        o._fi_assets={"fresh":(KEY,raw_asset,"clock",fresh),
                      "reused":(KEY,raw_asset,"clock",reused)}
        o._fi_exit_assets[KEY]=reused
        o.refresh_scope(allowed,opened=(KEY,),reference_allowed=(KEY,))
        self.assertIs(o._scope,old)
        self.assertIs(o._pending_daily_asset[0],old)
        self.assertIs(o._fi_assets["fresh"][-1],fresh)
        # Actual retirement: preserve fresh raw native receipt, remove old
        # optimization pins, and reject stale reuse of a prior Book1.
        o.refresh_scope({"scanner":(),"exit_reader":()},opened=(KEY,),reference_allowed=())
        self.assertIsNot(o._scope,old)
        self.assertIsNone(o._pending_daily_asset)
        self.assertEqual(o._fi_exit_assets,{})
        self.assertEqual(o._fi_assets,{"fresh":(KEY,raw_asset,"clock",None)})
        o._pending_daily_asset=(o._scope,"daily",object())
        o.note_scope_refresh_failed()
        self.assertIsNone(o._pending_daily_asset)
        self.assertEqual(o._scope.state,"LAST_VERIFIED")
