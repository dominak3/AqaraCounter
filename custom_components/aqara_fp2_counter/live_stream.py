"""Native asyncio WebSocket push client for Aqara FP2 live target streams.

Runs directly on Home Assistant's asyncio event loop (no extra thread or event
loop). Holds one shared WebSocket for all currently active FP2 devices, sends
the mandatory 60 s device-page heartbeat (`4.22.85 = 1`), renews subscriptions
every 300 s, and reconnects with exponential backoff on transient failures.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
import json
import logging
import time
from typing import Any, Protocol

from .aqara_cloud import (
    CODES_NOT_ON_ACCOUNT,
    VIEW_HEARTBEAT_SECONDS,
    AqaraAuthError,
    AqaraError,
)
from .counter import Target, positions_from_message

_LOGGER = logging.getLogger(__name__)

# Re-subscribe interval matching the official Aqara app.
RESUBSCRIBE_SECONDS = 300.0
CONNECT_TIMEOUT = 10.0
PING_SECONDS = 30.0
RETRY_MIN_SECONDS = 5.0
RETRY_MAX_SECONDS = 60.0
TICK_SECONDS = 1.0

# Stream state codes delivered to listeners.
STREAM_STARTING = "starting"
STREAM_WATCHING = "watching"
STREAM_LIVE = "live"
STREAM_STOPPED = "stopped"
STREAM_RETRYING = "retrying"
STREAM_NO_SESSION = "no_session"
STREAM_REFUSED = "refused"


class PushSocket(Protocol):
    """Minimal async text WebSocket interface (allows clean mocking in tests)."""

    async def receive_text(self, timeout: float) -> str | None: ...


SocketFactory = Callable[
    [str, dict[str, str]], AbstractAsyncContextManager[PushSocket]
]


class _AiohttpSocket:
    """Thin aiohttp WebSocket adapter implementing PushSocket."""

    def __init__(
        self,
        url: str,
        headers: dict[str, str],
        session: Any | None = None,
    ) -> None:
        self._url = url
        self._headers = headers
        self._external_session = session
        self._owned_session: Any | None = None
        self._ws: Any | None = None

    async def __aenter__(self) -> _AiohttpSocket:
        import aiohttp

        if self._external_session is not None:
            http = self._external_session
        else:
            self._owned_session = aiohttp.ClientSession()
            http = self._owned_session

        try:
            self._ws = await http.ws_connect(
                self._url,
                headers=self._headers,
                heartbeat=PING_SECONDS,
                timeout=CONNECT_TIMEOUT,
            )
        except BaseException:
            if self._owned_session is not None:
                await self._owned_session.close()
                self._owned_session = None
            raise
        return self

    async def __aexit__(self, *exc: Any) -> None:
        try:
            if self._ws is not None:
                await self._ws.close()
        finally:
            self._ws = None
            if self._owned_session is not None:
                await self._owned_session.close()
                self._owned_session = None

    async def receive_text(self, timeout: float) -> str | None:
        import aiohttp

        if self._ws is None:
            raise ConnectionError("push socket not open")
        try:
            msg = await self._ws.receive(timeout=timeout)
        except TimeoutError:
            return None
        if msg.type == aiohttp.WSMsgType.TEXT:
            return msg.data
        if msg.type in (
            aiohttp.WSMsgType.CLOSE,
            aiohttp.WSMsgType.CLOSED,
            aiohttp.WSMsgType.CLOSING,
            aiohttp.WSMsgType.ERROR,
        ):
            raise ConnectionError(f"push socket {msg.type.name.lower()}")
        return None


def make_aiohttp_connector(session: Any | None = None) -> SocketFactory:
    """Return a SocketFactory backed by aiohttp (reusing `session` if provided)."""

    def connect(url: str, headers: dict[str, str]) -> AbstractAsyncContextManager[PushSocket]:
        return _AiohttpSocket(url, headers, session=session)

    return connect


class LiveStreamManager:
    """Manage one shared Aqara push WebSocket for all active FP2 devices."""

    def __init__(
        self,
        *,
        get_push_socket: Callable[[], Awaitable[tuple[str, dict[str, str]]]],
        view_subscribe: Callable[[str, str], Awaitable[None]],
        view_unsubscribe: Callable[[str, str], Awaitable[None]],
        view_heartbeat: Callable[[str], Awaitable[None]],
        on_event: Callable[[str, dict[str, Any]], None],
        on_auth_error: Callable[[], None] | None = None,
        connect: SocketFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._get_push_socket = get_push_socket
        self._view_subscribe = view_subscribe
        self._view_unsubscribe = view_unsubscribe
        self._view_heartbeat = view_heartbeat
        self._on_event = on_event
        self._on_auth_error = on_auth_error
        self._connect = connect or make_aiohttp_connector()
        self._clock = clock

        self._wanted: set[str] = set()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def wanted(self) -> frozenset[str]:
        return frozenset(self._wanted)

    def set_wanted(self, did: str, want: bool) -> None:
        """Start or stop live tracking for `did`."""
        if self._stopping:
            return
        if want:
            if did not in self._wanted:
                self._wanted.add(did)
                self._emit(did, {"state": STREAM_STARTING})
                self._wake.set()
            self._ensure_running()
        else:
            if did in self._wanted:
                self._wanted.discard(did)
                self._wake.set()

    async def async_stop(self) -> None:
        """Stop all streams cleanly, unsubscribing active devices."""
        self._stopping = True
        self._wanted.clear()
        self._wake.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def _ensure_running(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self.run(), name="aqara_fp2_counter_live_stream"
            )

    def _emit(self, did: str, message: dict[str, Any]) -> None:
        try:
            self._on_event(did, message)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Error handling live stream event for %s", did)

    async def run(self) -> None:
        """Maintain the push socket while at least one device is wanted."""
        delay = RETRY_MIN_SECONDS
        while self._wanted and not self._stopping:
            try:
                await self._run_session()
                delay = RETRY_MIN_SECONDS
            except asyncio.CancelledError:
                raise
            except AqaraAuthError:
                _LOGGER.warning("Aqara live stream stopped: session invalid/expired")
                for did in list(self._wanted):
                    self._emit(did, {"state": STREAM_NO_SESSION})
                self._wanted.clear()
                if self._on_auth_error is not None:
                    self._on_auth_error()
                return
            except Exception as exc:  # noqa: BLE001
                reason = (
                    f"code {exc.code}"
                    if isinstance(exc, AqaraError) and exc.code is not None
                    else type(exc).__name__
                )
                _LOGGER.warning(
                    "Aqara live stream interrupted (%s); retrying in %.0f s",
                    reason,
                    delay,
                )
                for did in list(self._wanted):
                    self._emit(
                        did,
                        {
                            "state": STREAM_RETRYING,
                            "reason": reason,
                            "code": getattr(exc, "code", None),
                        },
                    )
                await self._sleep_interruptible(delay)
                delay = min(delay * 2, RETRY_MAX_SECONDS)

    async def _sleep_interruptible(self, seconds: float) -> None:
        """Sleep up to `seconds`, returning early if stopped or wanted becomes empty."""
        deadline = self._clock() + seconds
        while self._wanted and not self._stopping:
            remaining = deadline - self._clock()
            if remaining <= 0:
                return
            self._wake.clear()
            try:
                await asyncio.wait_for(
                    self._wake.wait(), timeout=min(remaining, TICK_SECONDS)
                )
            except TimeoutError:
                pass

    async def _run_session(self) -> None:
        """Run one WebSocket connection from open to clean close."""
        if not self._wanted:
            return

        url, headers = await self._get_push_socket()
        subscribed: dict[str, float] = {}  # did -> last subscribe monotonic time
        beats: dict[str, float] = {}       # did -> last heartbeat monotonic time
        client_id: str | None = None
        opened = self._clock()
        _LOGGER.info(
            "Connecting to Aqara push WebSocket %s (%d device(s))",
            url,
            len(self._wanted),
        )

        async with self._connect(url, headers) as ws:
            try:
                while not self._stopping:
                    self._wake.clear()
                    wanted = set(self._wanted)
                    if client_id is not None:
                        await self._sync(client_id, subscribed, beats, wanted)
                    elif self._clock() - opened > CONNECT_TIMEOUT:
                        raise ConnectionError("push socket sent no uniqueKey")

                    if not self._wanted:
                        _LOGGER.info(
                            "Closing Aqara push WebSocket (no active devices)"
                        )
                        return

                    text = await ws.receive_text(self._next_wait(subscribed, beats))
                    if text is None:
                        continue

                    try:
                        message = json.loads(text)
                    except ValueError:
                        _LOGGER.debug("Ignoring non-JSON WebSocket frame")
                        continue

                    if isinstance(message, dict) and "uniqueKey" in message:
                        client_id = str(message["uniqueKey"])
                        _LOGGER.info("Aqara push WebSocket handshake succeeded")
                        continue

                    matched = False
                    for did, stamp, targets in positions_from_message(message):
                        matched = True
                        if did and did in subscribed:
                            _LOGGER.debug(
                                "Push 4.22.700 for %s: %d active target(s)",
                                did,
                                len(targets),
                            )
                            self._handle_targets(did, stamp, targets)
                    if not matched:
                        _LOGGER.debug("Ignoring non-position WebSocket message")
            finally:
                if client_id is not None:
                    for did in list(subscribed):
                        try:
                            await asyncio.wait_for(
                                self._quietly(
                                    self._view_unsubscribe,
                                    did,
                                    client_id,
                                    suppress_auth=True,
                                ),
                                timeout=5.0,
                            )
                        except (TimeoutError, asyncio.CancelledError):
                            pass
                for did in list(subscribed):
                    if did not in self._wanted:
                        self._emit(did, {"state": STREAM_STOPPED})

    def _next_wait(
        self,
        subscribed: dict[str, float],
        beats: dict[str, float],
    ) -> float:
        """Bound receive timeout so heartbeats, resubscribes, and handshake timeout stay timely."""
        now = self._clock()
        wait = TICK_SECONDS
        if subscribed:
            deadlines = [
                ts + RESUBSCRIBE_SECONDS for ts in subscribed.values()
            ] + [
                beats.get(did, now) + VIEW_HEARTBEAT_SECONDS
                for did in subscribed
            ]
            wait = min(max(0.1, min(deadlines) - now), TICK_SECONDS)
        return wait

    def _handle_targets(self, did: str, stamp: Any, targets: list[Target]) -> None:
        self._emit(
            did,
            {
                "state": STREAM_LIVE,
                "ts": stamp,
                "targets": targets,
            },
        )

    async def _sync(
        self,
        client_id: str,
        subscribed: dict[str, float],
        beats: dict[str, float],
        wanted: set[str],
    ) -> None:
        """Subscribe new devices, unsubscribe dropped ones, renew every 300 s,
        and write the 4.22.85 heartbeat every 60 s."""
        now = self._clock()

        for did in [d for d in subscribed if d not in wanted]:
            del subscribed[did]
            beats.pop(did, None)
            _LOGGER.info("Unsubscribing from FP2 live view: %s", did)
            await self._quietly(self._view_unsubscribe, did, client_id)
            self._emit(did, {"state": STREAM_STOPPED})

        for did in sorted(wanted):
            since = subscribed.get(did)
            if since is not None and (now - since) < RESUBSCRIBE_SECONDS:
                continue
            if since is not None:
                _LOGGER.debug("Renewing FP2 live view subscription: %s", did)
                await self._quietly(self._view_unsubscribe, did, client_id)
            try:
                await self._view_subscribe(did, client_id)
            except AqaraAuthError:
                raise
            except AqaraError as exc:
                if exc.code in CODES_NOT_ON_ACCOUNT:
                    _LOGGER.warning(
                        "Aqara refused live subscribe for %s (code %s); stopping device",
                        did,
                        exc.code,
                    )
                    self._wanted.discard(did)
                    self._emit(did, {"state": STREAM_REFUSED, "code": exc.code})
                    continue
                raise
            if since is None:
                _LOGGER.info("Subscribed to FP2 live view: %s", did)
                self._emit(did, {"state": STREAM_WATCHING})
            subscribed[did] = now

        for did in list(subscribed):
            last_beat = beats.get(did)
            if last_beat is None or (now - last_beat) >= VIEW_HEARTBEAT_SECONDS:
                beats[did] = now
                _LOGGER.debug("Sending 4.22.85 view heartbeat for %s", did)
                await self._quietly(self._view_heartbeat, did)

    async def _quietly(
        self,
        func: Callable[..., Awaitable[Any]],
        *args: Any,
        suppress_auth: bool = False,
    ) -> None:
        try:
            await func(*args)
        except AqaraAuthError:
            if not suppress_auth:
                raise
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug(
                "Aqara live call %s failed: %s: %s",
                getattr(func, "__name__", repr(func)),
                type(exc).__name__,
                exc,
            )
