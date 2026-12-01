"""Live tracking switch platform for Aqara FP2 People Counter."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .entity import Fp2CounterEntity, async_setup_device_entities

if TYPE_CHECKING:
    from . import AqaraFp2CounterConfigEntry
    from .coordinator import AqaraFp2CounterCoordinator, Fp2CounterDevice

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AqaraFp2CounterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the live tracking toggle switch for every discovered FP2."""
    coordinator = entry.runtime_data
    entry.async_on_unload(
        async_setup_device_entities(
            coordinator,
            async_add_entities,
            lambda device: [TrackingSwitch(coordinator, device)],
        )
    )


class TrackingSwitch(Fp2CounterEntity, SwitchEntity, RestoreEntity):
    """Enable or pause live cloud people counting for one Aqara FP2."""

    _attr_translation_key = "live_tracking"

    def __init__(
        self,
        coordinator: AqaraFp2CounterCoordinator,
        device: Fp2CounterDevice,
    ) -> None:
        super().__init__(coordinator, device, "live_tracking")

    async def async_added_to_hass(self) -> None:
        """Restore previous ON/OFF preference across Home Assistant restarts."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state == STATE_OFF:
            self._coordinator.set_device_tracking(
                self._device, False, evaluate=False
            )

    @property
    def is_on(self) -> bool:
        """True when live people counting is enabled for this FP2."""
        return self._device.tracking_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable live people counting for this FP2."""
        self._coordinator.set_device_tracking(self._device, True, evaluate=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Pause live people counting and stop cloud stream/heartbeats for this FP2."""
        self._coordinator.set_device_tracking(self._device, False, evaluate=True)
