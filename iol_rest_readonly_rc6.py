"""IOL REST market-data adapter for the existing RC6 market observation collector."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from hashlib import sha256
from http.client import IncompleteRead
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
from rc6_iol_identity_primitives import SYMBOL


SOURCE = "IOL_REST"
API = "https://api.iolinversiones.com"
CONFIG = Path("/opt/porota-trading/.env")
RESPONSE_LIMIT = 1024 * 1024
AUTH_RETRY_SECONDS = 10 * 60  # Existing pre-market guardian cadence.
# https://developers.iolinversiones.com/docs/auth documents a 15-minute access
# lifetime. Relative or absolute server deadlines can only shorten that ceiling.
ACCESS_LIFETIME_LIMIT = 15 * 60
ACCESS_RENEW_MARGIN = 60
MARKETS = frozenset({"BCBA", "NYSE", "NASDAQ"})
CURRENCIES = frozenset({"ARS", "USD", "USD_MEP", "USD_CCL"})
ASSET_TYPES = {"TIT. PUBLICOS": "BONOS", "OBLIGACIONES NEGOCIABLES": "OBLIGACIONES",
               "FONDO COMÚN DE INVERSIÓN": "FCI", "FONDOS COTIZ.": "ETFS"}


class IOLRestError(RuntimeError):
    def __init__(self, reason, *, status_code=None, retry_after=None, failure_class=None, normalization_diagnostic=None):
        super().__init__(reason)
        self.status_code = status_code
        self.retry_after = retry_after
        self.failure_class = failure_class
        self.normalization_diagnostic = normalization_diagnostic


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _object(value):
    return value if isinstance(value, dict) else {}


def _asset_family_label(data):
    """Check every explicit wire label before reducing the asset to its receipt."""
    from rc6_multisource_discovery import canonical_family

    labels = [data[k] for k in ("asset_type", "type", "provider_asset_type") if k in data]
    if (not ("asset_type" in data or "type" in data)
            or any(not isinstance(label, str) or not label.strip() for label in labels)
            or len({canonical_family(label) for label in labels}) != 1):
        error = IOLRestError("IOL_ASSET_FAMILY_UNVERIFIED")
        error.scanner_evidence = {"mapping": "canonical_family.v1", "source_family": "UNVERIFIED"}
        raise error
    # Preserve the original spelling and receipt hash for agreeing aliases.
    return labels[0]


def _retry_after_seconds(value, now):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value.strip()):
        return int(value.strip())
    try:
        at = parsedate_to_datetime(value)
        return max(0, math.ceil(at.timestamp() - now)) if at.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _repo_float(token):
    # The published references carry JSON numbers. Refuse a wire value which
    # would collapse to a different rate or amount on that round trip.
    value = float(token)
    if not math.isfinite(value) or Decimal(token) != Decimal(str(value)):
        raise ValueError("REPO_NUMBER_UNVERIFIED")
    return value


def _validate_quote_match_numbers(raw, payload):
    """Keep the documented P/current and X/shares comparison exact on the wire.

    The gateway receipt uses ordinary JSON numbers, while the stream parses
    with Decimal. Fail closed if a native match number would change on the
    existing JSON round trip; do not round, accept a tolerance, or change
    the value/type of any provider field. Unrelated fields are not subject
    to this native trade-match check.
    """
    fields = (("prices", "current"), ("volume", "shares"))

    def values(body):
        data = _object(body.get("data"))
        return tuple(_object(data.get(group)).get(field) for group, field in fields)

    decoded = values(payload)
    if not any(type(value) is float for value in decoded):
        return  # JSON integers and strings have not undergone float rounding.
    try:
        native = values(json.loads(raw, parse_float=Decimal))
        if any(type(value) is float and
               (not math.isfinite(value) or Decimal(str(value)) != exact)
               for value, exact in zip(decoded, native)):
            raise ValueError
    except (ArithmeticError, ValueError, TypeError):
        raise IOLRestError("IOL_REST_QUOTE_MATCH_NUMBER_UNVERIFIED") from None


def _repo_first_level(rows, *, diagnostic=None):
    """Reconcile exact economics or two disjoint sides, never add duplicate size."""
    if not rows:
        return None, "REPO_FIRST_LEVEL_MISSING"
    if len(rows) == 1:
        return rows[0], None
    sides = {}
    labels = []
    metadata = None
    differences = {"bid": set(), "ask": set()}
    conflict = None
    for row in rows:
        extra = {k: v for k, v in row.items() if k not in ("bid", "ask")}
        native = json.dumps(extra, sort_keys=True)
        if metadata is not None and native != metadata:
            return None, "REPO_FIRST_LEVEL_METADATA_CONFLICT"
        metadata = native
        present = set()
        for side in ("bid", "ask"):
            level = row.get(side)
            if level is None:
                continue
            if (not isinstance(level, dict) or not _positive(level.get("rate"))
                    or not _positive(level.get("amount"))):
                return None, "REPO_FIRST_LEVEL_INCOMPLETE"
            if side in sides:
                original = sides[side]
                fields = differences[side]
                for key in ("rate", "amount"):
                    if Decimal(str(original[key])) != Decimal(str(level[key])):
                        fields.add(key.upper())
                    elif type(original[key]) is not type(level[key]):
                        fields.add("NUMERIC_TYPE")
                # Every other side field, including clocks and identifiers,
                # must retain the same JSON value AND type.
                def other(value):
                    return json.dumps({k: v for k, v in value.items()
                                       if k not in ("rate", "amount")}, sort_keys=True)
                if other(original) != other(level):
                    fields.add("OTHER")
                if fields - {"NUMERIC_TYPE"} and conflict is None:
                    conflict = "REPO_FIRST_LEVEL_" + side.upper() + "_CONFLICT"
            else:
                sides[side] = level
            present.add(side)
        if not present:
            return None, "REPO_FIRST_LEVEL_AMBIGUOUS"
        labels.append(present)
    changed = any(differences.values())
    if changed and diagnostic is not None:
        encoded = json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        diagnostic["first_level_comparison"] = {
            "rows": len(rows), "parsed_rows_sha256": sha256(encoded).hexdigest(),
            "bid_count": sum("bid" in keys for keys in labels), "ask_count": sum("ask" in keys for keys in labels),
            "bid_diff": sorted(differences["bid"]), "ask_diff": sorted(differences["ask"])}
    if conflict:
        return None, conflict
    if all(keys == labels[0] for keys in labels):
        return rows[0], "REPEATED_NUMERIC_LEVEL" if changed else "REPEATED_LEVEL"
    if len(labels) == 2 and labels[0].isdisjoint(labels[1]):
        return {**rows[0], **sides}, "SEPARATE_SIDES"
    return None, "REPO_FIRST_LEVEL_AMBIGUOUS"


def _aware_time(value):
    if isinstance(value, str) and len(value) <= 40:
        try:
            at = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if at.tzinfo is not None:
                return at.isoformat()
        except ValueError:
            pass
    return None


def _token_text(value):
    return isinstance(value, str) and re.fullmatch(r"[!-~]{16,16384}", value) is not None


def _access_window(data, started):
    seconds = data.get("expires_in")
    if not _positive(seconds) or seconds > 86400:
        raise IOLRestError("IOL_REST_TOKEN_UNVERIFIED", status_code=401)
    lifetime = min(ACCESS_LIFETIME_LIMIT, seconds)
    if "expires_at" in data:
        try:
            deadline = datetime.fromisoformat(_aware_time(data["expires_at"])).timestamp()
        except (ValueError, TypeError, OverflowError, OSError):
            raise IOLRestError("IOL_REST_TOKEN_UNVERIFIED", status_code=401) from None
        lifetime = min(lifetime, deadline - started)
    if not _positive(lifetime):
        raise IOLRestError("IOL_REST_TOKEN_UNVERIFIED", status_code=401)
    early = lifetime - min(ACCESS_RENEW_MARGIN, lifetime / 4)
    return started + early, {
        "relative_over_cap": seconds > ACCESS_LIFETIME_LIMIT,
        "absolute": "expires_at" in data, "renew_after_s": int(early), "limit_s": ACCESS_LIFETIME_LIMIT,
    }


class IOLRestReadOnly:
    """Read-only wire and OAuth session for the IOL gateway owner."""

    source = SOURCE

    def __init__(self, state_dir, *, config=CONFIG, allow_renew=True, governor=None,
                 clock=time.time, opener=None, owner_managed_auth=False):
        self.directory = Path(state_dir)
        self.store = self.directory / "session.json"
        self.config = Path(config)
        self.allow_renew = allow_renew
        self.owner_managed_auth = owner_managed_auth and allow_renew
        self.governor = governor
        self.clock = clock
        self.opener = opener if opener is not None else build_opener(_NoRedirect)
        self.active = None
        self.auth_blocked = False
        self.wire_observer = None
        self.wire_guard = None
        self.wire_attempts = 0
        self.oauth_attempts = 0
        self.access_window = None
        self._local_grant_window = None
        self.wire_reserve = 0
        self.oauth_wire_reserve = 0

    @property
    def uses_wire_budget(self):
        return self.governor is not None

    @property
    def session_current(self):
        """Inspect the owner's token state without logging in or exposing it."""
        cached = self.active
        return (not self.auth_blocked and cached is not None
                and self._current(cached, self.clock()))

    @property
    def local_renewal_due(self):
        """The local grant reached its early boundary, with no renewal attempted."""
        window = self._local_grant_window
        cached = self.active
        if (not window or not self.owner_managed_auth or not self.allow_renew
                or self.auth_blocked or not isinstance(cached, dict)):
            return False
        started, due = window
        # _access_window deducts min(60 s, lifetime / 4). Bound telemetry
        # to that same margin without making the bearer usable during it.
        margin = min(ACCESS_RENEW_MARGIN, (due - started) / 3)
        return (due <= self.clock() < due + margin
                and (cached.get("grant_started_at"), cached.get("renew_at")) == window
                and self._reusable(cached, started) and self._local_grant_window is window
                and self.active is cached)

    def stream_bearer(self):
        """Give the in-process market stream the current owner's bearer without a grant."""
        cached = self.active
        if not self.auth_blocked and cached is not None and self._current(cached, self.clock()):
            return cached["access_token"]
        return None

    def _request(self, path, *, query=None, auth=None, token=None):
        headers = {"Accept": "application/json", "User-Agent": "Porota-Trading-RC6 (IOL REST market data)"}
        if auth is not None:
            if path != "/auth/token" or token is not None or query is not None:
                raise PermissionError("IOL_REST_AUTH_ROUTE_DENIED")
            headers["Content-Type"] = "application/json"
        elif not path.startswith(("/broker/market-data/", "/broker/assets/")) or not _token_text(token):
            raise PermissionError("IOL_REST_MARKET_ROUTE_DENIED")
        else:
            headers["Authorization"] = "Bearer " + token
        request = Request(API + path + ("?" + urlencode(query) if query else ""),
                          data=json.dumps(auth).encode() if auth is not None else None, headers=headers)
        if self.governor is not None:
            reserve = self.oauth_wire_reserve if auth is not None else self.wire_reserve
            if self.wire_guard is not None:
                self.governor.acquire(reserve=reserve, admit=lambda: self.wire_guard(auth is not None))
            elif reserve:
                self.governor.acquire(reserve=reserve)
            else:
                self.governor.acquire()
        if self.wire_guard is not None:
            self.wire_guard(auth is not None)
        self.wire_attempts += 1
        self.oauth_attempts += auth is not None
        started = time.monotonic()
        status = "TRANSPORT_ERROR"
        body_bytes = None
        wire_ended = None
        valid = False
        try:
            try:
                with self.opener.open(request, timeout=8) as response:
                    code = getattr(response, "status", None)
                    status = str(code) if type(code) is int else "HTTP_STATUS_UNAVAILABLE"
                    raw = response.read(RESPONSE_LIMIT + 1)
                    body_bytes = len(raw)
                    # HTTPResponse.read(amt) can return early at EOF without
                    # raising on Content-Length truncation. A valid JSON
                    # prefix is not a complete receipt. Preserve the existing
                    # oversize guard when the read hit our deliberate limit.
                    remaining = getattr(response, "length", None)
                    if body_bytes <= RESPONSE_LIMIT and type(remaining) is int and remaining > 0:
                        raise IncompleteRead(b"", remaining)
                wire_ended = time.monotonic()
            except HTTPError as exc:
                with exc:
                    status = str(exc.code)
                    retry_after = _retry_after_seconds(exc.headers.get("Retry-After", ""), self.clock())
                    if exc.code == 429 and self.governor is not None:
                        self.governor.trip(retry_after)
                    raise IOLRestError("IOL_REST_HTTP_ERROR", status_code=exc.code,
                                       retry_after=retry_after) from None
            except (URLError, TimeoutError, OSError, IncompleteRead) as error:
                if isinstance(error, IncompleteRead):
                    # A rejected/incomplete HTTP envelope cannot establish
                    # the clean local-grant transition.
                    self._local_grant_window = None
                status = "TRANSPORT_ERROR"
                raise IOLRestError("IOL_REST_TRANSPORT_UNAVAILABLE", failure_class="TRANSPORT") from None
            try:
                if len(raw) > RESPONSE_LIMIT:
                    raise ValueError
                payload = (json.loads(raw, parse_float=_repo_float, parse_constant=_repo_float)
                           if path == "/broker/market-data/repos/quotes" else json.loads(raw))
                if not isinstance(payload, dict) or payload.get("error") is not None or payload.get("data") is None:
                    raise ValueError
                if path.startswith("/broker/market-data/") and path.endswith("/quote"):
                    _validate_quote_match_numbers(raw, payload)
            except (UnicodeError, ValueError):
                raise IOLRestError("IOL_REST_RESPONSE_UNVERIFIED") from None
            valid = True
            return payload["data"]
        finally:
            ended = time.monotonic() if wire_ended is None else wire_ended
            if status == "200" and not valid:
                # A rejected envelope is indistinguishable from a good read
                # in the HTTP counters. Never infer a clean transition from it.
                self._local_grant_window = None
            feedback = getattr(self.governor, "record_response", None)
            if feedback is not None:
                feedback(market_read=auth is None, status=status, elapsed=ended - started, valid=valid)
            if self.wire_observer is not None:
                endpoint = "oauth" if auth is not None else (
                    "asset" if path.startswith("/broker/assets/") else path.rsplit("/", 1)[-1])
                self.wire_observer(endpoint, started, ended, status, body_bytes)

    def _credentials(self):
        from scripts.porota_rootless_host import Hold, parse_env, read_regular

        try:
            config = parse_env(read_regular(self.config).decode("utf-8-sig"))
        except (Hold, OSError, TypeError, ValueError):
            raise IOLRestError("IOL_REST_CONFIG_UNAVAILABLE", status_code=401) from None
        username, password = config.get("IOL_USERNAME"), config.get("IOL_PASSWORD")
        if config.get("IOL_ENABLED", "").lower() != "true" or not username or not password:
            raise IOLRestError("IOL_REST_CREDENTIALS_UNCONFIGURED", status_code=401)
        return {"grant_type": "password", "username": username, "password": password}

    def _cached(self):
        from scripts.porota_rootless_host import Hold, read_regular

        try:
            status = self.store.lstat()
        except FileNotFoundError:
            return {}
        if status.st_uid != os.geteuid() or status.st_mode & 0o077 or status.st_nlink != 1:
            raise IOLRestError("IOL_REST_TOKEN_CUSTODY_UNVERIFIED", status_code=401)
        try:
            return _object(json.loads(read_regular(self.store, 65536)))
        except (Hold, OSError, UnicodeError, ValueError):
            raise IOLRestError("IOL_REST_TOKEN_CUSTODY_UNVERIFIED", status_code=401) from None

    @staticmethod
    def _current(cached, now):
        return (_token_text(cached.get("access_token")) and _positive(cached.get("renew_at"))
                and now < cached["renew_at"])

    @classmethod
    def _reusable(cls, cached, now):
        # Older releases stored only the computed refresh deadline. A process
        # restart must never reinterpret that as the start of a new lifetime.
        started = cached.get("grant_started_at")
        return (cls._current(cached, now) and type(started) in (int, float) and 0 <= started <= now
                and cached["renew_at"] <= started + ACCESS_LIFETIME_LIMIT - ACCESS_RENEW_MARGIN)

    def _session(self, now):
        from scripts.porota_rootless_host import private_dir, user_lock, write_json

        if not self.allow_renew:
            cached = self._cached()
            if self._reusable(cached, now):
                return cached
            raise IOLRestError("IOL_REST_AUTH_ON_HOLD", status_code=401)

        private_dir(self.directory)
        with user_lock(self.directory / "session.lock"):
            cached = self._cached()
            if self._reusable(cached, now):
                return cached
            if _positive(cached.get("retry_at")) and now < cached["retry_at"]:
                raise IOLRestError("IOL_REST_AUTH_ON_HOLD", status_code=401)
            refresh = cached.get("refresh_token")
            try:
                if _token_text(refresh):
                    try:
                        data = self._request("/auth/token", auth={"grant_type": "refresh_token", "refresh_token": refresh})
                    except IOLRestError as error:
                        if error.status_code not in (400, 401):
                            raise
                        data = self._request("/auth/token", auth=self._credentials())
                else:
                    data = self._request("/auth/token", auth=self._credentials())
                data = _object(data)
                access, refresh = data.get("access_token"), data.get("refresh_token")
                if not _token_text(access) or not _token_text(refresh):
                    raise IOLRestError("IOL_REST_TOKEN_UNVERIFIED", status_code=401)
                renew_at, window = _access_window(data, now)
                if renew_at <= self.clock():
                    raise IOLRestError("IOL_REST_TOKEN_UNVERIFIED", status_code=401)
            except IOLRestError as error:
                if error.failure_class == "WIRE_WINDOW":
                    raise  # An off-hours request did not invalidate the OAuth session.
                write_json(self.store, {"retry_at": now + max(AUTH_RETRY_SECONDS, error.retry_after or 0)})
                raise
            state = {"access_token": access, "refresh_token": refresh,
                     "grant_started_at": now, "renew_at": renew_at}
            if self.owner_managed_auth and _positive(cached.get("reauth_after")):
                state["reauth_after"] = cached["reauth_after"]
            write_json(self.store, state)
            self.access_window = window
            self._local_grant_window = (now, renew_at)
            return state

    def authenticate(self):
        if self.auth_blocked:
            raise IOLRestError("IOL_REST_AUTH_ON_HOLD", status_code=401)
        now = self.clock()
        if self.active is None or now >= self.active["renew_at"]:
            # A lock failure, rejected grant or cache read must not leave a
            # pending signal from the previous, still resident access record.
            self._local_grant_window = None
            try:
                self.active = self._session(now)
            except IOLRestError:
                if not self.owner_managed_auth:
                    self.auth_blocked = True
                raise

    def _invalidate_owned_access(self):
        from scripts.porota_rootless_host import Hold, user_lock, write_json

        rejected = self.active["access_token"]
        self._local_grant_window = None
        self.active = None
        now = self.clock()
        try:
            with user_lock(self.directory / "session.lock"):
                cached = self._cached()
                if cached.get("access_token") != rejected:
                    return  # preserve a newer session
                previous = cached.get("reauth_after")
                if _positive(previous) and previous > now:
                    state = {"refresh_token": cached["refresh_token"],
                             "reauth_after": previous, "retry_at": previous}
                else:
                    state = {"refresh_token": cached["refresh_token"],
                             "reauth_after": now + AUTH_RETRY_SECONDS}
                write_json(self.store, state)
        except (Hold, OSError, IOLRestError, KeyError):
            # The next request must not replay a token whose invalidation
            # could not be durably written by this owner.
            self.auth_blocked = True

    def _get(self, path, params):
        self.authenticate()
        try:
            return self._request(path, query=params, token=self.active["access_token"])
        except IOLRestError as error:
            if self.owner_managed_auth and error.status_code == 401:
                self._invalidate_owned_access()
            elif not self.owner_managed_auth and error.status_code in (401, 403):
                self.auth_blocked = True
            raise

    def read_market_data(self, endpoint, symbol, market, term):
        """Return one provider response without rebuilding or merging its clocks."""
        if (endpoint not in {"quote", "depth"} or not isinstance(symbol, str)
                or not SYMBOL.fullmatch(symbol) or market not in MARKETS
                or term not in {"T0", "T1"}):
            raise IOLRestError("IOL_REST_MARKET_IDENTITY_UNSUPPORTED")
        return self._get(f"/broker/market-data/{quote(symbol, safe='')}/{endpoint}",
                         {"market": market, "term": term})

    def read_daily_bars(self, symbol, market, start, end):
        from rc6_iol_daily_bar import MAX_DAILY_SOURCE_ROWS, normalization_diagnostic
        result = self._bars_response(symbol, market, start, end)
        if len(result["bars"]) > MAX_DAILY_SOURCE_ROWS:
            reason = "IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED"
            raise IOLRestError(reason, normalization_diagnostic=normalization_diagnostic(result, reason))
        return result

    def read_eod_session(self, symbol, market, session):
        """Single-day wire body for the gateway's EOD selector, never a daily series.

        _request enforces RESPONSE_LIMIT before decoding. The data can include
        trades as well as the daily record, so count days only after selection.
        """
        return self._bars_response(symbol, market, session, session)

    def _bars_response(self, symbol, market, start, end):
        from rc6_iol_daily_bar import normalization_diagnostic
        if (not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol) or market not in MARKETS
                or type(start) is not date or type(end) is not date or not 0 <= (end - start).days <= 365):
            raise IOLRestError("IOL_REST_HISTORICAL_QUERY_UNSUPPORTED")
        result = self._get(f"/broker/market-data/{quote(symbol, safe='')}/bars",
                           {"market": market, "from": f"{start} 00:00:00", "to": f"{end} 23:59:59"})
        if isinstance(result, dict) and (result.get("symbol"), result.get("market")) != (symbol, market):
            reason = "IOL_REST_HISTORICAL_IDENTITY_MISMATCH"
            raise IOLRestError(reason, normalization_diagnostic=normalization_diagnostic(result, reason))
        if (not isinstance(result, dict) or not isinstance(result.get("bars"), list)
                or type(result.get("total_bars")) is not int
                or result["total_bars"] != len(result["bars"])):
            reason = "IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED"
            raise IOLRestError(reason, normalization_diagnostic=normalization_diagnostic(result, reason))
        return result

    def _quote(self, symbol, market, term, *, include_depth=True):
        data = _object(self.read_market_data("quote", symbol, market, term))
        if (data.get("symbol"), str(data.get("market", "")).upper(),
                str(data.get("settlement_term", "")).upper()) != (symbol, market, term):
            raise IOLRestError("IOL_REST_QUOTE_IDENTITY_UNVERIFIED")
        quote_at = _aware_time(data.get("last_updated"))
        result = {"last": _object(data.get("prices")).get("current"),
                  "variation_pct": _object(data.get("change")).get("percent"),
                  "cash_volume": _object(data.get("volume")).get("amount"),
                  "provider_observed_at": quote_at,
                  "currency": data.get("currency") if data.get("currency") in CURRENCIES else None}
        if not include_depth:
            return result
        try:
            result.update(self._quote_depth(symbol, market, term, result["currency"]))
        except IOLRestError as error:
            if error.status_code in (401, 403, 429):
                raise
        return result

    def _quote_depth(self, symbol, market, term, currency):
        depth = _object(self.read_market_data("depth", symbol, market, term))
        result = {}
        book_at = _aware_time(depth.get("last_updated"))
        if (depth.get("symbol"), str(depth.get("market", "")).upper(),
                str(depth.get("settlement_term", "")).upper()) == (symbol, market, term):
            if depth.get("currency") and depth["currency"] != currency:
                return result
            result["provider_book_at"] = book_at
            for side, key in (("bid", "bids"), ("ask", "asks")):
                levels = depth.get(key)
                if isinstance(levels, list) and levels:
                    top = _object(levels[0])
                    if _positive(top.get("price")) and _positive(top.get("size")):
                        result[side] = top["price"]
                        result[side + "_size"] = top["size"]
        return result

    def _asset(self, symbol, market):
        data = _object(self._get(f"/broker/assets/{quote(symbol, safe='')}", {"market": market}))
        if data.get("symbol") != symbol or str(data.get("market", "")).upper() != market:
            raise IOLRestError("IOL_REST_ASSET_IDENTITY_UNVERIFIED")
        trading = _object(data.get("trading_info"))
        raw_type = _asset_family_label(data)
        # Only the local MERV model relies on these minima as binding guards.
        # An omitted constraint and an uninterpretable one are not equivalent.
        # Keep the reason, never copy malformed provider values into receipts.
        invalid = {}
        if (symbol, market, data.get("currency")) == ("MERV", "BCBA", "ARS"):
            if "trading_info" in data and not isinstance(data["trading_info"], dict):
                invalid["trading_info"] = "INVALID_TYPE"
            for field in ("lot_size", "minimum_quantity", "minimum_investment"):
                if field not in trading:
                    continue
                value = trading[field]
                if type(value) not in (int, float):
                    invalid[field] = "INVALID_TYPE"
                elif type(value) is float and not math.isfinite(value):
                    invalid[field] = "NON_FINITE"
                elif value < 0:
                    invalid[field] = "NEGATIVE"
        links = data.get("related_symbols")
        # A malformed map and an omitted one have different diagnostic value.
        # Keep no arbitrary strings from a malformed provider payload.
        related = ({key: links.get(key) for key in ("ars", "dollar", "cable")}
                   if isinstance(links, dict) else [])
        return {"symbol": symbol, "market": market, "currency": data.get("currency"),
                "type": ASSET_TYPES.get(raw_type.strip().upper(), raw_type),
                "provider_asset_type": raw_type,
                **({"related_symbols": related} if links is not None else {}),
                "description": data.get("description") or data.get("name"),
                "units_per_lot": data.get("units_per_lot"),
                "term": data.get("default_settlement_term"),
                **({"provider_trading_info_invalid": invalid} if invalid else {}),
                "provider_trading_info": {key: trading[key] for key in
                    ("lot_size", "minimum_quantity", "minimum_investment") if _positive(trading.get(key))}}

    def _options(self, symbol, market):
        data = self._get(f"/broker/market-data/{quote(symbol, safe='')}/options", {"market": market})
        if not isinstance(data, list):
            raise IOLRestError("IOL_REST_OPTIONS_UNVERIFIED")
        rows = []
        for item in data:
            item = _object(item)
            if not SYMBOL.fullmatch(str(item.get("symbol", ""))):
                continue
            fields = _object(item.get("option"))
            book = _object(item.get("book"))
            quotes = _object(item.get("quotes"))
            rows.append({"symbol": item["symbol"],
                         "option_type": fields.get("type"),
                         "strike_price": fields.get("strike_price"),
                         "expiration": fields.get("expiration_date") or fields.get("expiration"),
                         "volume": quotes.get("volume") if _positive(quotes.get("volume")) else None,
                         "is_stale": True,  # No native market timestamp in this response.
                         "bid_price": _object(book.get("bid")).get("price"),
                         "ask_price": _object(book.get("ask")).get("price")})
        if data and not rows:
            raise IOLRestError("IOL_REST_OPTIONS_UNVERIFIED")
        return {"underlying": symbol, "options": rows}

    def _repo_terms(self, currency):
        terms = self._get("/broker/market-data/repos/terms", {"currency": currency})
        if not isinstance(terms, list):
            raise IOLRestError("IOL_REST_REPO_TERMS_UNVERIFIED")
        zone = ZoneInfo("America/Argentina/Buenos_Aires")
        today = datetime.fromtimestamp(self.clock(), zone).date()
        by_days, seen_ids, repeated_ids = {}, set(), set()
        for entry in terms:
            row = _object(entry)
            days, term_id = row.get("term_days"), row.get("term_id")
            if type(days) is not int or days <= 0 or type(term_id) is not int or term_id <= 0:
                continue
            if term_id in seen_ids:
                repeated_ids.add(term_id)
            seen_ids.add(term_id)
            # Even conflicting provider rows with a bad date invalidate the tenor.
            if days in by_days:
                by_days[days] = None
                continue
            by_days[days] = None
            # The query scopes older responses that omit currency. An explicit
            # conflicting currency must never be relabelled by that query.
            if "currency" in row and row["currency"] != currency:
                continue
            try:
                stamp = datetime.fromisoformat(row["due_date"].replace("Z", "+00:00"))
                # due_date names a civil maturity, including provider encodings
                # at midnight UTC. It is never the timestamp of a book event.
                due = stamp.date()
            except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
                continue
            if (due - today).days == days and es_dia_habil_operativo(due):
                by_days[days] = row
        # IOL's three-business-day reference must not fan out over all tenors.
        sessions = []
        day = today + timedelta(days=1)
        while len(sessions) < 3 and day.year in ANIOS_AUDITADOS:
            if es_dia_habil_operativo(day):
                sessions.append((day - today).days)
            day += timedelta(days=1)
        return {days: by_days[days] for days in sessions
                if by_days.get(days) and by_days[days]["term_id"] not in repeated_ids}

    def _repo_quote(self, currency, days, term, *, diagnostic=None):
        def unavailable(code):
            if diagnostic is not None:
                diagnostic["book_reason"] = code
            return None

        book = self._get("/broker/market-data/repos/quotes", {"currency": currency, "term_id": term["term_id"]})
        if not isinstance(book, list):
            return unavailable("REPO_FORMAT_UNVERIFIED")
        if not book:
            return unavailable("REPO_EMPTY_RESPONSE")
        first = [row for row in book if isinstance(row, dict)
                 and type(row.get("position")) is int and row["position"] == 1]
        if len(book) == 1 and isinstance(book[0], dict) and "position" not in book[0]:
            first = book  # Historical single-level responses remain reference only.
        comparison = {}
        best, resolution = _repo_first_level(first, diagnostic=comparison)
        if diagnostic is not None:
            diagnostic.update(comparison)
        if best is None:
            return unavailable(resolution)
        if any(key in best and (type(best[key]) is not type(expected) or best[key] != expected)
               for key, expected in (
                ("term_id", term["term_id"]), ("term_days", days), ("currency", currency))):
            return unavailable("REPO_IDENTITY_MISMATCH")
        if "due_date" in best:
            try:
                dates = [datetime.fromisoformat(record["due_date"].replace("Z", "+00:00")).date()
                         for record in (best, term)]
            except (KeyError, TypeError, AttributeError, ValueError):
                return unavailable("REPO_MATURITY_INVALID")
            if dates[0] != dates[1]:
                return unavailable("REPO_MATURITY_MISMATCH")
        sides = {}
        for side in ("bid", "ask"):
            level = _object(best.get(side))
            if _positive(level.get("rate")) and _positive(level.get("amount")):
                sides[side] = {"rate": level["rate"], "amount": level["amount"]}
        if not sides:
            return unavailable("REPO_NO_POSITIVE_RATE_AND_AMOUNT")
        if ("bid" in sides and "ask" in sides
                and Decimal(str(sides["bid"]["rate"])) > Decimal(str(sides["ask"]["rate"]))):
            return unavailable("REPO_CROSSED_BID_ASK")
        if resolution and diagnostic is not None:
            diagnostic["first_level_resolution"] = resolution
        bid = sides.get("bid", {})
        # Keep missing distinct from explicitly invalid without forwarding
        # arbitrary provider text into the persisted reference.
        maximum = term.get("max_amount")
        return {"term_days": days, "term_id": term["term_id"], "side": "COLOCADORA", "currency": currency,
                "due_date": term.get("due_date"), "minimum_amount": term.get("min_amount"),
                **({"maximum_amount": maximum if type(maximum) in (int, float) else None}
                   if "max_amount" in term else {}),
                "tna": bid.get("rate"), "available_amount": bid.get("amount"),
                "provider_book_sides": sides, "book_position": best.get("position"), **comparison,
                "received_at": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(),
                # The published envelope has no per-book provider timestamp.
                "reference_only": True, "transport": SOURCE}

    def _repos(self, currency):
        rates = []
        for days, term in self._repo_terms(currency).items():
            quote = self._repo_quote(currency, days, term)
            if quote is not None:
                rates.append(quote)
        return {"rates": rates}

    def call(self, name, arguments):
        if name not in {"get_asset_quote", "get_asset_info", "get_options_chain", "get_caucion_rates"}:
            raise IOLRestError("IOL_REST_CAPABILITY_UNVERIFIED")
        if name == "get_caucion_rates":
            currency = arguments.get("currency")
            if currency not in ("ARS", "USD") or arguments.get("caucion_type") != "colocadora":
                raise IOLRestError("IOL_REST_MARKET_IDENTITY_UNSUPPORTED")
            return self._repos(currency)
        symbol = str(arguments.get("symbol", "")).upper()
        market = str(arguments.get("market", "BCBA")).upper()
        if not SYMBOL.fullmatch(symbol) or market not in MARKETS:
            raise IOLRestError("IOL_REST_MARKET_IDENTITY_UNSUPPORTED")
        if name == "get_asset_info":
            return self._asset(symbol, market)
        if name == "get_options_chain":
            return self._options(symbol, market)
        term = str(arguments.get("term", "")).upper()
        if term not in {"T0", "T1"}:
            raise IOLRestError("IOL_REST_MARKET_IDENTITY_UNSUPPORTED")
        return self._quote(symbol, market, term)
