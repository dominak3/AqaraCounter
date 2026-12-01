"""Aqara FP2 People Counter integration for Home Assistant."""

from __future__ import annotations

import logging
import os
from typing import TypeAlias

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import config_validation as cv, device_registry as dr
import voluptuous as vol

from .aqara_cloud import AqaraAuthError
from .auth import has_session, session_on_old_server, sign_out
from .const import DOMAIN, SERVICE_REFRESH_ZONES, STATE_DIR
from .coordinator import AqaraFp2CounterCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.SWITCH]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

AqaraFp2CounterConfigEntry: TypeAlias = ConfigEntry[AqaraFp2CounterCoordinator]

_REFRESH_ZONES_SCHEMA = vol.Schema(
    {vol.Optional("device_serial"): cv.string}
)


async def async_setup_entry(
    hass: HomeAssistant, entry: AqaraFp2CounterConfigEntry
) -> bool:
    """Set up Aqara FP2 People Counter from a config entry."""
    state_dir = hass.config.path(STATE_DIR)
    await hass.async_add_executor_job(_ensure_state_dir, state_dir)

    if not await hass.async_add_executor_job(has_session, state_dir):
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="no_session"
        )
    if await hass.async_add_executor_job(session_on_old_server, state_dir):
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="region_moved"
        )

    coordinator = AqaraFp2CounterCoordinator(hass, entry, state_dir)
    entry.runtime_data = coordinator
    _LOGGER.info(
        "Setting up Aqara FP2 People Counter (mode=%s, debounce=%.1fs, stale=%.1fs, exclude_edge=%s, exclude_edge_grid=%s)",
        coordinator.tracking_mode,
        coordinator.debounce_seconds,
        coordinator.stale_timeout,
        coordinator.exclude_edge,
        coordinator.exclude_edge_grid,
    )

    try:
        await coordinator.async_start()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        # Activate streams AFTER platforms load so TrackingSwitch restores OFF state first.
        coordinator.activate_streams()
        _LOGGER.info(
            "Aqara FP2 People Counter ready (%d FP2 device(s))",
            len(coordinator.devices),
        )
    except AqaraAuthError as exc:
        _LOGGER.warning("Aqara session invalid during setup; starting reauth")
        await coordinator.async_stop()
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="no_session"
        ) from exc
    except BaseException:
        await coordinator.async_stop()
        raise

    if not hass.services.has_service(DOMAIN, SERVICE_REFRESH_ZONES):
        async def _handle_refresh_zones(call: ServiceCall) -> None:
            serial = str(call.data.get("device_serial") or "").strip().lower() or None
            _LOGGER.info("Service %s called (device_serial=%s)", SERVICE_REFRESH_ZONES, serial or "all")
            for cfg_entry in hass.config_entries.async_entries(DOMAIN):
                if cfg_entry.state is ConfigEntryState.LOADED:
                    await cfg_entry.runtime_data.async_refresh_zones(device_key=serial)

        hass.services.async_register(
            DOMAIN,
            SERVICE_REFRESH_ZONES,
            _handle_refresh_zones,
            schema=_REFRESH_ZONES_SCHEMA,
        )

    async def _async_stop(_event: Event) -> None:
        await coordinator.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: AqaraFp2CounterConfigEntry
) -> bool:
    """Unload entities and stop cloud streams cleanly."""
    _LOGGER.info("Unloading Aqara FP2 People Counter")
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_stop()

    remaining = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.entry_id != entry.entry_id and e.state is ConfigEntryState.LOADED
    ]
    if not remaining and hass.services.has_service(DOMAIN, SERVICE_REFRESH_ZONES):
        hass.services.async_remove(DOMAIN, SERVICE_REFRESH_ZONES)
    return True


async def async_remove_entry(
    hass: HomeAssistant, entry: AqaraFp2CounterConfigEntry
) -> None:
    """Forget the Aqara session token when the integration is deleted."""
    try:
        await hass.async_add_executor_job(sign_out, hass.config.path(STATE_DIR))
    except (OSError, ValueError) as exc:
        _LOGGER.warning("Could not clear Aqara session on removal: %s", exc)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    entry: AqaraFp2CounterConfigEntry,
    device: dr.DeviceEntry,
) -> bool:
    """Allow deleting devices no longer served by this integration."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None or entry.state is not ConfigEntryState.LOADED:
        return False
    served = {d.did for d in coordinator.devices.values()}
    ids = {ident for domain, ident in device.identifiers if domain == DOMAIN}
    return bool(ids) and not (ids & served)


async def _async_options_updated(
    hass: HomeAssistant, entry: AqaraFp2CounterConfigEntry
) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _ensure_state_dir(state_dir: str) -> None:
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(state_dir, 0o700)
    except OSError:
        pass
