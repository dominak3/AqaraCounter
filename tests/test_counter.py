"""Tests for FP2 target parsing, Edge-zone filtering, and debounce stabilization."""

from __future__ import annotations

import json
import unittest

import _bootstrap  # noqa: F401
from custom_components.aqara_fp2_counter.counter import (
    REGION_DETECTION,
    REGION_EDGE,
    REGION_ENTRANCE,
    REGION_INTERFERENCE,
    TARGET_INTERFERENCE,
    TARGET_PERSON,
    CountStabilizer,
    ZoneMap,
    count_frame,
    grid_block,
    parse_targets,
    positions_from_message,
    to_grid,
)


def _slot(
    slot_id: int,
    x: float = 0,
    y: float = 100,
    state: str = "1",
    zone: int | str = "",
    kind: int = TARGET_PERSON,
) -> dict:
    return {
        "id": slot_id,
        "x": x,
        "y": y,
        "state": state,
        "rangeId": zone,
        "targetType": kind,
    }


SAMPLE_ZONES = [
    {
        "rangeId": 1,
        "name": "Sofa",
        "regionType": REGION_DETECTION,
        "blockList": [40, 41, 56, 57],
    },
    {
        "rangeId": 2,
        "name": "Desk",
        "regionType": REGION_DETECTION,
        "blockList": [168, 169],
    },
    {
        "rangeId": 101,
        "name": "Fan",
        "regionType": REGION_INTERFERENCE,
        "blockList": [100],
    },
    {
        "rangeId": 102,
        "name": "Door",
        "regionType": REGION_ENTRANCE,
        "blockList": [20],
    },
    {
        "rangeId": 103,
        "name": "Boundary",
        "regionType": REGION_EDGE,
        # Row 0 col 0..2 -> blocks 1, 2, 3
        "blockList": [1, 2, 3],
    },
]


class TestTargetParsingAndEdgeFiltering(unittest.TestCase):
    def test_grid_transform_and_block_id(self) -> None:
        self.assertEqual(to_grid(0, 0), (8.0, 0.0))
        self.assertEqual(to_grid(400, 1000), (0.0, 20.0))
        self.assertEqual(to_grid(-400, 0), (16.0, 0.0))

        # col=0, row=0 -> block 1
        self.assertEqual(grid_block(0.5, 0.2), 1)
        # col=7.2, row=10.36 -> row 10, col 7 -> 10*16 + 7 + 1 = 168
        self.assertEqual(grid_block(7.2, 10.36), 168)
        # Out of grid
        self.assertIsNone(grid_block(-0.1, 0.0))
        self.assertIsNone(grid_block(16.0, 0.0))
        self.assertIsNone(grid_block(0.0, 20.0))

    def test_parse_targets_ignores_inactive_and_malformed(self) -> None:
        payload = json.dumps(
            [
                _slot(9, 40, 518, "1", 2, TARGET_PERSON),
                _slot(2, 0, 0, "0", "", TARGET_PERSON),
                {"state": "1", "x": "bad", "y": 100},
                _slot(3, -100, 300, "1", "", TARGET_INTERFERENCE),
            ]
        )
        targets = parse_targets(payload)
        self.assertEqual(len(targets), 2)
        self.assertEqual(targets[0].target_id, 9)
        self.assertEqual(targets[0].zone_id, 2)
        self.assertEqual(targets[0].block_id, 168)
        self.assertEqual(targets[1].target_type, TARGET_INTERFERENCE)
        self.assertIsNone(targets[1].zone_id)

    def test_positions_from_message_filters_attr(self) -> None:
        msg = [
            {
                "result": {
                    "attr": "3.51.85",
                    "subjectId": "lumi1.aaa",
                    "value": "1",
                }
            },
            {
                "result": {
                    "attr": "4.22.700",
                    "subjectId": "lumi1.bbb",
                    "timeStamp": 12345,
                    "value": json.dumps([_slot(1, 40, 518, "1", 2)]),
                }
            },
        ]
        items = list(positions_from_message(msg))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0][0], "lumi1.bbb")
        self.assertEqual(items[0][1], 12345)
        self.assertEqual(len(items[0][2]), 1)

    def test_count_frame_filters_interference_and_edge_by_zone_and_grid(self) -> None:
        zmap = ZoneMap.from_cloud_zones(SAMPLE_ZONES)
        targets = parse_targets(
            [
                # Person 1 in Desk (zone 2)
                _slot(1, 40, 518, "1", 2, TARGET_PERSON),
                # Person 2 in unzoned room area (col=8, row=2 -> block 41, NOT in edge)
                _slot(2, 0, 120, "1", "", TARGET_PERSON),
                # Person 3 tagged with Edge zoneId 103
                _slot(3, 100, 200, "1", 103, TARGET_PERSON),
                # Person 4 untagged, standing in Edge block 1 (col=0.2, row=0.2 -> x=390, y=10)
                _slot(4, 390, 10, "1", "", TARGET_PERSON),
                # Interference target (fan)
                _slot(5, -100, 300, "1", "", TARGET_INTERFERENCE),
            ]
        )

        # Default: both firmware rangeId=103 and wall-mount edge grid filter active
        res = count_frame(targets, zmap, exclude_edge=True, exclude_edge_grid=True)
        self.assertEqual(res.people_count, 2)
        self.assertEqual(res.interference_count, 1)
        self.assertEqual(res.excluded_edge_count, 2)
        self.assertEqual(res.zone_counts, {"Desk": 1})

        # Ceiling mount mode (exclude_edge_grid=False): still filters rangeId=103!
        res_ceiling = count_frame(
            targets, zmap, exclude_edge=True, exclude_edge_grid=False
        )
        self.assertEqual(res_ceiling.people_count, 3)
        self.assertEqual(res_ceiling.excluded_edge_count, 1)

        # Edge filtering completely disabled
        res_all = count_frame(targets, zmap, exclude_edge=False)
        self.assertEqual(res_all.people_count, 4)
        self.assertEqual(res_all.excluded_edge_count, 0)
        self.assertEqual(res_all.interference_count, 1)

    def test_detection_zone_overrides_edge_grid_overlap(self) -> None:
        # Even if grid coords happen to map to block 1, explicit detection zoneId=1 wins.
        zmap = ZoneMap.from_cloud_zones(SAMPLE_ZONES)
        targets = parse_targets([_slot(1, 390, 10, "1", 1, TARGET_PERSON)])
        res = count_frame(targets, zmap, exclude_edge=True, exclude_edge_grid=True)
        self.assertEqual(res.people_count, 1)
        self.assertEqual(res.excluded_edge_count, 0)
        self.assertEqual(res.zone_counts, {"Sofa": 1})


class TestCountStabilizer(unittest.TestCase):
    def test_zero_debounce_updates_immediately(self) -> None:
        s = CountStabilizer(debounce_seconds=0.0, stale_timeout=5.0)
        self.assertTrue(s.observe(1, 10.0))
        self.assertEqual(s.confirmed, 1)
        self.assertFalse(s.observe(1, 10.75))
        self.assertTrue(s.observe(2, 11.5))
        self.assertEqual(s.confirmed, 2)

    def test_suppresses_single_frame_spike_and_dropout(self) -> None:
        s = CountStabilizer(debounce_seconds=2.0, stale_timeout=5.0)
        self.assertTrue(s.observe(1, 100.0))  # Initial value confirms immediately
        self.assertEqual(s.confirmed, 1)

        # Brief 1-frame ghost spike to 2, then back to 1
        self.assertFalse(s.observe(2, 100.75))
        self.assertEqual(s.confirmed, 1)
        self.assertFalse(s.observe(1, 101.50))
        self.assertEqual(s.confirmed, 1)
        self.assertIsNone(s.pending)

        # Sustained transition to 2 (>= 2.0 s)
        self.assertFalse(s.observe(2, 102.0))
        self.assertFalse(s.observe(2, 102.75))
        self.assertFalse(s.observe(2, 103.5))
        self.assertTrue(s.observe(2, 104.25))
        self.assertEqual(s.confirmed, 2)

        # Brief 1-frame dropout to 1, then back to 2
        self.assertFalse(s.observe(1, 105.0))
        self.assertFalse(s.observe(2, 105.75))
        self.assertEqual(s.confirmed, 2)

    def test_pending_zero_promotes_even_if_room_goes_silent(self) -> None:
        s = CountStabilizer(debounce_seconds=2.0, stale_timeout=5.0)
        s.observe(1, 10.0)
        # Explicit 0-person frame (e.g. only interference remains), then silence
        self.assertFalse(s.observe(0, 11.0))
        self.assertEqual(s.next_deadline(), 13.0)
        self.assertFalse(s.check_timers(12.5))
        self.assertEqual(s.confirmed, 1)
        self.assertTrue(s.check_timers(13.0))
        self.assertEqual(s.confirmed, 0)

    def test_stale_timeout_resets_silent_room_to_zero(self) -> None:
        s = CountStabilizer(debounce_seconds=2.0, stale_timeout=5.0)
        s.observe(2, 100.0)
        self.assertEqual(s.confirmed, 2)
        self.assertEqual(s.next_deadline(), 105.0)
        self.assertFalse(s.check_timers(104.9))
        self.assertTrue(s.check_timers(105.0))
        self.assertEqual(s.confirmed, 0)
        self.assertIsNone(s.next_deadline())

    def test_force_overrides_immediately(self) -> None:
        s = CountStabilizer(debounce_seconds=2.0, stale_timeout=5.0)
        s.observe(3, 50.0)
        self.assertTrue(s.force(0))
        self.assertEqual(s.confirmed, 0)
        self.assertIsNone(s.pending)
        self.assertIsNone(s.next_deadline())
        self.assertFalse(s.force(0))
        self.assertTrue(s.force(None))
        self.assertIsNone(s.confirmed)


if __name__ == "__main__":
    unittest.main()
