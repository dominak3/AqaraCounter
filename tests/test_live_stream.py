"""Tests for the asyncio LiveStreamManager WebSocket client."""

from __future__ import annotations

import asyncio
import enum
import json
import sys
import types
import unittest
from unittest.mock import patch

import _bootstrap  # noqa: F401
from custom_components.aqara_fp2_counter import live_stream
from custom_components.aqara_fp2_counter.aqara_cloud import (
    AqaraAuthError,
    AqaraError,
)
from custom_components.aqara_fp2_counter.live_stream import (
    STREAM_LIVE,
    STREAM_NO_SESSION,
    STREAM_REFUSED,
    STREAM_RETRYING,
    STREAM_STOPPED,
    STREAM_WATCHING,
    LiveStreamManager,
    make_aiohttp_connector,
)

DID_A = "lumi1.54ef44a1b2c3"
DID_B = "lumi1.54ef44d4e5f6"
HELLO = json.dumps({"success": True, "uniqueKey": "sock-42"})


def _push(did: str, people: int = 1, stamp: int = 1793382792080) -> str:
    slots = [
        {"id": i, "x": 40, "y": 518, "rangeId": 2, "targetType": 0, "state": "1"}
        for i in range(people)
    ]
    return json.dumps(
        [
            {
                "result": {
                    "attr": "4.22.700",
                    "subjectId": did,
                    "timeStamp": stamp,
                    "value": json.dumps(slots),
                }
            }
        ]
    )


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class FakeSocket:
    def __init__(self, script: list, clock: FakeClock, on_end=None) -> None:
        self.script = list(script)
        self.clock = clock
        self.on_end = on_end
        self.closed = False

    async def __aenter__(self) -> FakeSocket:
        return self

    async def __aexit__(self, *exc) -> None:
        self.closed = True

    async def receive_text(self, timeout: float) -> str | None:
        await asyncio.sleep(0)
        if not self.script:
            if self.on_end is not None:
                self.on_end()
            return None
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, (int, float)):
            self.clock.now += step
            return None
        return step


class TestLiveStreamManager(unittest.TestCase):
    def _build_manager(self, scripts, *, refuse=None, socket_error=None):
        clock = FakeClock()
        calls: list[tuple] = []
        events: list[tuple[str, dict]] = []
        auth_errors: list[bool] = []
        refuse = refuse or {}
        opened: list[FakeSocket] = []

        async def get_push_socket():
            calls.append(("push_socket",))
            if socket_error is not None:
                raise socket_error
            return "wss://example.com/push", {"Token": "t"}

        async def view_subscribe(did, client_id):
            calls.append(("subscribe", did, client_id))
            if did in refuse:
                raise refuse[did]

        async def view_unsubscribe(did, client_id):
            calls.append(("unsubscribe", did, client_id))

        async def view_heartbeat(did):
            calls.append(("heartbeat", did))

        mgr_ref: list[LiveStreamManager] = []

        def connect(url, headers):
            script = scripts.pop(0)
            sock = FakeSocket(
                script,
                clock,
                on_end=lambda: (
                    mgr_ref[0]._wanted.clear() if not scripts else None
                ),
            )
            opened.append(sock)
            return sock

        mgr = LiveStreamManager(
            get_push_socket=get_push_socket,
            view_subscribe=view_subscribe,
            view_unsubscribe=view_unsubscribe,
            view_heartbeat=view_heartbeat,
            on_event=lambda did, ev: events.append((did, ev)),
            on_auth_error=lambda: auth_errors.append(True),
            connect=connect,
            clock=clock,
        )
        mgr_ref.append(mgr)
        return mgr, calls, events, auth_errors, opened, clock

    def test_subscribe_heartbeat_push_and_unsubscribe(self) -> None:
        mgr, calls, events, _, opened, _ = self._build_manager(
            [[HELLO, _push(DID_A, people=2), _push(DID_B, people=1)]]
        )
        mgr._wanted.add(DID_A)
        asyncio.run(mgr.run())

        self.assertEqual(
            calls,
            [
                ("push_socket",),
                ("subscribe", DID_A, "sock-42"),
                ("heartbeat", DID_A),
                ("unsubscribe", DID_A, "sock-42"),
            ],
        )
        # DID_B push is ignored because only DID_A is subscribed.
        live_events = [ev for d, ev in events if d == DID_A and ev["state"] == STREAM_LIVE]
        self.assertEqual(len(live_events), 1)
        self.assertEqual(len(live_events[0]["targets"]), 2)
        self.assertEqual(events[0], (DID_A, {"state": STREAM_WATCHING}))
        self.assertEqual(events[-1], (DID_A, {"state": STREAM_STOPPED}))
        self.assertTrue(opened[0].closed)

    def test_heartbeat_every_60s_and_resubscribe_every_300s(self) -> None:
        mgr, calls, events, _, _, _ = self._build_manager(
            [[HELLO, None, 61, None, 240, None]]
        )
        mgr._wanted.add(DID_A)
        asyncio.run(mgr.run())

        beats = [c for c in calls if c[0] == "heartbeat"]
        subs = [c for c in calls if c[0] == "subscribe"]
        self.assertGreaterEqual(len(beats), 2)
        self.assertEqual(len(subs), 2)
        # STREAM_WATCHING must only fire once (not reset room state on renewal).
        watching = [ev for _, ev in events if ev["state"] == STREAM_WATCHING]
        self.assertEqual(len(watching), 1)

    def test_refused_device_isolated_from_other_devices(self) -> None:
        refuse = {DID_B: AqaraError("app/view/subscribe", 755, "no permission")}
        mgr, _, events, _, _, _ = self._build_manager(
            [[HELLO, _push(DID_A, people=1), _push(DID_B, people=1)]],
            refuse=refuse,
        )
        mgr._wanted.update({DID_A, DID_B})
        asyncio.run(mgr.run())

        self.assertIn((DID_B, {"state": STREAM_REFUSED, "code": 755}), events)
        self.assertTrue(
            any(d == DID_A and ev["state"] == STREAM_LIVE for d, ev in events)
        )

    def test_auth_error_triggers_callback_and_stops_all(self) -> None:
        mgr, _, events, auth_errors, _, _ = self._build_manager(
            [], socket_error=AqaraAuthError("session", 108, "expired")
        )
        mgr._wanted.add(DID_A)
        asyncio.run(mgr.run())

        self.assertEqual(events, [(DID_A, {"state": STREAM_NO_SESSION})])
        self.assertEqual(auth_errors, [True])
        self.assertEqual(mgr.wanted, frozenset())

    def test_reconnects_after_socket_drop(self) -> None:
        mgr, calls, events, _, opened, _ = self._build_manager(
            [
                [HELLO, ConnectionError("closed")],
                [HELLO, _push(DID_A, people=3)],
            ]
        )
        mgr._wanted.add(DID_A)
        with (
            patch.object(live_stream, "RETRY_MIN_SECONDS", 0.0),
            patch.object(live_stream, "TICK_SECONDS", 0.0),
        ):
            asyncio.run(mgr.run())

        self.assertEqual(len(opened), 2)
        states = [ev["state"] for _, ev in events]
        self.assertIn(STREAM_RETRYING, states)
        self.assertIn(STREAM_LIVE, states)
        self.assertLess(states.index(STREAM_RETRYING), states.index(STREAM_LIVE))

    def test_aiohttp_connector_reads_text_and_closes(self) -> None:
        class FakeWSMsgType(enum.Enum):
            TEXT = 1
            BINARY = 2
            CLOSE = 8
            CLOSING = 256
            CLOSED = 257
            ERROR = 258

        class FakeWs:
            def __init__(self, msgs):
                self.msgs = list(msgs)
                self.closed = False

            async def receive(self, timeout):
                item = self.msgs.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item

            async def close(self):
                self.closed = True

        class FakeSession:
            def __init__(self, msgs):
                self.msgs = msgs
                self.ws = None
                self.closed = False

            async def ws_connect(self, url, **kwargs):
                self.connected = (url, kwargs)
                self.ws = FakeWs(self.msgs)
                return self.ws

            async def close(self):
                self.closed = True

        fake_aiohttp = types.SimpleNamespace(WSMsgType=FakeWSMsgType)
        session = FakeSession(
            [
                types.SimpleNamespace(type=FakeWSMsgType.TEXT, data=HELLO),
                TimeoutError(),
                types.SimpleNamespace(type=FakeWSMsgType.CLOSED, data=None),
            ]
        )

        async def scenario():
            connector = make_aiohttp_connector(session=session)
            async with connector("wss://example/ws", {"Token": "t"}) as ws:
                first = await ws.receive_text(1.0)
                second = await ws.receive_text(1.0)
                with self.assertRaises(ConnectionError):
                    await ws.receive_text(1.0)
                return first, second

        with patch.dict(sys.modules, {"aiohttp": fake_aiohttp}):
            first, second = asyncio.run(scenario())

        self.assertEqual(first, HELLO)
        self.assertIsNone(second)
        self.assertTrue(session.ws.closed)
        # External HA session must NOT be closed by the connector.
        self.assertFalse(session.closed)


if __name__ == "__main__":
    unittest.main()
