"""Base entity and device registration helpers for Aqara FP2 People Counter."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import Fp2CounterDevice, signal_added, signal_changed

if TYPE_CHECKING:
    from .coordinator import AqaraFp2CounterCoordinator


def fp2_device_info(device: Fp2CounterDevice) -> DeviceInfo:
    """Return DeviceInfo for an FP2 People Counter device."""
    return DeviceInfo(
        identifiers={(DOMAIN, device.did)},
        name=f"{device.name} Counter",
        manufacturer="Aqara",
        model="Presence Sensor FP2",
        serial_number=device.key.upper(),
        suggested_area=device.info.get("area"),
    )


def entity_unique_id(device: Fp2CounterDevice, key: str) -> str:
    """Build a stable unique_id for one entity of an FP2."""
    return f"{DOMAIN}_{device.did.replace('.', '_')}_{key}"


class Fp2CounterEntity(Entity):
    """Base entity attached to one Aqara FP2 device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: AqaraFp2CounterCoordinator,
        device: Fp2CounterDevice,
        key: str,
    ) -> None:
        self._coordinator = coordinator
        self._device = device
        self._attr_unique_id = entity_unique_id(device, key)
        self._attr_device_info = fp2_device_info(device)

    async def async_added_to_hass(self) -> None:
        """Subscribe to dispatcher updates for this FP2."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_changed(self._coordinator.entry.entry_id, self._device.key),
                self._handle_device_update,
            )
        )

    @callback
    def _handle_device_update(self) -> None:
        self.async_write_ha_state()


def async_setup_device_entities(
    coordinator: AqaraFp2CounterCoordinator,
    async_add_entities: Any,
    factory: Callable[[Fp2CounterDevice], list[Entity]],
) -> CALLBACK_TYPE:
    """Create entities for current FP2s and any FP2 discovered dynamically later."""
    added_keys: set[str] = set()

    @callback
    def _add(device: Fp2CounterDevice) -> None:
        if device.key in added_keys:
            return
        added_keys.add(device.key)
        async_add_entities(factory(device))

    remove = async_dispatcher_connect(
        coordinator.hass, signal_added(coordinator.entry.entry_id), _add
    )
    for device in list(coordinator.devices.values()):
        _add(device)
    return remove
