"""Pure people-counting, Edge-zone filtering, and debounce logic for Aqara FP2.

Free of Home Assistant imports so every counting rule and edge case can be
verified with fast, deterministic unit tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from typing import Any, Iterator

from .aqara_cloud import RID_POSITIONS

# FP2 zone grid dimensions (wall-mount mapping verified by sfortis/fp2-companion).
COLUMNS = 16
ROWS = 20
BLOCK_COUNT = COLUMNS * ROWS
UNITS_PER_BLOCK = 50.0
GRID_HALF_WIDTH = 8.0

# Target types in 4.22.700 payloads.
TARGET_PERSON = 0
TARGET_INTERFERENCE = 1

# Zone regionType values from devex/radar/range/list.
REGION_DETECTION = 0
REGION_INTERFERENCE = 1
REGION_ENTRANCE = 2
REGION_EDGE = 3


def to_grid(x: float, y: float) -> tuple[float, float]:
    """Convert raw FP2 radar coordinates to (col, row) on the 16x20 map."""
    return GRID_HALF_WIDTH - x / UNITS_PER_BLOCK, y / UNITS_PER_BLOCK


def grid_block(col: float, row: float) -> int | None:
    """Return 1-based row-major block ID (1..320) for (col, row), or None if out of bounds."""
    if not (math.isfinite(col) and math.isfinite(row)):
        return None
    c = math.floor(col)
    r = math.floor(row)
    if 0 <= c < COLUMNS and 0 <= r < ROWS:
        return r * COLUMNS + c + 1
    return None


@dataclass(frozen=True, slots=True)
class Target:
    """One active target from an FP2 4.22.700 push."""

    target_id: Any
    target_type: int
    x: float
    y: float
    col: float
    row: float
    block_id: int | None
    zone_id: int | None


@dataclass(frozen=True, slots=True)
class ZoneMap:
    """Parsed FP2 zone layout used to exclude Edge targets and label zones."""

    edge_range_ids: frozenset[int] = frozenset()
    edge_blocks: frozenset[int] = frozenset()
    interference_range_ids: frozenset[int] = frozenset()
    entrance_range_ids: frozenset[int] = frozenset()
    detection_zones: dict[int, str] = field(default_factory=dict)
    zone_names: dict[int, str] = field(default_factory=dict)

    @classmethod
    def from_cloud_zones(cls, zones: list[dict[str, Any]] | None) -> ZoneMap:
        """Build a ZoneMap from the `devex/radar/range/list` cloud response."""
        edge_ids: set[int] = set()
        edge_blocks: set[int] = set()
        interference_ids: set[int] = set()
        entrance_ids: set[int] = set()
        detection_zones: dict[int, str] = {}
        zone_names: dict[int, str] = {}

        for zone in zones or []:
            if not isinstance(zone, dict):
                continue
            range_id = _parse_int(zone.get("rangeId"))
            region_type = _parse_int(zone.get("regionType"))
            name = str(zone.get("name") or "").strip()

            if range_id is not None and name:
                zone_names[range_id] = name

            if region_type == REGION_EDGE:
                if range_id is not None:
                    edge_ids.add(range_id)
                for block in zone.get("blockList") or []:
                    b = _parse_int(block)
                    if b is not None and 1 <= b <= BLOCK_COUNT:
                        edge_blocks.add(b)
            elif region_type == REGION_INTERFERENCE:
                if range_id is not None:
                    interference_ids.add(range_id)
            elif region_type == REGION_ENTRANCE:
                if range_id is not None:
                    entrance_ids.add(range_id)
            elif region_type == REGION_DETECTION:
                if range_id is not None:
                    detection_zones[range_id] = name or f"Zone {range_id}"

        return cls(
            edge_range_ids=frozenset(edge_ids),
            edge_blocks=frozenset(edge_blocks),
            interference_range_ids=frozenset(interference_ids),
            entrance_range_ids=frozenset(entrance_ids),
            detection_zones=detection_zones,
            zone_names=zone_names,
        )


@dataclass(frozen=True, slots=True)
class FrameCount:
    """Count breakdown computed from a single FP2 target frame."""

    people_count: int
    interference_count: int
    excluded_edge_count: int
    zone_counts: dict[str, int]


def _parse_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text and (text.isdigit() or (text.startswith("-") and text[1:].isdigit())):
            return int(text)
    return None


def parse_targets(value: Any) -> list[Target]:
    """Parse active targets (`state == "1"`) from a `4.22.700` value."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    if not isinstance(value, list):
        return []

    out: list[Target] = []
    for slot in value:
        if not isinstance(slot, dict) or str(slot.get("state")) != "1":
            continue
        try:
            x = float(slot.get("x"))
            y = float(slot.get("y"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        col, row = to_grid(x, y)
        target_type = _parse_int(slot.get("targetType"))
        if target_type is None:
            target_type = TARGET_PERSON
        zone_id = _parse_int(slot.get("rangeId"))
        out.append(
            Target(
                target_id=slot.get("id"),
                target_type=target_type,
                x=x,
                y=y,
                col=round(col, 2),
                row=round(row, 2),
                block_id=grid_block(col, row),
                zone_id=zone_id,
            )
        )
    return out


def positions_from_message(
    message: Any,
) -> Iterator[tuple[str | None, Any, list[Target]]]:
    """Yield `(did, timestamp, targets)` for every `4.22.700` item in a WS payload."""
    items = message if isinstance(message, list) else [message]
    for item in items:
        result = item.get("result") if isinstance(item, dict) else None
        if not isinstance(result, dict) or result.get("attr") != RID_POSITIONS:
            continue
        yield (
            result.get("subjectId"),
            result.get("timeStamp"),
            parse_targets(result.get("value")),
        )


def is_in_edge_zone(
    target: Target,
    zone_map: ZoneMap,
    *,
    use_grid_fallback: bool = True,
) -> bool:
    """Return True if a person target sits in the room's Edge/Boundary zone.

    Firmware `rangeId` is checked first (works regardless of wall/ceiling mount).
    When a target carries no `rangeId` and `use_grid_fallback` is enabled, its
    wall-mount grid block is checked against the Edge zone's `blockList`.
    """
    if target.zone_id is not None:
        if target.zone_id in zone_map.edge_range_ids:
            return True
        if (
            target.zone_id in zone_map.detection_zones
            or target.zone_id in zone_map.entrance_range_ids
        ):
            return False

    if (
        use_grid_fallback
        and zone_map.edge_blocks
        and target.block_id is not None
        and target.block_id in zone_map.edge_blocks
    ):
        return True

    return False


def count_frame(
    targets: list[Target],
    zone_map: ZoneMap | None = None,
    *,
    exclude_edge: bool = True,
    exclude_edge_grid: bool = True,
) -> FrameCount:
    """Count people inside the room from one frame of parsed FP2 targets."""
    zmap = zone_map or ZoneMap()
    people = 0
    interference = 0
    excluded_edge = 0
    zone_counts: dict[str, int] = {}

    for target in targets:
        if target.target_type == TARGET_INTERFERENCE:
            interference += 1
            continue

        if exclude_edge and is_in_edge_zone(
            target, zmap, use_grid_fallback=exclude_edge_grid
        ):
            excluded_edge += 1
            continue

        people += 1
        if target.zone_id is not None and target.zone_id in zmap.detection_zones:
            zname = zmap.detection_zones[target.zone_id]
            zone_counts[zname] = zone_counts.get(zname, 0) + 1

    return FrameCount(
        people_count=people,
        interference_count=interference,
        excluded_edge_count=excluded_edge,
        zone_counts=zone_counts,
    )


class CountStabilizer:
    """Time-based debounce and stale-timeout filter for radar people counts.

    - Prevents single-frame radar spikes or dropouts from churning Home Assistant
      state or firing automations falsely.
    - Handles FP2's silence behavior: when a room empties, FP2 stops pushing
      4.22.700 messages, so after `stale_timeout` seconds without pushes the
      count drops cleanly to 0.
    - Supports immediate authoritative overrides via `force(...)` (e.g., when
      local HomeKit presence turns off).
    """

    def __init__(
        self,
        debounce_seconds: float = 2.0,
        stale_timeout: float = 5.0,
    ) -> None:
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self.stale_timeout = max(0.0, float(stale_timeout))
        self.confirmed: int | None = None
        self.raw: int | None = None
        self.pending: int | None = None
        self.pending_since: float | None = None
        self.last_push_at: float | None = None

    def observe(self, raw_count: int, now: float) -> bool:
        """Feed one raw frame count at timestamp `now`.

        Returns True if `self.confirmed` changed.
        """
        self.raw = raw_count
        self.last_push_at = now

        if self.debounce_seconds <= 0.0 or self.confirmed is None:
            changed = self.confirmed != raw_count
            self.confirmed = raw_count
            self.pending = None
            self.pending_since = None
            return changed

        if raw_count == self.confirmed:
            self.pending = None
            self.pending_since = None
            return False

        if self.pending == raw_count:
            if (
                self.pending_since is not None
                and (now - self.pending_since) >= self.debounce_seconds
            ):
                self.confirmed = raw_count
                self.pending = None
                self.pending_since = None
                return True
            return False

        self.pending = raw_count
        self.pending_since = now
        return False

    def check_timers(self, now: float) -> bool:
        """Advance time-based transitions (pending-zero debounce and stale timeout).

        Returns True if `self.confirmed` changed.
        """
        # If an explicit 0-person frame started a debounce and the room then
        # went silent (as FP2 does when empty), promote 0 once debounce elapses.
        if (
            self.pending == 0
            and self.pending_since is not None
            and (now - self.pending_since) >= self.debounce_seconds
        ):
            changed = self.confirmed != 0
            self.confirmed = 0
            self.pending = None
            self.pending_since = None
            return changed

        # If no push arrived for stale_timeout seconds, room is empty.
        if (
            self.last_push_at is not None
            and self.stale_timeout > 0.0
            and (now - self.last_push_at) >= self.stale_timeout
        ):
            changed = self.confirmed != 0
            self.raw = 0
            self.confirmed = 0
            self.pending = None
            self.pending_since = None
            self.last_push_at = None
            return changed

        return False

    def force(self, value: int | None) -> bool:
        """Set an authoritative count immediately (e.g., HomeKit off -> 0, paused -> None).

        Returns True if `self.confirmed` changed.
        """
        changed = self.confirmed != value
        self.confirmed = value
        self.raw = value
        self.pending = None
        self.pending_since = None
        if value is None or value == 0:
            self.last_push_at = None
        return changed

    def next_deadline(self) -> float | None:
        """Return the earliest timestamp when `check_timers` could trigger, or None."""
        deadlines: list[float] = []
        if self.pending == 0 and self.pending_since is not None:
            deadlines.append(self.pending_since + self.debounce_seconds)
        if (
            self.last_push_at is not None
            and self.stale_timeout > 0.0
            and (self.confirmed not in (None, 0) or self.pending is not None)
        ):
            deadlines.append(self.last_push_at + self.stale_timeout)
        return min(deadlines) if deadlines else None
