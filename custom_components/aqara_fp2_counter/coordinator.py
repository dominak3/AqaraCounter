"""Pure device discovery helpers and Home Assistant runtime coordinator.

Pure helpers (`slugify`, `parse_discovery`, `unknown_fp2_models`,
`evaluate_homekit_states`) have no Home Assistant runtime dependency so they
can be unit-tested cleanly on any Python interpreter.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
import os
import re
import time
from typing import TYPE_CHECKING, Any
import unicodedata

from .aqara_cloud import (
    CODES_NOT_ON_ACCOUNT,
    AqaraAuthError,
    AqaraCloud,
    AqaraError,
    SessionStore,
    did_from_serial,
)
from .auth import parse_identities
from .const import (
    CONF_APP_IDENTITIES,
    CONF_DEBOUNCE_SECONDS,
    CONF_DEVICES,
    CONF_EXCLUDE,
    CONF_EXCLUDE_EDGE,
    CONF_EXCLUDE_EDGE_GRID,
    CONF_HYBRID_IDLE_DELAY,
    CONF_STALE_TIMEOUT,
    CONF_TOKEN_CHECK_TIME,
    CONF_TRACKING_MODE,
    DEFAULT_DEBOUNCE_SECONDS,
    DEFAULT_EXCLUDE_EDGE,
    DEFAULT_EXCLUDE_EDGE_GRID,
    DEFAULT_HYBRID_IDLE_DELAY,
    DEFAULT_STALE_TIMEOUT,
    DEFAULT_TOKEN_CHECK_TIME,
    DEFAULT_TRACKING_MODE,
    DOMAIN,
    FP2_MODEL_FAMILIES,
    FP2_MODELS,
    HOMEKIT_DOMAIN,
    MODE_ALWAYS_ON,
    MODE_HYBRID,
    SESSION_NAME,
    ZONES_REFRESH_HOURS,
)
from .counter import CountStabilizer, ZoneMap, count_frame
from .live_stream import (
    STREAM_LIVE,
    STREAM_NO_SESSION,
    STREAM_REFUSED,
    STREAM_RETRYING,
    STREAM_STARTING,
    STREAM_STOPPED,
    STREAM_WATCHING,
    LiveStreamManager,
    make_aiohttp_connector,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant

try:
    from homeassistant.core import callback as hass_callback
except ImportError:  # Allows running pure unit tests without Home Assistant installed.
    def hass_callback(func: Any) -> Any:
        return func

_LOGGER = logging.getLogger(__name__)

# Extra stream states owned by the coordinator (not emitted by LiveStreamManager).
STATE_IDLE = "idle"
STATE_PAUSED = "paused"

RESCAN_DELAY_SECONDS = 10.0


# ---------------------------------------------------------------- pure helpers
def slugify(text: str | None) -> str:
    """Fold a device name into a Home Assistant-style entity slug."""
    folded = unicodedata.normalize("NFKD", str(text or ""))
    folded = folded.encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", folded).strip("_")


def parse_discovery(
    found: list[dict[str, Any]] | None,
    manual: list[str] | tuple[str, ...] = (),
    exclude: list[str] | tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Combine HomeKit-discovered FP2 rows with manual serials and exclusions."""
    skip = {str(s).strip().lower() for s in exclude}
    out: dict[str, dict[str, Any]] = {}

    for row in found or []:
        if row.get("model") not in FP2_MODELS:
            continue
        try:
            did = did_from_serial(row.get("serial"))
        except ValueError:
            continue
        key = did.split(".", 1)[1]
        original = row.get("original") or row.get("name") or did
        out[key] = {
            "key": key,
            "did": did,
            "name": row.get("name") or original,
            "prefix": slugify(original),
            "area": row.get("area"),
            "hk_device_id": row.get("hk_device_id"),
            "hk_entity_ids": list(row.get("hk_entity_ids") or []),
        }

    for serial in manual or ():
        try:
            did = did_from_serial(serial)
        except ValueError:
            continue
        key = did.split(".", 1)[1]
        name = f"FP2 {key[-4:].upper()}"
        out.setdefault(
            key,
            {
                "key": key,
                "did": did,
                "name": name,
                "prefix": slugify(name),
                "area": None,
                "hk_device_id": None,
                "hk_entity_ids": [],
            },
        )

    return [device for key, device in sorted(out.items()) if key not in skip]


def unknown_fp2_models(found: list[dict[str, Any]] | None) -> dict[str, str]:
    """Return FP2-family HomeKit models not yet in `FP2_MODELS`."""
    out: dict[str, str] = {}
    for row in found or []:
        model = row.get("model")
        if (
            isinstance(model, str)
            and model not in FP2_MODELS
            and model.startswith(FP2_MODEL_FAMILIES)
        ):
            out.setdefault(model, str(row.get("name") or row.get("original") or model))
    return out


def evaluate_homekit_states(states: list[str | None]) -> bool | None:
    """Compute room occupancy from a device's HomeKit occupancy binary_sensor states.

    - Returns True if any sensor is "on".
    - Returns False if at least one sensor is "off" and none is "on".
    - Returns None if no valid sensor state is available (unavailable/unknown/empty).
    """
    saw_off = False
    for state in states:
        if state == "on":
            return True
        if state == "off":
            saw_off = True
    return False if saw_off else None


def signal_added(entry_id: str) -> str:
    """Dispatcher signal emitted when a new FP2 device is registered."""
    return f"{DOMAIN}_{entry_id}_added"


def signal_changed(entry_id: str, key: str) -> str:
    """Dispatcher signal emitted when one FP2 device's entity state changed."""
    return f"{DOMAIN}_{entry_id}_changed_{key}"


@dataclass
class Fp2CounterDevice:
    """Runtime state for one tracked Aqara FP2 sensor."""

    info: dict[str, Any]
    stabilizer: CountStabilizer
    tracking_enabled: bool = True
    hk_entity_ids: list[str] = field(default_factory=list)
    hk_occupied: bool | None = None
    zone_map: ZoneMap = field(default_factory=ZoneMap)
    zones_loaded: bool = False
    stream_state: str = STATE_IDLE
    last_error: str | None = None
    interference_count: int = 0
    excluded_edge_count: int = 0
    zone_counts: dict[str, int] = field(default_factory=dict)
    last_push_iso: str | None = None
    idle_timer: Any | None = None
    stabilizer_timer: Any | None = None
    hk_unlisten: Any | None = None

    @property
    def key(self) -> str:
        return str(self.info["key"])

    @property
    def did(self) -> str:
        return str(self.info["did"])

    @property
    def name(self) -> str:
        return str(self.info["name"])

    @property
    def people_count(self) -> int | None:
        return self.stabilizer.confirmed

    @property
    def available(self) -> bool:
        return self.stream_state not in (STREAM_NO_SESSION, STREAM_REFUSED)


class AqaraFp2CounterCoordinator:
    """Manage Aqara Cloud session, FP2 discovery, HomeKit hybrid gating, and counting."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry[Any],
        state_dir: str,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.state_dir = state_dir

        options = entry.options
        data = entry.data
        self.tracking_mode: str = str(
            options.get(
                CONF_TRACKING_MODE,
                data.get(CONF_TRACKING_MODE, DEFAULT_TRACKING_MODE),
            )
        )
        self.debounce_seconds: float = float(
            options.get(CONF_DEBOUNCE_SECONDS, DEFAULT_DEBOUNCE_SECONDS)
        )
        self.stale_timeout: float = float(
            options.get(CONF_STALE_TIMEOUT, DEFAULT_STALE_TIMEOUT)
        )
        self.exclude_edge: bool = bool(
            options.get(CONF_EXCLUDE_EDGE, DEFAULT_EXCLUDE_EDGE)
        )
        self.exclude_edge_grid: bool = bool(
            options.get(CONF_EXCLUDE_EDGE_GRID, DEFAULT_EXCLUDE_EDGE_GRID)
        )
        self.hybrid_idle_delay: float = float(
            options.get(CONF_HYBRID_IDLE_DELAY, DEFAULT_HYBRID_IDLE_DELAY)
        )
        self.manual_devices: list[str] = list(options.get(CONF_DEVICES, []))
        self.exclude_devices: list[str] = list(options.get(CONF_EXCLUDE, []))
        self.token_check_time: str = str(
            options.get(CONF_TOKEN_CHECK_TIME, DEFAULT_TOKEN_CHECK_TIME)
        )
        identities = [
            (pair[0], pair[1])
            for pair in parse_identities(options.get(CONF_APP_IDENTITIES, []))
        ]

        self._store = SessionStore(os.path.join(state_dir, SESSION_NAME))
        self._cloud = AqaraCloud(self._store, identities=identities)
        self._cloud_lock = asyncio.Lock()

        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        self._stream = LiveStreamManager(
            get_push_socket=self._async_push_socket,
            view_subscribe=self._async_view_subscribe,
            view_unsubscribe=self._async_view_unsubscribe,
            view_heartbeat=self._async_view_heartbeat,
            on_event=self._handle_stream_event,
            on_auth_error=self._handle_auth_error,
            connect=make_aiohttp_connector(async_get_clientsession(hass)),
        )

        self.devices: dict[str, Fp2CounterDevice] = {}
        self._by_did: dict[str, Fp2CounterDevice] = {}
        self._streams_activated = False
        self._stopping = False
        self._stopped = False
        self._reauth_started = False
        self._unlisteners: list[CALLBACK_TYPE] = []
        self._rescan_cancel: CALLBACK_TYPE | None = None
        self._warned_models: set[str] = set()

    # ------------------------------------------------------------ cloud calls
    async def async_call_locked(self, func: Callable[..., Any], *args: Any) -> Any:
        """Run a blocking cloud operation serialized under the cloud lock."""
        async with self._cloud_lock:
            return await self.hass.async_add_executor_job(func, *args)

    async def _async_push_socket(self) -> tuple[str, dict[str, str]]:
        return await self.async_call_locked(self._cloud.push_socket)

    async def _async_view_subscribe(self, did: str, client_id: str) -> None:
        await self.async_call_locked(self._cloud.view_subscribe, did, client_id)

    async def _async_view_unsubscribe(self, did: str, client_id: str) -> None:
        await self.async_call_locked(self._cloud.view_unsubscribe, did, client_id)

    async def _async_view_heartbeat(self, did: str) -> None:
        await self.async_call_locked(self._cloud.view_heartbeat, did)

    # -------------------------------------------------------------- lifecycle
    async def async_start(self) -> None:
        """Discover FP2 devices, load zones, and arm periodic maintenance tasks."""
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        from homeassistant.helpers.event import (
            async_track_time_change,
            async_track_time_interval,
        )

        await self._async_check_token(raise_on_auth=True)
        await self._async_discover_and_add(emit_signal=False)
        await self.async_refresh_zones()

        # Watch HomeKit device & entity registry changes for new FP2s or zones.
        self._unlisteners.append(
            self.hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED, self._on_registry_updated
            )
        )
        self._unlisteners.append(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._on_entity_registry_updated
            )
        )

        # Daily token freshness check.
        hour, minute, second = (
            [int(p) for p in self.token_check_time.split(":")] + [0, 0]
        )[:3]
        self._unlisteners.append(
            async_track_time_change(
                self.hass,
                self._on_daily_token_check,
                hour=hour,
                minute=minute,
                second=second,
            )
        )

        # Periodic zone refresh (picks up Edge/Detection zone edits from Aqara app).
        self._unlisteners.append(
            async_track_time_interval(
                self.hass,
                self._on_periodic_zone_refresh,
                timedelta(hours=ZONES_REFRESH_HOURS),
            )
        )

    def activate_streams(self) -> None:
        """Start streaming for all enabled devices after switch states have restored."""
        self._streams_activated = True
        for device in list(self.devices.values()):
            self._evaluate_device(device)

    async def async_stop(self) -> None:
        """Cancel timers, stop listeners, and close the live WebSocket cleanly."""
        if self._stopped:
            return
        self._stopped = True
        self._stopping = True

        if self._rescan_cancel is not None:
            self._rescan_cancel()
            self._rescan_cancel = None

        for unlisten in self._unlisteners:
            unlisten()
        self._unlisteners.clear()

        for device in list(self.devices.values()):
            self._cancel_device_timers(device)
            if device.hk_unlisten is not None:
                device.hk_unlisten()
                device.hk_unlisten = None

        await self._stream.async_stop()

    # --------------------------------------------------------------- discovery
    def _scan_homekit_fp2s(self) -> list[dict[str, Any]]:
        """Read all Aqara PS-* HomeKit devices and their occupancy binary_sensors."""
        from homeassistant.components.binary_sensor import BinarySensorDeviceClass
        from homeassistant.helpers import (
            area_registry as ar,
            device_registry as dr,
            entity_registry as er,
        )

        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        area_reg = ar.async_get(self.hass)
        rows: dict[str, dict[str, Any]] = {}

        for hk_entry in self.hass.config_entries.async_entries(HOMEKIT_DOMAIN):
            for dev in dr.async_entries_for_config_entry(dev_reg, hk_entry.entry_id):
                model = dev.model
                if not (isinstance(model, str) and model.startswith("PS-")):
                    continue
                area = area_reg.async_get_area(dev.area_id) if dev.area_id else None
                occupancy_ids: list[str] = []
                fallback_binary_ids: list[str] = []
                for ent in er.async_entries_for_device(
                    ent_reg, dev.id, include_disabled_entities=False
                ):
                    if ent.domain != "binary_sensor":
                        continue
                    fallback_binary_ids.append(ent.entity_id)
                    if (
                        ent.device_class == BinarySensorDeviceClass.OCCUPANCY
                        or ent.original_device_class
                        == BinarySensorDeviceClass.OCCUPANCY
                    ):
                        occupancy_ids.append(ent.entity_id)

                rows[dev.id] = {
                    "serial": dev.serial_number,
                    "model": model,
                    "original": dev.name,
                    "name": dev.name_by_user or dev.name,
                    "area": area.name if area else None,
                    "hk_device_id": dev.id,
                    "hk_entity_ids": occupancy_ids or fallback_binary_ids,
                }
        return list(rows.values())

    async def _async_discover_and_add(self, *, emit_signal: bool) -> list[Fp2CounterDevice]:
        """Discover FP2 devices and attach HomeKit occupancy listeners."""
        from homeassistant.helpers.dispatcher import async_dispatcher_send

        found = self._scan_homekit_fp2s()
        for model, name in unknown_fp2_models(found).items():
            if model not in self._warned_models:
                self._warned_models.add(model)
                _LOGGER.warning(
                    "Skipping unrecognized FP2-family HomeKit model %s (%s); "
                    "you can still add its serial manually in options",
                    model,
                    name,
                )

        discovered = parse_discovery(found, self.manual_devices, self.exclude_devices)
        added: list[Fp2CounterDevice] = []

        for info in discovered:
            key = info["key"]
            if key in self.devices:
                # Refresh HomeKit entity links if zones/entities changed.
                existing = self.devices[key]
                new_ids = list(info.get("hk_entity_ids") or [])
                if new_ids != existing.hk_entity_ids:
                    existing.hk_entity_ids = new_ids
                    self._bind_homekit_listener(existing)
                    if self._streams_activated:
                        self._evaluate_device(existing)
                continue

            device = Fp2CounterDevice(
                info=info,
                stabilizer=CountStabilizer(
                    debounce_seconds=self.debounce_seconds,
                    stale_timeout=self.stale_timeout,
                ),
                hk_entity_ids=list(info.get("hk_entity_ids") or []),
            )
            self.devices[key] = device
            self._by_did[device.did] = device
            self._bind_homekit_listener(device)
            added.append(device)
            _LOGGER.info(
                "Discovered FP2 '%s' (%s): area=%s, homekit_sensors=%s, effective_mode=%s",
                device.name,
                device.did,
                info.get("area"),
                device.hk_entity_ids,
                self.effective_mode_for(device),
            )

            if emit_signal:
                async_dispatcher_send(self.hass, signal_added(self.entry.entry_id), device)

        if not self.devices:
            _LOGGER.info(
                "No Aqara FP2 devices discovered yet (pair via HomeKit Device or "
                "add FP2 serial numbers in options)"
            )
        return added

    @hass_callback
    def _on_registry_updated(self, event: Event[Any]) -> None:
        if self._stopping or event.data.get("action") not in ("create", "update"):
            return
        self._schedule_rescan()

    @hass_callback
    def _on_entity_registry_updated(self, event: Event[Any]) -> None:
        if self._stopping or event.data.get("action") not in ("create", "update", "remove"):
            return
        entity_id = str(event.data.get("entity_id") or "")
        if not entity_id.startswith("binary_sensor."):
            return
        self._schedule_rescan()

    def _schedule_rescan(self) -> None:
        from homeassistant.helpers.event import async_call_later

        if self._rescan_cancel is not None or self._stopping:
            return

        @hass_callback
        def _fire(_now: datetime) -> None:
            self._rescan_cancel = None
            if not self._stopping:
                self.hass.async_create_task(self._async_rescan())

        self._rescan_cancel = async_call_later(
            self.hass, RESCAN_DELAY_SECONDS, _fire
        )

    async def _async_rescan(self) -> None:
        added = await self._async_discover_and_add(emit_signal=True)
        for device in added:
            await self._async_load_zones_for(device)
            if self._streams_activated:
                self._evaluate_device(device)

    # -------------------------------------------------------- HomeKit binding
    def _bind_homekit_listener(self, device: Fp2CounterDevice) -> None:
        from homeassistant.helpers.event import async_track_state_change_event

        if device.hk_unlisten is not None:
            device.hk_unlisten()
            device.hk_unlisten = None

        self._refresh_homekit_occupancy(device)
        if not device.hk_entity_ids:
            return

        @hass_callback
        def _on_hk_change(_event: Event[Any]) -> None:
            if self._stopping:
                return
            prev = device.hk_occupied
            self._refresh_homekit_occupancy(device)
            if device.hk_occupied != prev:
                _LOGGER.info(
                    "'%s': HomeKit occupancy changed %s -> %s",
                    device.name,
                    prev,
                    device.hk_occupied,
                )
                if self._streams_activated:
                    self._evaluate_device(device)

        device.hk_unlisten = async_track_state_change_event(
            self.hass, device.hk_entity_ids, _on_hk_change
        )

    def _refresh_homekit_occupancy(self, device: Fp2CounterDevice) -> None:
        if not device.hk_entity_ids:
            device.hk_occupied = None
            return
        states = [
            (st.state if (st := self.hass.states.get(eid)) is not None else None)
            for eid in device.hk_entity_ids
        ]
        device.hk_occupied = evaluate_homekit_states(states)

    # ------------------------------------------------------------ zones & auth
    async def _async_check_token(self, *, raise_on_auth: bool = False) -> None:
        try:
            refreshed = await self.async_call_locked(self._cloud.ensure_fresh)
            if refreshed:
                _LOGGER.info("Refreshed Aqara Cloud session token")
        except AqaraAuthError:
            if raise_on_auth:
                raise
            self._handle_auth_error()
        except AqaraError as exc:
            _LOGGER.warning("Aqara token freshness check failed: %s", exc)

    @hass_callback
    def _on_daily_token_check(self, _now: datetime) -> None:
        if not self._stopping:
            self.hass.async_create_task(self._async_check_token())

    @hass_callback
    def _on_periodic_zone_refresh(self, _now: datetime) -> None:
        if not self._stopping:
            self.hass.async_create_task(self.async_refresh_zones())

    async def async_refresh_zones(self, device_key: str | None = None) -> None:
        """Fetch radar zone definitions (including Edge/Boundary) from Aqara Cloud."""
        targets = (
            [self.devices[device_key]]
            if device_key and device_key in self.devices
            else list(self.devices.values())
        )
        for device in targets:
            await self._async_load_zones_for(device)

    async def _async_load_zones_for(self, device: Fp2CounterDevice) -> None:
        try:
            zones = await self.async_call_locked(self._cloud.list_zones, device.did)
        except AqaraAuthError:
            self._handle_auth_error()
            return
        except AqaraError as exc:
            if exc.code in CODES_NOT_ON_ACCOUNT:
                _LOGGER.warning(
                    "%s (%s) is not on the signed-in Aqara account (code %s)",
                    device.name,
                    device.did,
                    exc.code,
                )
                device.stream_state = STREAM_REFUSED
                device.last_error = f"code {exc.code}"
                device.stabilizer.force(None)
                self._notify(device)
                return
            _LOGGER.warning(
                "Could not read zones for %s (%s): %s; Edge grid filtering may be incomplete until next refresh",
                device.name,
                device.did,
                exc,
            )
            return

        device.zone_map = ZoneMap.from_cloud_zones(zones)
        device.zones_loaded = True
        _LOGGER.info(
            "'%s': loaded %d zone(s) (detection=%s, edge_ids=%s, edge_blocks=%d)",
            device.name,
            len(zones),
            list(device.zone_map.detection_zones.values()),
            sorted(device.zone_map.edge_range_ids),
            len(device.zone_map.edge_blocks),
        )
        self._notify(device)

    def _handle_auth_error(self) -> None:
        if self._stopping or self._reauth_started:
            return
        self._reauth_started = True
        for device in self.devices.values():
            self._cancel_device_timers(device)
            device.stream_state = STREAM_NO_SESSION
            device.last_error = "session_expired"
            device.stabilizer.force(None)
            self._notify(device)
        self.entry.async_start_reauth(self.hass)

    # --------------------------------------------------------- switch control
    def set_device_tracking(
        self,
        device: Fp2CounterDevice,
        enabled: bool,
        *,
        evaluate: bool = True,
    ) -> None:
        """Enable or pause live people counting for a single FP2."""
        device.tracking_enabled = bool(enabled)
        _LOGGER.info(
            "'%s': live tracking %s",
            device.name,
            "enabled" if device.tracking_enabled else "paused",
        )
        if evaluate and self._streams_activated:
            self._evaluate_device(device)
        else:
            if not device.tracking_enabled:
                device.stream_state = STATE_PAUSED
                device.stabilizer.force(None)
            self._notify(device)

    def effective_mode_for(self, device: Fp2CounterDevice) -> str:
        """Return effective mode for this device (`hybrid` or `always_on`)."""
        if self.tracking_mode == MODE_HYBRID and device.hk_occupied is not None:
            return MODE_HYBRID
        return MODE_ALWAYS_ON

    # ------------------------------------------------------- stream & counting
    def _evaluate_device(self, device: Fp2CounterDevice) -> None:
        """Reconcile a device's live stream lease, HomeKit state, and timers."""
        if self._stopping:
            return

        if not device.tracking_enabled:
            self._cancel_device_timers(device)
            self._stream.set_wanted(device.did, False)
            device.stream_state = STATE_PAUSED
            device.last_error = None
            device.interference_count = 0
            device.excluded_edge_count = 0
            device.zone_counts = {}
            device.stabilizer.force(None)
            self._notify(device)
            return

        if device.stream_state in (STREAM_NO_SESSION, STREAM_REFUSED):
            return

        effective = self.effective_mode_for(device)

        if effective == MODE_HYBRID:
            if device.hk_occupied is False:
                # Authoritative empty room from local HomeKit: instant 0!
                prev_count = device.people_count
                self._cancel_stabilizer_timer(device)
                device.stabilizer.force(0)
                device.interference_count = 0
                device.excluded_edge_count = 0
                device.zone_counts = {}
                if prev_count != 0:
                    _LOGGER.info(
                        "'%s': people count %s -> 0 (HomeKit room empty)",
                        device.name,
                        prev_count,
                    )

                if device.did in self._stream.wanted:
                    if self.hybrid_idle_delay > 0:
                        self._schedule_idle_release(device)
                    else:
                        self._stream.set_wanted(device.did, False)
                        device.stream_state = STATE_IDLE
                else:
                    device.stream_state = STATE_IDLE
                self._notify(device)
                return

            # Hybrid & HomeKit occupied == True: ensure cloud stream is running.
            self._cancel_idle_timer(device)
            if device.stabilizer.confirmed in (None, 0):
                # Instant 0 -> 1 feedback while cloud stream warms up (~1 s).
                prev_count = device.people_count
                device.stabilizer.force(1)
                _LOGGER.info(
                    "'%s': people count %s -> 1 (HomeKit occupied, opening cloud stream)",
                    device.name,
                    prev_count,
                )
            self._stream.set_wanted(device.did, True)
            self._notify(device)
            return

        # Always-on (24/7) mode (or hybrid fallback when no HomeKit sensor exists).
        self._cancel_idle_timer(device)
        if device.hk_occupied is False and device.stabilizer.confirmed not in (None, 0):
            # Bonus fast-zero when HomeKit clears, while keeping 24/7 stream open.
            prev_count = device.people_count
            self._cancel_stabilizer_timer(device)
            device.stabilizer.force(0)
            device.interference_count = 0
            device.excluded_edge_count = 0
            device.zone_counts = {}
            _LOGGER.info(
                "'%s': people count %s -> 0 (HomeKit cleared in always_on mode)",
                device.name,
                prev_count,
            )
            self._notify(device)

        self._stream.set_wanted(device.did, True)

    def _handle_stream_event(self, did: str, event: dict[str, Any]) -> None:
        device = self._by_did.get(did)
        if device is None or self._stopping:
            return
        if not device.tracking_enabled:
            return

        state = str(event.get("state") or "")
        effective = self.effective_mode_for(device)

        if state == STREAM_LIVE:
            # In hybrid mode during warm cooldown after HomeKit cleared, keep 0.
            if effective == MODE_HYBRID and device.hk_occupied is False:
                _LOGGER.debug(
                    "'%s': ignoring radar frame during hybrid idle cooldown",
                    device.name,
                )
                return

            now = time.monotonic()
            targets = event.get("targets") or []
            frame = count_frame(
                targets,
                device.zone_map,
                exclude_edge=self.exclude_edge,
                exclude_edge_grid=self.exclude_edge_grid,
            )
            prev_stream = device.stream_state
            prev_count = device.people_count
            prev_zones = device.zone_counts
            prev_interference = device.interference_count
            prev_edge = device.excluded_edge_count

            device.stream_state = STREAM_LIVE
            device.last_error = None
            device.interference_count = frame.interference_count
            device.excluded_edge_count = frame.excluded_edge_count
            device.zone_counts = frame.zone_counts
            device.last_push_iso = datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            )

            count_changed = device.stabilizer.observe(frame.people_count, now)
            self._reschedule_stabilizer_timer(device, now)

            if _LOGGER.isEnabledFor(logging.DEBUG):
                target_summary = [
                    {
                        "id": t.target_id,
                        "type": t.target_type,
                        "zone": t.zone_id,
                        "col": t.col,
                        "row": t.row,
                        "block": t.block_id,
                    }
                    for t in targets
                ]
                _LOGGER.debug(
                    "'%s': frame raw=%d confirmed=%s pending=%s edge_filtered=%d interference=%d zones=%s targets=%s",
                    device.name,
                    frame.people_count,
                    device.people_count,
                    device.stabilizer.pending,
                    frame.excluded_edge_count,
                    frame.interference_count,
                    frame.zone_counts,
                    target_summary,
                )

            if count_changed:
                _LOGGER.info(
                    "'%s': people count %s -> %s (raw=%d, edge_filtered=%d, interference=%d, zones=%s)",
                    device.name,
                    prev_count,
                    device.people_count,
                    frame.people_count,
                    frame.excluded_edge_count,
                    frame.interference_count,
                    frame.zone_counts,
                )
            elif prev_stream != STREAM_LIVE:
                _LOGGER.info(
                    "'%s': stream state %s -> %s (people=%s)",
                    device.name,
                    prev_stream,
                    STREAM_LIVE,
                    device.people_count,
                )

            if (
                count_changed
                or prev_stream != STREAM_LIVE
                or prev_zones != frame.zone_counts
                or prev_interference != frame.interference_count
                or prev_edge != frame.excluded_edge_count
            ):
                self._notify(device)
            return

        if state == STREAM_WATCHING:
            prev_stream = device.stream_state
            device.stream_state = STREAM_WATCHING
            device.last_error = None
            if device.stabilizer.confirmed is None:
                device.stabilizer.force(0)
            _LOGGER.info(
                "'%s': stream state %s -> %s (people=%s)",
                device.name,
                prev_stream,
                STREAM_WATCHING,
                device.people_count,
            )
            if not device.zones_loaded and hasattr(self, "hass"):
                self.hass.async_create_task(self._async_load_zones_for(device))
            self._notify(device)
            return

        if state == STREAM_STARTING:
            prev_stream = device.stream_state
            device.stream_state = STREAM_STARTING
            _LOGGER.debug("'%s': stream state %s -> %s", device.name, prev_stream, STREAM_STARTING)
            self._notify(device)
            return

        if state == STREAM_RETRYING:
            prev_stream = device.stream_state
            device.stream_state = STREAM_RETRYING
            device.last_error = str(event.get("reason") or "retrying")
            _LOGGER.warning(
                "'%s': stream state %s -> %s (%s)",
                device.name,
                prev_stream,
                STREAM_RETRYING,
                device.last_error,
            )
            self._notify(device)
            return

        if state == STREAM_REFUSED:
            self._cancel_device_timers(device)
            device.stream_state = STREAM_REFUSED
            device.last_error = f"code {event.get('code')}"
            device.stabilizer.force(None)
            _LOGGER.warning(
                "'%s': live stream refused (%s)", device.name, device.last_error
            )
            self._notify(device)
            return

        if state == STREAM_NO_SESSION:
            self._cancel_device_timers(device)
            device.stream_state = STREAM_NO_SESSION
            device.last_error = "session_expired"
            device.stabilizer.force(None)
            _LOGGER.warning("'%s': live stream stopped (no valid session)", device.name)
            self._notify(device)
            return

        if state == STREAM_STOPPED:
            prev_stream = device.stream_state
            if effective == MODE_HYBRID and device.hk_occupied is False:
                device.stream_state = STATE_IDLE
            else:
                device.stream_state = STREAM_STOPPED
            _LOGGER.info(
                "'%s': stream state %s -> %s",
                device.name,
                prev_stream,
                device.stream_state,
            )
            self._notify(device)

    # ----------------------------------------------------------------- timers
    def _schedule_idle_release(self, device: Fp2CounterDevice) -> None:
        from homeassistant.helpers.event import async_call_later

        if device.idle_timer is not None:
            return

        _LOGGER.debug(
            "'%s': scheduling hybrid idle stream release in %.0fs",
            device.name,
            self.hybrid_idle_delay,
        )

        @hass_callback
        def _release(_now: datetime) -> None:
            device.idle_timer = None
            if self._stopping:
                return
            if (
                device.tracking_enabled
                and self.effective_mode_for(device) == MODE_HYBRID
                and device.hk_occupied is False
            ):
                _LOGGER.info(
                    "'%s': hybrid idle cooldown elapsed; releasing cloud stream",
                    device.name,
                )
                self._stream.set_wanted(device.did, False)
                device.stream_state = STATE_IDLE
                self._notify(device)

        device.idle_timer = async_call_later(
            self.hass, self.hybrid_idle_delay, _release
        )

    def _cancel_idle_timer(self, device: Fp2CounterDevice) -> None:
        if device.idle_timer is not None:
            device.idle_timer()
            device.idle_timer = None

    def _cancel_stabilizer_timer(self, device: Fp2CounterDevice) -> None:
        if device.stabilizer_timer is not None:
            device.stabilizer_timer()
            device.stabilizer_timer = None

    def _cancel_device_timers(self, device: Fp2CounterDevice) -> None:
        self._cancel_idle_timer(device)
        self._cancel_stabilizer_timer(device)

    def _reschedule_stabilizer_timer(
        self, device: Fp2CounterDevice, now: float
    ) -> None:
        from homeassistant.helpers.event import async_call_later

        self._cancel_stabilizer_timer(device)
        deadline = device.stabilizer.next_deadline()
        if deadline is None:
            return
        delay = max(0.05, deadline - now)
        _LOGGER.debug(
            "'%s': next stabilizer/stale timer in %.2fs", device.name, delay
        )

        @hass_callback
        def _tick(_now: datetime) -> None:
            device.stabilizer_timer = None
            if self._stopping or not device.tracking_enabled:
                return
            prev_count = device.people_count
            tick_now = time.monotonic()
            changed = device.stabilizer.check_timers(tick_now)
            if device.stabilizer.confirmed == 0:
                device.interference_count = 0
                device.excluded_edge_count = 0
                device.zone_counts = {}
            self._reschedule_stabilizer_timer(device, tick_now)
            if changed:
                _LOGGER.info(
                    "'%s': people count %s -> %s (silence/debounce timer)",
                    device.name,
                    prev_count,
                    device.people_count,
                )
                self._notify(device)

        device.stabilizer_timer = async_call_later(self.hass, delay, _tick)

    def _notify(self, device: Fp2CounterDevice) -> None:
        from homeassistant.helpers.dispatcher import async_dispatcher_send

        async_dispatcher_send(
            self.hass, signal_changed(self.entry.entry_id, device.key)
        )
