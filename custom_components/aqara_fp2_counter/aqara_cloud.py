"""Pure Aqara Cloud API client for FP2 live target tracking and zone reading.

Free of Home Assistant imports so it can be unit-tested cleanly without HA or
network access. Never logs tokens, passwords, user IDs, or app keys.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid

from .regions import identity_for, region_for

BASE_URL = "https://rpc-ger.aqara.com/app/v1.0/lumi/"
DEFAULT_TIMEOUT = 20

CODE_OK = 0
CODE_INVALID_SIGN = 106
CODE_TOKEN_EXPIRED = 108
CODE_ACCOUNT_UNKNOWN = 810
CODES_NOT_ON_ACCOUNT = (706, 755)

# Refresh token when fewer than 3 days remain (tokens live ~30 days).
REFRESH_MARGIN_SECONDS = 3 * 86400

# Resource IDs used by Aqara FP2 (lumi.motion.agl001).
RID_POSITIONS = "4.22.700"
RID_VIEW_HEARTBEAT = "4.22.85"
RID_MOUNTING_POSITION = "14.57.85"
RID_REVERSE_COORDINATES = "14.51.85"

PUSH_SOCKET_PATH = "push/ws/aqarahome"
VIEW_HEARTBEAT_SECONDS = 60
VIEW_ID = "control"
VIEW_VERSION = "1.8"

STATIC_HEADERS: dict[str, str] = {
    "User-Agent": "okhttp/4.12.0",
    "Lang": "en",
    "App-Version": "6.4.3",
    "Phone-Model": "Pixel 8##Mobile",
    "Sys-Type": "1",
    "Sys-Version": "15",
    "ClientId": "",
}

LOGIN_PUBKEY_PEM = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCG46slB57013JJs4Vvj5cVyMpR\n"
    "9b+B2F+YJU6qhBEYbiEmIdWpFPpOuBikDs2FcPS19MiWq1IrmxJtkICGurqImRUt\n"
    "4lP688IWlEmqHfSxSRf2+aH0cH8VWZ2OaZn5DWSIHIPBF2kxM71q8stmoYiV0oZs\n"
    "rZzBHsMuBwA4LQdxBwIDAQAB\n"
    "-----END PUBLIC KEY-----\n"
)

Transport = Callable[
    [str, str, dict[str, str], bytes | None, float], tuple[int, bytes]
]


class AqaraError(Exception):
    """Cloud request failed or returned a non-zero Aqara error code."""

    def __init__(self, endpoint: str, code: int | None, message: str) -> None:
        super().__init__(f"{endpoint}: code={code} {message}")
        self.endpoint = endpoint
        self.code = code
        self.message = message


class AqaraAuthError(AqaraError):
    """Session is missing, expired, or revoked and requires re-login."""


class AqaraRefused(ValueError):
    """Client refused an invalid local request before touching the network."""


def did_from_serial(serial: str | None) -> str:
    """Convert an FP2 HomeKit serial (`54EF44A1B2C3`) to `lumi1.54ef44a1b2c3`."""
    text = str(serial or "").strip().lower()
    if len(text) != 12 or any(c not in "0123456789abcdef" for c in text):
        raise ValueError(f"not an FP2 serial: {serial!r}")
    return f"lumi1.{text}"


def sign(
    appid: str,
    appkey: str,
    nonce: str,
    time_ms: str,
    token: str | None,
    payload: str,
) -> str:
    """Compute Aqara API MD5 signature."""
    parts = [f"Appid={appid}", f"Nonce={nonce}", f"Time={time_ms}"]
    if token is not None:
        parts.append(f"Token={token}")
    parts += [payload, appkey]
    return hashlib.md5("&".join(parts).encode()).hexdigest()


def jwt_exp(token: str | None) -> float | None:
    """Extract JWT expiry timestamp in epoch seconds, or None."""
    try:
        if not isinstance(token, str):
            return None
        claims = token.split(".")[1]
        claims += "=" * (-len(claims) % 4)
        exp = json.loads(base64.urlsafe_b64decode(claims)).get("exp")
    except (AttributeError, IndexError, ValueError):
        return None
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return None
    return exp / 1000 if exp > 1e12 else float(exp)


def encrypt_password(password: str) -> str:
    """Encrypt MD5 hex of password using Aqara's 1024-bit RSA public key."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    key = serialization.load_pem_public_key(LOGIN_PUBKEY_PEM.encode())
    digest = hashlib.md5(password.encode()).hexdigest()
    return base64.b64encode(
        key.encrypt(digest.encode(), padding.PKCS1v15())
    ).decode()


class SessionStore:
    """Atomic, 0600-permission JSON session storage."""

    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> dict[str, Any] | None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else None
        except FileNotFoundError:
            return None

    def save(self, session: dict[str, Any]) -> None:
        folder = os.path.dirname(self.path) or "."
        os.makedirs(folder, mode=0o700, exist_ok=True)
        try:
            os.chmod(folder, 0o700)
        except OSError:
            pass
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".session-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(session, fh, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise


class _NoRedirect(HTTPRedirectHandler):
    """Prevent forwarding signed headers/tokens across unexpected redirects."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _urllib_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, bytes]:
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as resp:
            return resp.status, resp.read(4 * 1024 * 1024)
    except HTTPError as exc:
        return exc.code, exc.read(64 * 1024)


class AqaraCloud:
    """Aqara Cloud client bound to one session store (serves any FP2 did)."""

    def __init__(
        self,
        store: SessionStore,
        identities: list[tuple[str, str]] | None = None,
        base_url: str = BASE_URL,
        transport: Transport | None = None,
        clock: Callable[[], float] = time.time,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.store = store
        self.identities = list(
            dict.fromkeys(p for p in (identities or []) if len(p) == 2 and all(p))
        )
        self.base_url = base_url
        self.timeout = timeout
        self._transport = transport or _urllib_transport
        self._clock = clock

    # -------------------------------------------------------------- session
    def _session(self) -> dict[str, Any]:
        session = self.store.load()
        if not session or not session.get("token") or not session.get("user_id"):
            raise AqaraAuthError("session", None, "no active Aqara session")
        return session

    def token_expires_at(self) -> float | None:
        session = self.store.load()
        return jwt_exp(session.get("token")) if session else None

    def needs_refresh(self, margin: float = REFRESH_MARGIN_SECONDS) -> bool:
        exp = self.token_expires_at()
        return exp is None or (exp - self._clock()) < margin

    def ensure_fresh(self, margin: float = REFRESH_MARGIN_SECONDS) -> bool:
        """Refresh token if within `margin` seconds of expiry. Returns True if refreshed."""
        if not self.needs_refresh(margin):
            return False
        self.refresh_token()
        return True

    def refresh_token(self) -> float | None:
        """Refresh the session token and persist it BEFORE returning."""
        session = self._session()
        try:
            result = self._send("POST", "user/refresh-token", "{}", session)
        except AqaraError as exc:
            if exc.code == CODE_TOKEN_EXPIRED:
                raise AqaraAuthError(exc.endpoint, exc.code, exc.message) from None
            raise
        token = result.get("token") if isinstance(result, dict) else None
        if not isinstance(token, str) or token.count(".") != 2:
            raise AqaraAuthError(
                "user/refresh-token", CODE_OK, "refresh answer carried no valid token"
            )
        session["token"] = token
        session["refreshed_at"] = self._clock()
        self.store.save(session)
        return jwt_exp(token)

    def login(
        self,
        account: str,
        password: str,
        country: str,
    ) -> dict[str, Any]:
        """Sign in and save the session, reusing any existing stable PhoneId."""
        if not isinstance(account, str) or not account.strip():
            raise AqaraRefused("no account")
        if not isinstance(password, str) or not password:
            raise AqaraRefused("no password")

        previous = self.store.load() or {}
        chosen = country or previous.get("country")
        if not chosen:
            raise AqaraRefused("choose the account's country")
        try:
            code, area, host = region_for(chosen)
        except ValueError as exc:
            raise AqaraRefused(str(exc)) from None

        phone_id = previous.get("phone_id") or str(uuid.uuid4()).upper()
        headers = dict(previous.get("headers") or STATIC_HEADERS)
        headers.update({"Cuty": code, "Area": area})
        body = json.dumps(
            {
                "account": account.strip(),
                "encryptType": 2,
                "password": encrypt_password(password),
            }
        )

        builtin = identity_for(area)
        candidates = list(
            dict.fromkeys(([builtin] if builtin else []) + self.identities)
        )
        result = None
        session: dict[str, Any] = {}
        for appid, appkey in candidates:
            session = {
                "phone_id": phone_id,
                "headers": headers,
                "country": code,
                "area": area,
                "host": host,
                "appid": appid,
                "appkey": appkey,
            }
            try:
                result = self._send("POST", "user/login", body, session, token=None)
                break
            except AqaraError as exc:
                if exc.code != CODE_INVALID_SIGN:
                    raise
        else:
            raise AqaraError(
                "user/login",
                CODE_INVALID_SIGN,
                f"no configured app identity is accepted in region {area}",
            )

        if (
            not isinstance(result, dict)
            or not result.get("token")
            or not result.get("userId")
        ):
            raise AqaraAuthError("user/login", CODE_OK, "login carried no session")

        now = self._clock()
        session.update(
            {
                "user_id": result["userId"],
                "token": result["token"],
                "account": account.strip(),
                "created_at": now,
                "refreshed_at": now,
            }
        )
        self.store.save(session)
        return {
            "phone_id_reused": bool(previous.get("phone_id")),
            "expires_at": jwt_exp(result["token"]),
        }

    def logout(self) -> None:
        """Clear token while preserving PhoneId for future re-sign-in."""
        previous = self.store.load() or {}
        kept = {
            k: previous[k]
            for k in (
                "phone_id",
                "headers",
                "account",
                "country",
                "area",
                "host",
                "appid",
                "appkey",
            )
            if k in previous
        }
        self.store.save(kept)

    # ---------------------------------------------------------------- calls
    def list_zones(self, did: str) -> list[dict[str, Any]]:
        """Read all radar zones for an FP2 device."""
        result = self._call(
            "GET", "devex/radar/range/list", urlencode({"deviceId": did})
        )
        if not isinstance(result, list):
            raise AqaraError(
                "devex/radar/range/list",
                CODE_OK,
                f"expected list, got {type(result).__name__}",
            )
        return result

    def query_rids(self, did: str, rids: list[str]) -> dict[str, Any]:
        """Read resource values for an FP2 device."""
        body = json.dumps({"data": [{"options": list(rids), "subjectId": did}]})
        result = self._call("POST", "res/query/by/resourceId", body)
        values: dict[str, Any] = {}
        for item in result or []:
            if isinstance(item, dict) and item.get("subjectId") == did:
                rid = item.get("resourceId")
                if isinstance(rid, str):
                    values[rid] = item.get("value")
        return values

    def push_socket(self) -> tuple[str, dict[str, str]]:
        """Return (wss_url, signed_headers) for the live push WebSocket."""
        session = self._session()
        headers = self._headers(session, session["token"], "")
        if session.get("area") == "CN":
            # CN refuses the signature with an empty payload segment (code 106)
            # and accepts it with that segment omitted.
            appid, appkey = self._pair(session)
            headers["Sign"] = hashlib.md5(
                f"Appid={appid}&Nonce={headers['Nonce']}&Time={headers['Time']}"
                f"&Token={session['token']}&{appkey}".encode()
            ).hexdigest()
        headers.pop("UserId", None)
        headers.pop("Content-Type", None)
        url = self._base(session).replace("https://", "wss://", 1)
        return url + PUSH_SOCKET_PATH, headers

    def view_subscribe(self, did: str, client_id: str) -> None:
        """Subscribe `client_id` push socket to `did`'s control view."""
        self._view("app/view/subscribe", did, client_id)

    def view_unsubscribe(self, did: str, client_id: str) -> None:
        """Unsubscribe `client_id` push socket from `did`'s control view."""
        self._view("app/view/unsubscribe", did, client_id)

    def view_heartbeat(self, did: str) -> None:
        """Send device page heartbeat (4.22.85 = 1 integer) so FP2 streams targets."""
        self._call(
            "POST",
            "res/write",
            json.dumps({"subjectId": did, "data": {RID_VIEW_HEARTBEAT: 1}}),
        )

    def _view(self, endpoint: str, did: str, client_id: str) -> None:
        if not client_id:
            raise AqaraRefused("no push socket client id")
        body = json.dumps(
            {"subjectId": did, "viewId": VIEW_ID, "version": VIEW_VERSION}
        )
        self._call("POST", endpoint, body, {"Clientid": str(client_id)})

    def _call(
        self,
        method: str,
        endpoint: str,
        payload: str,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        session = self._session()
        try:
            return self._send(
                method, endpoint, payload, session, extra_headers=extra_headers
            )
        except AqaraError as exc:
            if exc.code != CODE_TOKEN_EXPIRED:
                raise
        # One refresh and one retry on code 108, never a loop.
        self.refresh_token()
        try:
            return self._send(
                method,
                endpoint,
                payload,
                self._session(),
                extra_headers=extra_headers,
            )
        except AqaraError as exc:
            if exc.code == CODE_TOKEN_EXPIRED:
                raise AqaraAuthError(endpoint, exc.code, exc.message) from None
            raise

    def _base(self, session: dict[str, Any]) -> str:
        host = session.get("host")
        return f"{host}/app/v1.0/lumi/" if host else self.base_url

    def _pair(self, session: dict[str, Any]) -> tuple[str, str]:
        if session.get("appid") and session.get("appkey"):
            return session["appid"], session["appkey"]
        if self.identities:
            return self.identities[0]
        builtin = identity_for(session.get("area") or "EU")
        if builtin is None:
            raise AqaraRefused("no app identity for this region")
        return builtin

    def _headers(
        self, session: dict[str, Any], token: str | None, payload: str
    ) -> dict[str, str]:
        nonce = (
            uuid.uuid4().hex.upper() if token is None else secrets.token_hex(16)
        )
        now_ms = str(int(self._clock() * 1000))
        appid, appkey = self._pair(session)
        headers = dict(STATIC_HEADERS)
        headers.update(session.get("headers") or {})
        headers.update(
            {
                "PhoneId": session.get("phone_id", ""),
                "Appid": appid,
                "Nonce": nonce,
                "Time": now_ms,
                "Sign": sign(appid, appkey, nonce, now_ms, token, payload),
                "Content-Type": "application/json; charset=utf-8",
            }
        )
        if token is not None:
            headers["Token"] = token
            headers["UserId"] = session["user_id"]
        return headers

    def _send(
        self,
        method: str,
        endpoint: str,
        payload: str,
        session: dict[str, Any],
        token: Any = ...,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        if token is ...:
            token = session["token"]
        headers = self._headers(session, token, payload)
        if extra_headers:
            headers.update(extra_headers)
        url = self._base(session) + endpoint
        body: bytes | None = None
        if method == "GET":
            url = f"{url}?{payload}"
        else:
            body = payload.encode()

        try:
            status, raw = self._transport(method, url, headers, body, self.timeout)
        except OSError as exc:
            raise AqaraError(
                endpoint, None, f"transport: {type(exc).__name__}"
            ) from None

        try:
            answer = json.loads(raw)
        except (TypeError, ValueError):
            raise AqaraError(
                endpoint,
                None,
                f"http {status}, not JSON ({len(raw or b'')} bytes)",
            ) from None

        if not isinstance(answer, dict):
            raise AqaraError(endpoint, None, f"http {status}, unexpected body")
        code = answer.get("code")
        if code != CODE_OK:
            raise AqaraError(endpoint, code, str(answer.get("message") or ""))
        return answer.get("result")
