"""People count sensor platform for Aqara FP2 People Counter."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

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
    """Set up the whole-room people count sensor for every discovered FP2."""
    coordinator = entry.runtime_data
    entry.async_on_unload(
        async_setup_device_entities(
            coordinator,
            async_add_entities,
            lambda device: [PeopleCountSensor(coordinator, device)],
        )
    )


class PeopleCountSensor(Fp2CounterEntity, SensorEntity):
    """Live count of people inside the entire room tracked by an Aqara FP2."""

    _attr_translation_key = "people_count"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    # Exclude rapidly changing / diagnostic details from the HA recorder DB.
    _unrecorded_attributes = frozenset(
        {
            "did",
            "tracking_mode",
            "effective_mode",
            "stream_state",
            "raw_count",
            "interference_count",
            "excluded_edge_count",
            "zones",
            "zones_loaded",
            "homekit_occupied",
            "homekit_entities",
            "last_push",
            "last_error",
        }
    )

    def __init__(
        self,
        coordinator: AqaraFp2CounterCoordinator,
        device: Fp2CounterDevice,
    ) -> None:
        super().__init__(coordinator, device, "people_count")

    @property
    def available(self) -> bool:
        """Unavailable only when Aqara auth is invalid or device is refused."""
        return self._device.available

    @property
    def native_value(self) -> int | None:
        """Current debounced number of people inside the room."""
        return self._device.people_count

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Diagnostic breakdown (unrecorded in HA history)."""
        dev = self._device
        return {
            "did": dev.did,
            "tracking_mode": self._coordinator.tracking_mode,
            "effective_mode": self._coordinator.effective_mode_for(dev),
            "stream_state": dev.stream_state,
            "raw_count": dev.stabilizer.raw,
            "interference_count": dev.interference_count,
            "excluded_edge_count": dev.excluded_edge_count,
            "zones": dict(dev.zone_counts),
            "zones_loaded": dev.zones_loaded,
            "homekit_occupied": dev.hk_occupied,
            "homekit_entities": list(dev.hk_entity_ids),
            "last_push": dev.last_push_iso,
            "last_error": dev.last_error,
        }
