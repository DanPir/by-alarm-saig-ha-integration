"""Home Assistant diagnostics for WebSocket observation and live updates."""
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import AREA_STATE_MEMORY, ZONE_ALARM_MEMORY
from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    """Export sanitized summaries without configuration or raw messages."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None:
        return {"websocket": None}
    report = {"websocket": coordinator.ws_observer.report()}
    status = getattr(coordinator, "data", None)
    if status and status.saig2:
        report["alarm_memory"] = {
            "last_update_success": coordinator.last_update_success,
            "last_reset_request": coordinator.ws_observer.client.last_memory_reset,
            "command_metadata": status.command_metadata,
            "areas_with_logical_id": sum(a.logical_area_id is not None for a in status.areas),
            "areas_with_memory": sum(AREA_STATE_MEMORY in a.area_states for a in status.areas),
            "zones_with_memory": sum(z.alarm_info == ZONE_ALARM_MEMORY for z in status.zones),
            "areas_with_last_alarm": sum(bool(a.zone_alarms) for a in status.areas),
            "reset_all_descriptors": status.memory_reset_descriptors,
            "reset_enable_samples": coordinator.ws_observer.reset_samples(),
        }
    return report
