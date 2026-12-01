"""Authentication helpers for Aqara FP2 People Counter config flow."""

from __future__ import annotations

from enum import StrEnum
import os

from .aqara_cloud import (
    CODE_ACCOUNT_UNKNOWN,
    CODE_INVALID_SIGN,
    AqaraAuthError,
    AqaraCloud,
    AqaraError,
    AqaraRefused,
    SessionStore,
)
from .const import SESSION_NAME
from .regions import AREA_HOSTS, region_for


class SignInError(StrEnum):
    """Config flow error keys for Aqara sign-in failures."""

    CANNOT_CONNECT = "cannot_connect"
    INVALID_AUTH = "invalid_auth"
    INVALID_IDENTITY = "invalid_identity_region"
    REFUSED = "refused"


class SignInFailed(Exception):
    """Raised when signing in to Aqara fails."""

    def __init__(
        self, reason: SignInError, code: int | None = None, message: str = ""
    ) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.code = code
        self.message = message


def sign_in(
    state_dir: str,
    account: str,
    password: str,
    country: str,
    identities: list[list[str]],
) -> None:
    """Sign in to Aqara Cloud and persist the session (blocking; run in executor)."""
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    store = SessionStore(os.path.join(state_dir, SESSION_NAME))
    pairs = [(p[0], p[1]) for p in identities if len(p) == 2]
    cloud = AqaraCloud(store, identities=pairs)
    try:
        cloud.login(account, password=password, country=country)
    except (AqaraRefused, AqaraAuthError) as exc:
        raise SignInFailed(SignInError.INVALID_AUTH) from exc
    except AqaraError as exc:
        if exc.code is None:
            raise SignInFailed(SignInError.CANNOT_CONNECT) from exc
        if exc.code == CODE_INVALID_SIGN:
            raise SignInFailed(SignInError.INVALID_IDENTITY) from exc
        if exc.code == CODE_ACCOUNT_UNKNOWN:
            raise SignInFailed(SignInError.INVALID_AUTH) from exc
        raise SignInFailed(SignInError.REFUSED, exc.code, exc.message) from exc


def has_session(state_dir: str) -> bool:
    """Return True if a stored Aqara session with token and user_id exists."""
    try:
        session = SessionStore(os.path.join(state_dir, SESSION_NAME)).load() or {}
    except (OSError, ValueError):
        return False
    return bool(session.get("token") and session.get("user_id"))


def session_on_old_server(state_dir: str) -> bool:
    """Return True if the session host no longer matches its country's Aqara region."""
    try:
        session = SessionStore(os.path.join(state_dir, SESSION_NAME)).load() or {}
    except (OSError, ValueError):
        return False
    host = str(session.get("host") or "").rstrip("/")
    if host not in AREA_HOSTS.values():
        return False
    try:
        _code, _area, expected = region_for(session.get("country"))
    except ValueError:
        return False
    return host != expected


def sign_out(state_dir: str) -> None:
    """Clear the stored Aqara token while retaining the stable PhoneId."""
    path = os.path.join(state_dir, SESSION_NAME)
    if os.path.isfile(path):
        AqaraCloud(SessionStore(path)).logout()


def parse_identities(values: list[str]) -> list[list[str]]:
    """Parse `app_id:app_key` strings into `[app_id, app_key]` pairs."""
    pairs: list[list[str]] = []
    for value in values:
        app_id, sep, app_key = str(value).strip().partition(":")
        if sep and app_id.strip() and app_key.strip():
            pairs.append([app_id.strip(), app_key.strip()])
    return pairs
