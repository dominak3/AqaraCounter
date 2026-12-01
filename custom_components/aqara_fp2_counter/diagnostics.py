"""Redacted diagnostics for Aqara FP2 People Counter."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_ACCOUNT, CONF_APP_IDENTITIES, CONF_DEVICES, CONF_EXCLUDE

if TYPE_CHECKING:
    from . import AqaraFp2CounterConfigEntry

TO_REDACT = {
    CONF_ACCOUNT,
    CONF_APP_IDENTITIES,
    CONF_DEVICES,
    CONF_EXCLUDE,
    "token",
    "user_id",
    "phone_id",
    "appid",
    "appkey",
    "did",
    "serial",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AqaraFp2CounterConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostic state for troubleshooting."""
    coordinator = entry.runtime_data
    devices_info = []
    for idx, device in enumerate(coordinator.devices.values(), start=1):
        devices_info.append(
            {
                "index": idx,
                "tracking_enabled": device.tracking_enabled,
                "effective_mode": coordinator.effective_mode_for(device),
                "stream_state": device.stream_state,
                "people_count": device.people_count,
                "raw_count": device.stabilizer.raw,
                "interference_count": device.interference_count,
                "excluded_edge_count": device.excluded_edge_count,
                "zones_loaded": device.zones_loaded,
                "detection_zone_count": len(device.zone_map.detection_zones),
                "edge_range_ids": sorted(device.zone_map.edge_range_ids),
                "edge_block_count": len(device.zone_map.edge_blocks),
                "homekit_sensor_count": len(device.hk_entity_ids),
                "homekit_occupied": device.hk_occupied,
                "last_push": device.last_push_iso,
                "last_error": device.last_error,
            }
        )

    return async_redact_data(
        {
            "entry": {
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            "coordinator": {
                "tracking_mode": coordinator.tracking_mode,
                "debounce_seconds": coordinator.debounce_seconds,
                "stale_timeout": coordinator.stale_timeout,
                "exclude_edge": coordinator.exclude_edge,
                "exclude_edge_grid": coordinator.exclude_edge_grid,
                "hybrid_idle_delay": coordinator.hybrid_idle_delay,
                "device_count": len(coordinator.devices),
                "active_stream_count": len(coordinator._stream.wanted),
            },
            "devices": devices_info,
        },
        TO_REDACT,
    )
