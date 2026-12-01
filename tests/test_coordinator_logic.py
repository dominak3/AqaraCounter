"""Tests for discovery helpers and coordinator hybrid/always-on/switch logic."""

from __future__ import annotations

import unittest

import _bootstrap  # noqa: F401
from custom_components.aqara_fp2_counter.const import MODE_ALWAYS_ON, MODE_HYBRID
from custom_components.aqara_fp2_counter.coordinator import (
    STATE_IDLE,
    STATE_PAUSED,
    AqaraFp2CounterCoordinator,
    Fp2CounterDevice,
    evaluate_homekit_states,
    parse_discovery,
    slugify,
    unknown_fp2_models,
)
from custom_components.aqara_fp2_counter.counter import (
    REGION_DETECTION,
    REGION_EDGE,
    CountStabilizer,
    ZoneMap,
    parse_targets,
)
from custom_components.aqara_fp2_counter.live_stream import (
    STREAM_LIVE,
    STREAM_NO_SESSION,
    STREAM_WATCHING,
)


class FakeStream:
    def __init__(self) -> None:
        self.wanted: set[str] = set()
        self.history: list[tuple[str, bool]] = []

    def set_wanted(self, did: str, want: bool) -> None:
        self.history.append((did, want))
        if want:
            self.wanted.add(did)
        else:
            self.wanted.discard(did)


class TestDiscoveryHelpers(unittest.TestCase):
    def test_slugify(self) -> None:
        self.assertEqual(slugify("Obývák FP2-B2C3"), "obyvak_fp2_b2c3")

    def test_parse_discovery_homekit_manual_and_exclude(self) -> None:
        found = [
            {
                "serial": "54EF44A1B2C3",
                "model": "PS-S02D",
                "original": "Presence-Sensor-FP2-B2C3",
                "name": "Living Room FP2",
                "area": "Living Room",
                "hk_device_id": "dev-1",
                "hk_entity_ids": ["binary_sensor.fp2_presence"],
            },
            # Non-FP2 model (FP1E) ignored silently
            {
                "serial": "54EF44112233",
                "model": "PS-S03D",
                "original": "FP1E",
                "name": "FP1E",
            },
            # Excluded FP2
            {
                "serial": "54EF44D4E5F6",
                "model": "PS-T02E",
                "original": "FP2-E5F6",
                "name": "Hallway FP2",
            },
        ]
        result = parse_discovery(
            found,
            manual=["54EF44A1B2C3", "54EF44998877"],
            exclude=["54EF44D4E5F6"],
        )
        keys = [d["key"] for d in result]
        self.assertEqual(keys, ["54ef44998877", "54ef44a1b2c3"])
        hk_dev = next(d for d in result if d["key"] == "54ef44a1b2c3")
        self.assertEqual(hk_dev["hk_entity_ids"], ["binary_sensor.fp2_presence"])
        manual_dev = next(d for d in result if d["key"] == "54ef44998877")
        self.assertEqual(manual_dev["hk_entity_ids"], [])

    def test_unknown_fp2_models(self) -> None:
        found = [
            {"model": "PS-S02X", "name": "New FP2"},
            {"model": "PS-S02D", "name": "Known FP2"},
            {"model": "PS-S04D", "name": "FP300"},
        ]
        self.assertEqual(unknown_fp2_models(found), {"PS-S02X": "New FP2"})

    def test_evaluate_homekit_states(self) -> None:
        self.assertTrue(evaluate_homekit_states(["off", "on", "unavailable"]))
        self.assertFalse(evaluate_homekit_states(["off", "off", "unknown"]))
        self.assertIsNone(evaluate_homekit_states(["unavailable", "unknown"]))
        self.assertIsNone(evaluate_homekit_states([]))


class TestCoordinatorDecisionLogic(unittest.TestCase):
    """Exercise coordinator hybrid/always-on/switch/edge flows without HA installed."""

    def _make_coordinator(
        self,
        *,
        mode: str = MODE_HYBRID,
        debounce: float = 0.0,
        hybrid_idle_delay: float = 15.0,
        hk_occupied: bool | None = False,
    ) -> tuple[AqaraFp2CounterCoordinator, Fp2CounterDevice, FakeStream, list[str], list]:
        coord = AqaraFp2CounterCoordinator.__new__(AqaraFp2CounterCoordinator)
        coord.tracking_mode = mode
        coord.debounce_seconds = debounce
        coord.stale_timeout = 5.0
        coord.exclude_edge = True
        coord.exclude_edge_grid = True
        coord.hybrid_idle_delay = hybrid_idle_delay
        coord._stream = FakeStream()
        coord._stopping = False
        coord._streams_activated = True
        coord._reauth_started = False

        notifications: list[str] = []
        scheduled_idle: list = []

        coord._notify = lambda dev: notifications.append(dev.key)

        def fake_schedule_idle(dev):
            if dev.idle_timer is not None:
                return

            def cancel():
                pass

            dev.idle_timer = cancel
            scheduled_idle.append(dev)

        coord._schedule_idle_release = fake_schedule_idle
        coord._reschedule_stabilizer_timer = lambda dev, now: None

        device = Fp2CounterDevice(
            info={"key": "54ef44a1b2c3", "did": "lumi1.54ef44a1b2c3", "name": "Room"},
            stabilizer=CountStabilizer(debounce_seconds=debounce, stale_timeout=5.0),
            hk_entity_ids=["binary_sensor.room_fp2"] if hk_occupied is not None else [],
            hk_occupied=hk_occupied,
            zone_map=ZoneMap.from_cloud_zones(
                [
                    {"rangeId": 1, "name": "Sofa", "regionType": REGION_DETECTION, "blockList": [40]},
                    {"rangeId": 103, "name": "Edge", "regionType": REGION_EDGE, "blockList": [1]},
                ]
            ),
            zones_loaded=True,
        )
        coord.devices = {device.key: device}
        coord._by_did = {device.did: device}
        return coord, device, coord._stream, notifications, scheduled_idle

    def test_hybrid_mode_empty_then_occupied_then_cooldown(self) -> None:
        coord, dev, stream, _, scheduled_idle = self._make_coordinator(
            mode=MODE_HYBRID, hk_occupied=False, hybrid_idle_delay=15.0
        )

        # Room starts empty -> instant 0, NO cloud stream opened.
        coord._evaluate_device(dev)
        self.assertEqual(dev.people_count, 0)
        self.assertEqual(dev.stream_state, STATE_IDLE)
        self.assertEqual(stream.wanted, set())

        # Someone enters -> HomeKit turns ON -> instant 1, stream opens!
        dev.hk_occupied = True
        coord._evaluate_device(dev)
        self.assertEqual(dev.people_count, 1)
        self.assertIn(dev.did, stream.wanted)

        # Live radar push arrives with 2 people inside + 1 in Edge + 1 interference
        targets = parse_targets(
            [
                {"id": 1, "x": 0, "y": 150, "state": "1", "rangeId": 1, "targetType": 0},
                {"id": 2, "x": 50, "y": 250, "state": "1", "rangeId": "", "targetType": 0},
                {"id": 3, "x": 390, "y": 10, "state": "1", "rangeId": 103, "targetType": 0},
                {"id": 4, "x": 100, "y": 200, "state": "1", "rangeId": "", "targetType": 1},
            ]
        )
        coord._handle_stream_event(dev.did, {"state": STREAM_LIVE, "targets": targets})
        self.assertEqual(dev.people_count, 2)
        self.assertEqual(dev.excluded_edge_count, 1)
        self.assertEqual(dev.interference_count, 1)
        self.assertEqual(dev.zone_counts, {"Sofa": 1})

        # Room empties -> HomeKit turns OFF -> instant 0, idle cooldown scheduled
        dev.hk_occupied = False
        coord._evaluate_device(dev)
        self.assertEqual(dev.people_count, 0)
        self.assertEqual(len(scheduled_idle), 1)
        # Stream stays warm during cooldown
        self.assertIn(dev.did, stream.wanted)

        # Lingering radar push during cooldown MUST NOT raise count above 0
        coord._handle_stream_event(dev.did, {"state": STREAM_LIVE, "targets": targets})
        self.assertEqual(dev.people_count, 0)

    def test_hybrid_falls_back_to_always_on_without_homekit(self) -> None:
        coord, dev, stream, _, _ = self._make_coordinator(
            mode=MODE_HYBRID, hk_occupied=None
        )
        self.assertEqual(coord.effective_mode_for(dev), MODE_ALWAYS_ON)
        coord._evaluate_device(dev)
        self.assertIn(dev.did, stream.wanted)

        # Watching sets count to 0 (empty room sends no pushes)
        coord._handle_stream_event(dev.did, {"state": STREAM_WATCHING})
        self.assertEqual(dev.people_count, 0)

    def test_switch_pause_stops_stream_and_sets_unknown(self) -> None:
        coord, dev, stream, _, _ = self._make_coordinator(
            mode=MODE_ALWAYS_ON, hk_occupied=True
        )
        coord._evaluate_device(dev)
        self.assertIn(dev.did, stream.wanted)

        coord.set_device_tracking(dev, False)
        self.assertNotIn(dev.did, stream.wanted)
        self.assertEqual(dev.stream_state, STATE_PAUSED)
        self.assertIsNone(dev.people_count)

        # Late live pushes while paused are ignored
        targets = parse_targets(
            [{"id": 1, "x": 0, "y": 150, "state": "1", "rangeId": 1, "targetType": 0}]
        )
        coord._handle_stream_event(dev.did, {"state": STREAM_LIVE, "targets": targets})
        self.assertIsNone(dev.people_count)

        # Re-enabling resumes stream
        coord.set_device_tracking(dev, True)
        self.assertIn(dev.did, stream.wanted)

    def test_no_session_marks_unavailable(self) -> None:
        coord, dev, _, _, _ = self._make_coordinator(mode=MODE_ALWAYS_ON)
        coord._handle_stream_event(dev.did, {"state": STREAM_NO_SESSION})
        self.assertFalse(dev.available)
        self.assertIsNone(dev.people_count)

    def test_emits_info_and_debug_logs_on_count_updates(self) -> None:
        coord, dev, _, _, _ = self._make_coordinator(
            mode=MODE_ALWAYS_ON, debounce=0.0, hk_occupied=True
        )
        targets = parse_targets(
            [
                {"id": 1, "x": 0, "y": 150, "state": "1", "rangeId": 1, "targetType": 0},
                {"id": 2, "x": 390, "y": 10, "state": "1", "rangeId": 103, "targetType": 0},
            ]
        )
        with self.assertLogs(
            "custom_components.aqara_fp2_counter.coordinator", level="DEBUG"
        ) as logs:
            coord._handle_stream_event(dev.did, {"state": STREAM_WATCHING})
            coord._handle_stream_event(
                dev.did, {"state": STREAM_LIVE, "targets": targets}
            )
        joined = "\n".join(logs.output)
        self.assertIn("stream state", joined)
        self.assertIn("people count 0 -> 1", joined)
        self.assertIn("edge_filtered=1", joined)
        self.assertIn("targets=[", joined)


if __name__ == "__main__":
    unittest.main()
