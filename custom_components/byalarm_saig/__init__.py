"""Integrazione Home Assistant per il gateway Vimar By-alarm (SAIG)."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import voluptuous as vol

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PIN, CONF_USERNAME, EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.loader import async_get_integration
from homeassistant.helpers import service

from .api import CLIENT_PROFILE_AUTO, ByAlarmAuthError, ByAlarmClient, ByAlarmConnectionError
from .const import (
    CONF_AREA_IDSF,
    CONF_DEVICE_PASSWORD,
    CONF_DUID,
    CONF_CLIENT_PROFILE,
    CONF_EXTENDED_DIALOG,
    CONF_LIVE_PUSH,
    DEFAULT_LIVE_PUSH,
    CONF_SOURCE_UID,
    CONF_USERUID,
    DEFAULT_PORT,
    DOMAIN,
)
from .coordinator import ByAlarmCoordinator
from .partial_modes import INSERT_MODES
from .ws_observer import WebSocketObserver

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.ALARM_CONTROL_PANEL, Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]

CARD_URL_PATH = "/byalarm_saig/byalarm-card.js"
_CARD_RESOURCE = f"{DOMAIN}_card_resource"


async def _async_register_card(hass: HomeAssistant) -> str:
    """Serve la card Lovelace custom e la registra come risorsa frontend.

    Fatto una sola volta per l'intera istanza (non per ogni config entry),
    cosi' funziona correttamente anche con piu' gateway configurati.
    """
    if _CARD_RESOURCE in hass.data:
        return hass.data[_CARD_RESOURCE]

    www_dir = Path(__file__).parent / "www"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL_PATH, str(www_dir / "byalarm-card.js"), True)]
    )
    # Il file viene servito con cache lunga (31 giorni): appendere la
    # versione dell'integrazione come query string forza i browser a
    # scaricare la nuova card ad ogni aggiornamento invece di continuare a
    # servire una copia in cache obsoleta.
    integration = await async_get_integration(hass, DOMAIN)
    # Branch builds can change the card without changing the manifest version.
    card_bytes = await hass.async_add_executor_job((www_dir / "byalarm-card.js").read_bytes)
    revision = hashlib.sha256(card_bytes).hexdigest()[:12]
    resource_url = f"{CARD_URL_PATH}?v={integration.version}&rev={revision}"

    # Durante l'avvio di Home Assistant lo storage delle risorse Lovelace
    # potrebbe non essere ancora completamente caricato quando questa
    # funzione gira (dipendenza dichiarata su "lovelace", ma il caricamento
    # dei dati persistiti puo' completarsi dopo il semplice async_setup del
    # componente): se HA e' ancora in fase di avvio, rimandiamo a dopo
    # l'evento "started", quando tutti i componenti hanno finito. In caso
    # di reload della sola integrazione (HA gia' avviato) eseguiamo subito.
    if hass.is_running:
        await _async_ensure_lovelace_resource(hass, resource_url)
    else:

        async def _on_started(_event: Event) -> None:
            await _async_ensure_lovelace_resource(hass, resource_url)

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)

    hass.data[_CARD_RESOURCE] = resource_url
    return resource_url


async def _async_ensure_lovelace_resource(hass: HomeAssistant, resource_url: str) -> None:
    """Crea o aggiorna la risorsa Lovelace persistente per la card.

    Inizialmente si usava add_extra_js_url (stato solo in-memory, ricreato
    ad ogni riavvio): risultato inaffidabile su alcuni client - in
    particolare l'app companion Android non vedeva sempre la card
    ("Custom element doesn't exist"), pur funzionando su browser desktop.
    Le risorse Lovelace persistenti (stesso meccanismo usato da HACS per
    le sue card, vedi Impostazioni -> Dashboard -> Risorse) vengono invece
    rilette da ogni client ad ogni connessione, in modo uniforme.
    """
    lovelace = hass.data.get("lovelace")
    resources = getattr(lovelace, "resources", None)
    if resources is None:
        _LOGGER.warning(
            "Impossibile registrare la risorsa Lovelace della card: "
            "hass.data['lovelace'].resources non disponibile"
        )
        return

    try:
        existing = next(
            (item for item in resources.async_items() if item["url"].startswith(CARD_URL_PATH)),
            None,
        )
        if existing is None:
            await resources.async_create_item({"res_type": "module", "url": resource_url})
        elif existing["url"] != resource_url:
            await resources.async_update_item(existing["id"], {"url": resource_url})
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Impossibile aggiornare la risorsa Lovelace della card: %s", err)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    service.async_register_platform_entity_service(
        hass, DOMAIN, "reset_alarm_memory", entity_domain=Platform.ALARM_CONTROL_PANEL,
        schema={}, func="async_reset_alarm_memory",
    )
    service.async_register_platform_entity_service(
        hass, DOMAIN, "arm_immediate", entity_domain=Platform.ALARM_CONTROL_PANEL,
        schema={vol.Required("mode"): vol.In(INSERT_MODES)}, func="async_arm_immediate",
    )
    service.async_register_platform_entity_service(
        hass, DOMAIN, "arm_with_exclusions", entity_domain=Platform.ALARM_CONTROL_PANEL,
        schema={vol.Required("mode"): vol.In(INSERT_MODES), vol.Required("immediate"): bool,
                vol.Required("confirmation"): str}, func="async_arm_with_exclusions",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Configura l'integrazione a partire da una config entry."""
    resource_url = await _async_register_card(hass)
    if entry.options.get(CONF_EXTENDED_DIALOG):
        # Device settings can be the first page loaded, before Lovelace runs.
        try:
            from homeassistant.components.frontend import add_extra_js_url

            add_extra_js_url(hass, resource_url)
        except (ImportError, AttributeError) as err:
            _LOGGER.warning("Extended dialog available only through Lovelace: %s", err)

    data = entry.data

    client = ByAlarmClient(
        host=data[CONF_HOST],
        username=data[CONF_USERNAME],
        useruid=data[CONF_USERUID],
        duid=data[CONF_DUID],
        device_password=data[CONF_DEVICE_PASSWORD],
        source_uid=data[CONF_SOURCE_UID],
        pin=data[CONF_PIN],
        push_enabled=entry.options.get(CONF_LIVE_PUSH, DEFAULT_LIVE_PUSH),
        port=DEFAULT_PORT,
        # entries created before this option existed fall back to "auto",
        # which tries the installer values first exactly as before
        client_profile=data.get(CONF_CLIENT_PROFILE, CLIENT_PROFILE_AUTO),
    )

    observer = WebSocketObserver(client)
    try:
        await client.connect()
    except ByAlarmAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except ByAlarmConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err

    # da qui in poi il client e' connesso: se il setup fallisce (es. primo
    # refresh -> ConfigEntryNotReady) va chiuso, altrimenti socket e task
    # restano vivi e ogni retry ne accumula un altro set.
    try:
        coordinator = ByAlarmCoordinator(hass, entry, client, data[CONF_AREA_IDSF], observer)
        await coordinator.async_config_entry_first_refresh()
        if coordinator.saig2:
            from homeassistant.helpers.storage import Store
            from .zone_profiles import ZoneProfiles

            initial = coordinator.data
            store = Store(hass, 1, f"{DOMAIN}.profiles.{entry.entry_id}")
            try:
                saved = await store.async_load()
            except Exception:
                _LOGGER.warning("Unable to load zone profiles, learning from new snapshots")
                saved = None
            coordinator.profiles = ZoneProfiles(store, saved)
            coordinator.profiles.observe(
                coordinator.data, mixed=coordinator._mixed_snapshot or coordinator.data is not initial
            )

        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        client.on_disconnect = coordinator.schedule_recovery
        if not client.connected:
            coordinator.schedule_recovery()
    except BaseException:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        await client.disconnect()
        raise

    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove local observations when the user deletes the integration."""
    from homeassistant.helpers.storage import Store

    await Store(hass, 1, f"{DOMAIN}.profiles.{entry.entry_id}").async_remove()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Scarica l'integrazione."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: ByAlarmCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_stop_gateway()
    return unload_ok
