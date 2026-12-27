"""Authenticated read-only JSON-RPC adapter for the IOL MCP.

The adapter permits only market-data tools.  It may refresh the existing OAuth
session after a 401 using the bootstrap's refresh token; it never logs
credentials and never invokes an execution tool.
"""
from __future__ import annotations

import base64
import fcntl
import json
import os
from pathlib import Path
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

# These tools are market-data/reference reads only. They cannot access account state
# or execute, validate, cancel, or schedule any transaction.
# These are the only MCP capabilities that can enrich instrument evidence
# without reading account state or invoking an order/validation route.  The
# remaining discovered tools stay inventoried but are deliberately denied.
READ_ONLY_MARKET_TOOLS = frozenset({
    "get_asset_info",
    "get_asset_quote",
    "get_price_history",
    "get_intraday_prices",
    "get_fixed_income_analytics",
    "simulate_fixed_income_by_amount",
    "simulate_fixed_income_by_nominals",
    "get_options_chain",
    "get_caucion_rates",
    "get_caucion_rate",
    "get_caucion_guarantee_assets",
    "get_fci_funds",
    "get_next_corporate_events",
})
FORBIDDEN_ACCOUNT_OR_EXECUTION_TOOLS = frozenset({
    "get_portfolio", "get_balance", "get_ddjj", "get_order_status",
    "get_activities", "validate_order", "place_order", "cancel_order",
    "buy_ggal_at_50_cents", "get_stop_loss_and_take_profit",
    "create_stop_loss_or_take_profit", "delete_stop_loss_or_take_profit",
    "validate_caucion", "place_caucion",
    "validate_fci_subscription", "subscribe_fci",
    "validate_fci_redemption", "redeem_fci",
})
ALLOWED_TOOLS = READ_ONLY_MARKET_TOOLS
IOL_READ_ONLY_INVENTORY = ALLOWED_TOOLS | frozenset({
    "get_access_mode", "get_activities", "get_aum_evolution", "get_balance", "get_ddjj",
    "get_order_status", "get_portfolio", "get_return_evolution", "get_stop_loss_and_take_profit",
    "show_aum_evolution", "show_portfolio_treemap", "show_return_evolution",
})
IOL_MCP_ISSUER = "https://mcp.invertironline.com"
MCP_PROTOCOL_VERSION = "2025-06-18"
MAX_TOOL_PAGES = 8
DEFAULT_STORE = Path("/root/.config/porota/iol_mcp_oauth_bootstrap.json")
IOL_CLIENT_USER_AGENT = "Porota-Trading-RC6/1.0 (IOL MCP read-only)"
DEFAULT_REFRESH_SKEW_SECONDS = max(60, int(os.environ.get("POROTA_IOL_OAUTH_REFRESH_SKEW_SECONDS", "60")))


class IOLMCPError(RuntimeError):
    def __init__(
        self, message: str, *, status_code: int | None = None,
        retry_after: float | None = None, response_headers: dict[str, str] | None = None,
        failure_class: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.response_headers = response_headers or {}
        self.failure_class = failure_class


def _retry_after(headers: dict[str, str]) -> float | None:
    try:
        value = headers.get("Retry-After") or headers.get("retry-after")
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def _tool_error_class(result: dict[str, Any]) -> str | None:
    """Expose only an exact machine code, never provider text or arguments."""
    payload = result.get("structuredContent")
    items = result.get("content")
    if payload is None and isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict):
        try:
            payload = json.loads(items[0].get("text"))
        except (TypeError, ValueError):
            return None
    if isinstance(payload, dict) and payload.get("error_code") == "INVALID_ARGUMENT":
        return "INVALID_ARGUMENT"
    return None


def _json_from_mcp_body(body: str) -> dict[str, Any]:
    # Streamable HTTP MCP may return a JSON object or an SSE data frame.
    candidates = [body.strip()]
    candidates.extend(line[5:].strip() for line in body.splitlines() if line.startswith("data:"))
    for candidate in reversed(candidates):
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            if isinstance(value.get("error"), dict):
                raise IOLMCPError("IOL_MCP_RPC_ERROR:" + str(value["error"].get("code", "unknown")))
            result = value.get("result", value)
            if isinstance(result, dict):
                # MCP servers may expose typed tool output through
                # `structuredContent` instead of duplicating JSON in a text block.
                # Returning the outer tool-result envelope made perfectly valid
                # read-only calls (notably FCI and cauciones) look empty to the
                # family collector. Prefer the typed payload when present.
                if result.get("isError") is True:
                    raise IOLMCPError("IOL_MCP_TOOL_ERROR", failure_class=_tool_error_class(result))
                structured = result.get("structuredContent")
                if isinstance(structured, dict):
                    return structured
                for item in result.get("content") or []:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        try:
                            decoded = json.loads(item["text"])
                        except json.JSONDecodeError:
                            continue
                        if isinstance(decoded, dict):
                            return decoded
                        if isinstance(decoded, list):
                            return {"result": decoded}
                return result
            if isinstance(result, list):
                return {"result": result}
            return {"content": result}
    raise IOLMCPError("IOL_MCP_INVALID_RESPONSE")


def _https_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    parsed = urllib.parse.urlparse(value)
    return value if parsed.scheme == "https" and parsed.netloc else None


def _resource_metadata_url(headers: dict[str, str]) -> str | None:
    challenge = headers.get("WWW-Authenticate") or headers.get("www-authenticate") or ""
    marker = 'resource_metadata="'
    start = challenge.find(marker)
    if start < 0:
        return None
    value = challenge[start + len(marker):].split('"', 1)[0]
    return _https_url(value)


def _mcp_headers(issuer: str, token: str) -> dict[str, str]:
    return {
        "Authorization": "Bearer " + token, "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream", "User-Agent": IOL_CLIENT_USER_AGENT,
        "_issuer": issuer,
    }


class OAuthStoreReadOnlyMCP:
    """Read-only session client with proactive refresh and one 401 retry."""

    def __init__(self, store: Path | str = DEFAULT_STORE, *, timeout_seconds: int = 20) -> None:
        self.store, self.timeout_seconds = Path(store), timeout_seconds
        self._request_id = 0
        self._headers: dict[str, str] | None = None
        self._initialized = False

    def _load_store(self) -> dict[str, Any]:
        try:
            value = json.loads(self.store.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise IOLMCPError("IOL_MCP_OAUTH_STORE_UNAVAILABLE") from exc
        if not isinstance(value, dict):
            raise IOLMCPError("IOL_MCP_OAUTH_NOT_READY")
        return value

    def _load_headers(self) -> dict[str, str]:
        data = self._load_store()
        token = (data.get("tokens") or {}).get("access_token")
        issuer = data.get("issuer")
        if not isinstance(token, str) or not token or not isinstance(issuer, str) or not _https_url(issuer):
            raise IOLMCPError("IOL_MCP_OAUTH_NOT_READY")
        return _mcp_headers(issuer, token)

    def _read_json(self, url: str) -> dict[str, Any]:
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": IOL_CLIENT_USER_AGENT}),
                timeout=self.timeout_seconds,
            ) as response:
                value = json.loads(response.read().decode(errors="replace"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise IOLMCPError("IOL_MCP_OAUTH_DISCOVERY_FAILED") from exc
        if not isinstance(value, dict):
            raise IOLMCPError("IOL_MCP_OAUTH_DISCOVERY_FAILED")
        return value

    def _token_endpoint(self, headers: dict[str, str]) -> str:
        resource_url = _resource_metadata_url(headers)
        if not resource_url:
            raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_UNAVAILABLE")
        resource = self._read_json(resource_url)
        direct = _https_url(resource.get("token_endpoint"))
        if direct:
            return direct
        servers = resource.get("authorization_servers")
        if not isinstance(servers, list):
            raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_UNAVAILABLE")
        for server in servers:
            authority = _https_url(server)
            if not authority:
                continue
            metadata = self._read_json(authority.rstrip("/") + "/.well-known/oauth-authorization-server")
            endpoint = _https_url(metadata.get("token_endpoint"))
            if endpoint:
                return endpoint
        raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_UNAVAILABLE")

    def _write_store(self, data: dict[str, Any]) -> None:
        try:
            mode = self.store.stat().st_mode & 0o777
            fd, temporary = tempfile.mkstemp(prefix=self.store.name + ".", dir=str(self.store.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, mode)
            os.replace(temporary, self.store)
        except OSError as exc:
            raise IOLMCPError("IOL_MCP_OAUTH_STORE_WRITE_FAILED") from exc

    def _token_expiry_epoch(self, data: dict[str, Any]) -> float | None:
        tokens = data.get("tokens")
        if not isinstance(tokens, dict):
            return None
        try:
            expires_in = float(tokens.get("expires_in"))
        except (TypeError, ValueError):
            return None
        if expires_in <= 0:
            return None
        try:
            obtained = float(data.get("token_obtained_at_epoch"))
        except (TypeError, ValueError):
            try:
                obtained = float(self.store.stat().st_mtime)
            except OSError:
                return None
        return obtained + expires_in

    def _refresh_due(self, data: dict[str, Any]) -> bool:
        expiry = self._token_expiry_epoch(data)
        return expiry is not None and time.time() >= expiry - DEFAULT_REFRESH_SKEW_SECONDS

    def _stored_token_endpoint(self, data: dict[str, Any]) -> str | None:
        return _https_url(data.get("token_endpoint"))

    def _refresh_if_due(self) -> None:
        data = self._load_store()
        if not self._refresh_due(data):
            return
        tokens = data.get("tokens")
        expected = (tokens or {}).get("access_token") if isinstance(tokens, dict) else None
        lock_path = self.store.with_suffix(self.store.suffix + ".refresh.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            current_data = self._load_store()
            current_tokens = current_data.get("tokens")
            current = (current_tokens or {}).get("access_token") if isinstance(current_tokens, dict) else None
            if expected and current and current != expected:
                self._headers = None
                return
            if self._refresh_due(current_data):
                self._refresh_locked({}, current_data)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def _refresh_after_401(self, headers: dict[str, str]) -> None:
        lock_path = self.store.with_suffix(self.store.suffix + ".refresh.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            data = self._load_store()
            current = (data.get("tokens") or {}).get("access_token")
            used = str((self._headers or {}).get("Authorization") or "").removeprefix("Bearer ")
            # Another collector process already rotated the refresh token and
            # stored a new access token. Reuse it instead of replaying the old
            # one (which produces OAuth invalid_grant).
            if isinstance(current, str) and current and used and current != used:
                self._headers = None
                return
            self._refresh_locked(headers, data)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def _refresh_locked(self, headers: dict[str, str], data: dict[str, Any]) -> None:
        tokens = data.get("tokens")
        registration = data.get("client_registration")
        if not isinstance(tokens, dict) or not isinstance(registration, dict):
            raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_UNAVAILABLE")
        refresh_token, client_id = tokens.get("refresh_token"), registration.get("client_id")
        if not isinstance(refresh_token, str) or not refresh_token or not isinstance(client_id, str) or not client_id:
            raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_UNAVAILABLE")
        fields: dict[str, str] = {
            "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id,
        }
        secret = registration.get("client_secret")
        auth_method = registration.get("token_endpoint_auth_method")
        request_headers = {
            "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
            "User-Agent": IOL_CLIENT_USER_AGENT,
        }
        if isinstance(secret, str) and secret:
            if auth_method == "client_secret_basic":
                encoded = base64.b64encode((client_id + ":" + secret).encode()).decode()
                request_headers["Authorization"] = "Basic " + encoded
                fields.pop("client_id")
            else:
                fields["client_secret"] = secret
        endpoint = self._stored_token_endpoint(data)
        if not endpoint:
            try:
                endpoint = self._token_endpoint(headers)
            except IOLMCPError:
                issuer = _https_url(data.get("issuer"))
                if not issuer:
                    raise
                # The verified IOL authorization-code flow exchanges at
                # <issuer>/token. This fallback is needed for proactive refresh,
                # which runs before there is a 401 challenge to inspect.
                endpoint = issuer.rstrip("/") + "/token"
        request = urllib.request.Request(
            endpoint, data=urllib.parse.urlencode(fields).encode(),
            headers=request_headers, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                refreshed = json.loads(response.read().decode(errors="replace"))
        except urllib.error.HTTPError as exc:
            exc.close()  # Never propagate or log the provider response body.
            raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_FAILED", status_code=exc.code,
                              retry_after=_retry_after(dict(exc.headers or {})),
                              failure_class="HTTP") from None
        except (urllib.error.URLError, TimeoutError):
            raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_FAILED",
                              failure_class="TRANSPORT") from None
        except json.JSONDecodeError:
            raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_FAILED",
                              failure_class="INVALID_JSON") from None
        access_token = refreshed.get("access_token") if isinstance(refreshed, dict) else None
        if not isinstance(access_token, str) or not access_token:
            raise IOLMCPError("IOL_MCP_OAUTH_REFRESH_FAILED")
        updated_tokens = dict(tokens)
        for key in ("access_token", "refresh_token", "expires_in", "scope", "token_type"):
            if key in refreshed and refreshed[key] is not None:
                updated_tokens[key] = refreshed[key]
        now = time.time()
        data["tokens"] = updated_tokens
        data["token_endpoint"] = endpoint
        data["token_obtained_at_epoch"] = now
        try:
            expires_in = float(updated_tokens.get("expires_in"))
        except (TypeError, ValueError):
            expires_in = None
        if expires_in is not None and expires_in > 0:
            data["token_expires_at_epoch"] = now + expires_in
        self._write_store(data)
        self._headers = None

    def _rpc(self, method: str, params: dict[str, Any], *, notification: bool = False
             ) -> tuple[dict[str, Any], dict[str, str]]:
        headers = self._headers or self._load_headers()
        self._headers = headers
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            self._request_id += 1
            message["id"] = self._request_id
        outgoing = {key: value for key, value in headers.items() if key != "_issuer"}
        request = urllib.request.Request(
            headers["_issuer"],
            data=json.dumps(message).encode(),
            headers=outgoing, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                body = response.read().decode(errors="replace")
                result = {} if notification and not body.strip() else _json_from_mcp_body(body)
                return result, dict(response.headers)
        except urllib.error.HTTPError as exc:
            exc.read()  # Consume the response without ever propagating its body.
            response_headers = dict(exc.headers)
            raise IOLMCPError(
                "IOL_MCP_HTTP_" + str(exc.code), status_code=exc.code,
                retry_after=_retry_after(response_headers), response_headers=response_headers,
            ) from None
        except (urllib.error.URLError, TimeoutError) as exc:
            raise IOLMCPError("IOL_MCP_TRANSPORT_UNAVAILABLE") from exc

    def _initialize(self) -> None:
        self._initialized = False
        if self._headers is not None:
            self._headers.pop("Mcp-Session-Id", None)
            self._headers.pop("MCP-Protocol-Version", None)
        result, headers = self._rpc("initialize", {
            "protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "porota-rc6-iol-observation", "version": "1.0"},
        })
        version = result.get("protocolVersion")
        if not isinstance(version, str) or version not in {"2025-03-26", MCP_PROTOCOL_VERSION, "2025-11-25"}:
            raise IOLMCPError("IOL_MCP_PROTOCOL_VERSION_UNVERIFIED")
        assert self._headers is not None
        self._headers["MCP-Protocol-Version"] = version
        session_id = next((value for name, value in headers.items() if name.lower() == "mcp-session-id"), None)
        if session_id:
            self._headers["Mcp-Session-Id"] = session_id
        self._rpc("notifications/initialized", {}, notification=True)
        self._initialized = True

    def _list_tool_pages(self) -> dict[str, Any]:
        tools = []
        names: set[str] = set()
        cursors: set[str] = set()
        params = {}
        for _ in range(MAX_TOOL_PAGES):
            page, _ = self._rpc("tools/list", params)
            entries = page.get("tools")
            if not isinstance(entries, list):
                raise IOLMCPError("IOL_MCP_TOOL_INVENTORY_INVALID")
            for tool in entries:
                name = tool.get("name") if isinstance(tool, dict) else None
                if not isinstance(name, str) or not name or name in names:
                    raise IOLMCPError("IOL_MCP_TOOL_INVENTORY_INVALID")
                names.add(name)
            tools.extend(entries)
            cursor = page.get("nextCursor")
            if cursor is None:
                return {**page, "tools": tools}
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise IOLMCPError("IOL_MCP_TOOL_CURSOR_INVALID")
            cursors.add(cursor)
            params = {"cursor": cursor}
        raise IOLMCPError("IOL_MCP_TOOL_PAGE_LIMIT")

    def list_tools(self) -> dict[str, Any]:
        """Discover server capabilities without invoking any tool."""
        for attempt in range(2):
            try:
                self._refresh_if_due()
                if self._headers is None or not self._initialized:
                    self._initialize()
                return self._list_tool_pages()
            except IOLMCPError as exc:
                if attempt == 0 and exc.status_code == 401:
                    self._refresh_after_401(exc.response_headers)
                    continue
                raise
        raise AssertionError("unreachable")

    def call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool_name not in ALLOWED_TOOLS:
            raise PermissionError("IOL_OBSERVATION_TOOL_DENIED:" + tool_name)
        for attempt in range(2):
            try:
                self._refresh_if_due()
                if self._headers is None or not self._initialized:
                    self._initialize()
                result, _ = self._rpc("tools/call", {"name": tool_name, "arguments": dict(arguments)})
                return result
            except IOLMCPError as exc:
                if attempt == 0 and exc.status_code == 401:
                    self._refresh_after_401(exc.response_headers)
                    continue
                raise
        raise AssertionError("unreachable")


def verify_read_only_token(access_token: str, *, timeout_seconds: int = 6) -> dict[str, Any]:
    """Prove the proposed IOL token's mode and inventory before storing it."""
    if not isinstance(access_token, str) or not access_token or access_token != access_token.strip():
        raise IOLMCPError("IOL_MCP_OAUTH_NOT_READY")
    client = OAuthStoreReadOnlyMCP(timeout_seconds=timeout_seconds)
    client._headers = _mcp_headers(IOL_MCP_ISSUER, access_token)
    client._initialize()
    names = {tool["name"] for tool in client._list_tool_pages()["tools"]}
    if not names <= IOL_READ_ONLY_INVENTORY:
        raise IOLMCPError("IOL_MCP_NON_READ_TOOL_INVENTORY")
    if "get_access_mode" not in names:
        raise IOLMCPError("IOL_MCP_ACCESS_MODE_UNAVAILABLE")
    if not {"get_asset_quote", "get_price_history"} <= names:
        raise IOLMCPError("IOL_MCP_MARKET_TOOL_INVENTORY_INCOMPLETE")
    mode, _ = client._rpc("tools/call", {"name": "get_access_mode", "arguments": {}})
    if mode.get("mode") != "read_only" or mode.get("saved_mode", "read_only") != "read_only":
        raise IOLMCPError("IOL_MCP_ACCESS_MODE_UNVERIFIED")
    return {"mode": "read_only", "read_only_tool_count": len(names)}
