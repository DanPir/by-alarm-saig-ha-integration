"""Native device controls for By-alarm Plus."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity_registry import async_get as async_get_registry
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_DUID, DOMAIN
from .coordinator import ByAlarmCoordinator
from .memory_reset import reset_blocker


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: ByAlarmCoordinator = hass.data[DOMAIN][entry.entry_id]
    status = coordinator.data
    if status and status.saig2 and len(status.areas) == 1:
        async_add_entities([ResetAlarmMemoryButton(coordinator, entry.data[CONF_DUID], status.areas[0].idsf)])


class ResetAlarmMemoryButton(CoordinatorEntity[ByAlarmCoordinator], ButtonEntity):
    """Delegate to the panel so all callers share its lock and final checks."""

    _attr_has_entity_name = True
    _attr_translation_key = "reset_alarm_memory"
    _attr_icon = "mdi:alarm-light-off"

    def __init__(self, coordinator: ByAlarmCoordinator, duid: str, area_idsf: int) -> None:
        super().__init__(coordinator)
        self._area_idsf = area_idsf
        self._panel_uid = f"{duid}_area_{area_idsf}"
        self._attr_unique_id = f"{self._panel_uid}_reset_alarm_memory"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, duid)})

    @property
    def available(self) -> bool:
        return super().available and reset_blocker(self.coordinator, self._area_idsf) is None

    async def async_press(self) -> None:
        panel_id = async_get_registry(self.hass).async_get_entity_id(
            "alarm_control_panel", DOMAIN, self._panel_uid
        )
        if not self.available or not panel_id or not self.hass.states.get(panel_id):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="reset_unavailable")
        await self.hass.services.async_call(
            DOMAIN, "reset_alarm_memory", {"entity_id": panel_id}, blocking=True, context=self._context
        )
