"""Diagnostic sensors for By-alarm Plus mobile communicators."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_DUID, DOMAIN
from .coordinator import ByAlarmCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Discover communicator batteries from the initial full status read."""
    coordinator: ByAlarmCoordinator = hass.data[DOMAIN][entry.entry_id]
    status = coordinator.data
    if status is None or not status.saig2:
        return
    async_add_entities(
        CommunicatorBatterySensor(coordinator, entry.data[CONF_DUID], idsf)
        for idsf in status.communicator_batteries
    )


class CommunicatorBatterySensor(CoordinatorEntity[ByAlarmCoordinator], SensorEntity):
    """Report the communicator battery independently of panel battery faults."""

    _attr_has_entity_name = True
    _attr_translation_key = "gsm_battery"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: ByAlarmCoordinator, duid: str, idsf: int) -> None:
        super().__init__(coordinator)
        self._idsf = idsf
        self._attr_unique_id = f"{duid}_communicator_{idsf}_battery"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, duid)})

    @property
    def native_value(self) -> int | None:
        status = self.coordinator.data
        return status.communicator_batteries.get(self._idsf) if status else None
