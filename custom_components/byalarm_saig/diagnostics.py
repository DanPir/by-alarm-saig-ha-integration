"""Home Assistant diagnostics for passive WebSocket observation."""
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    """Only export the observer summary, never config entry data or raw messages."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None:
        return {"websocket": None}
    return {"websocket": coordinator.ws_observer.report()}
