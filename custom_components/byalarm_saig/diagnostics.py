"""Home Assistant diagnostics for WebSocket observation and live updates."""
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import AREA_STATE_MEMORY, ZONE_ALARM_MEMORY, parse_gateway_bool
from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    """Export sanitized summaries without configuration or raw messages."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None:
        return {"websocket": None}
    report = {"websocket": coordinator.ws_observer.report()}
    status = getattr(coordinator, "data", None)
    if status and status.saig2:
        active, memory = status.system_anomalies()
        report["system_anomalies"] = {"active": len(active), "memory": len(memory)}
        report["arming_options"] = {
            "last_update_success": coordinator.last_update_success,
            "recent_attempts": [dict(item) for item in getattr(coordinator, "arming_attempts", ())],
            "area_modes": [
                {
                    mode: {
                        key: parse_gateway_bool(descriptor.get(key))
                        for key in ("specialAllowed", "forcedAllowed", "inhibitZonesAllowed")
                    }
                    for mode, descriptor in area.insert_modes.items()
                    if mode in ("Dis", "Tot", "ParA", "ParB", "ParC", "ParD")
                }
                for area in status.areas
            ],
            "zone_inclusion_enable": dict(status.inclusion_flags),
            "open_zones": sum(bool(z.opened) for z in status.zones),
            "excluded_zones": sum(bool(z.excluded) for z in status.zones),
        }
        report["alarm_memory"] = {
            "last_update_success": coordinator.last_update_success,
            "last_reset_request": coordinator.ws_observer.client.last_memory_reset,
            "areas_with_logical_id": sum(a.logical_area_id is not None for a in status.areas),
            "areas_with_memory": sum(AREA_STATE_MEMORY in a.area_states for a in status.areas),
            "zones_with_memory": sum(z.alarm_info == ZONE_ALARM_MEMORY for z in status.zones),
            "areas_with_last_alarm": sum(bool(a.zone_alarms) for a in status.areas),
            "reset_all_enabled": status.memory_reset_all_enabled,
        }
    return report
