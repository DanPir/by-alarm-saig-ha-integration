"""Config flow per l'integrazione Vimar By-alarm (SAIG)."""
from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PIN, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import (
    CLIENT_PROFILE_AUTO,
    CLIENT_PROFILE_INSTALLER,
    CLIENT_PROFILE_USER,
    ByAlarmAuthError,
    ByAlarmClient,
    ByAlarmConnectionError,
)
from .const import (
    CONF_AREA_IDSF,
    CONF_CLIENT_PROFILE,
    CONF_DEVICE_PASSWORD,
    CONF_DUID,
    CONF_LIVE_PUSH,
    CONF_EXIT_SECONDS,
    CONF_EXTENDED_DIALOG,
    DEFAULT_LIVE_PUSH,
    CONF_SOURCE_UID,
    CONF_USERUID,
    DEFAULT_PORT,
    DOMAIN,
)

from .partial_modes import CONF_PARTIAL_MODES, DEFAULT_MODES, assign_modes, available_partials

_LOGGER = logging.getLogger(__name__)

# Account type for the attach clientinfo: "auto" tries the installer values
# and falls back to the user (View app) values if the gateway rejects them.
CLIENT_PROFILE_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=[CLIENT_PROFILE_AUTO, CLIENT_PROFILE_INSTALLER, CLIENT_PROFILE_USER],
        translation_key=CONF_CLIENT_PROFILE,
        mode=SelectSelectorMode.DROPDOWN,
    )
)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_USERUID): str,
        vol.Required(CONF_DUID): str,
        vol.Required(CONF_DEVICE_PASSWORD): str,
        vol.Required(CONF_PIN): str,
        vol.Required(CONF_CLIENT_PROFILE, default=CLIENT_PROFILE_AUTO): CLIENT_PROFILE_SELECTOR,
    }
)


async def _validate_and_discover(data: dict[str, Any]) -> dict[str, Any]:
    """Si collega davvero al gateway per validare le credenziali e trova l'area."""
    source_uid = str(uuid.uuid4())
    client = ByAlarmClient(
        host=data[CONF_HOST],
        username=data[CONF_USERNAME],
        useruid=data[CONF_USERUID],
        duid=data[CONF_DUID],
        device_password=data[CONF_DEVICE_PASSWORD],
        source_uid=source_uid,
        pin=data[CONF_PIN],
        port=DEFAULT_PORT,
        client_profile=data.get(CONF_CLIENT_PROFILE, CLIENT_PROFILE_AUTO),
    )
    try:
        await client.connect()
        status = await client.async_get_status()
    finally:
        await client.disconnect()

    if not status.areas:
        raise ByAlarmNoAreaError

    return {
        "source_uid": source_uid,
        "area_idsf": status.areas[0].idsf,
        "area_name": status.areas[0].name,
        # profile the attach actually used: saved so runtime reconnections
        # skip the rejected installer attempt that "auto" would repeat
        "client_profile": client.client_profile_used,
    }


class ByAlarmNoAreaError(Exception):
    """Nessuna area trovata sul gateway."""


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow per Vimar By-alarm."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> ByAlarmOptionsFlow:
        return ByAlarmOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                discovered = await _validate_and_discover(user_input)
            except ByAlarmAuthError:
                errors["base"] = "invalid_auth"
            except ByAlarmNoAreaError:
                errors["base"] = "no_area"
            except ByAlarmConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Errore imprevisto durante la validazione")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(user_input[CONF_DUID])
                # stesso gateway (DUID) gia' configurato: aggiorna l'indirizzo e ricarica
                self._abort_if_unique_id_configured(updates={CONF_HOST: user_input[CONF_HOST]})

                entry_data = {
                    **user_input,
                    CONF_SOURCE_UID: discovered["source_uid"],
                    CONF_AREA_IDSF: discovered["area_idsf"],
                    CONF_CLIENT_PROFILE: discovered["client_profile"],
                }
                return self.async_create_entry(
                    title=f"By-alarm {discovered['area_name'] or user_input[CONF_HOST]}",
                    data=entry_data,
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_SCHEMA, errors=errors
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        """Avviato da ConfigEntryAuthFailed quando il gateway rifiuta il login."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Chiede di nuovo le credenziali, le ri-valida e aggiorna la config entry."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        assert entry is not None
        errors: dict[str, str] = {}

        if user_input is not None:
            candidate = {**entry.data, **user_input}
            try:
                discovered = await _validate_and_discover(candidate)
            except ByAlarmAuthError:
                errors["base"] = "invalid_auth"
            except ByAlarmNoAreaError:
                errors["base"] = "no_area"
            except ByAlarmConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Errore imprevisto durante la ri-autenticazione")
                errors["base"] = "unknown"
            else:
                # source_uid e area_idsf restano quelli originali: il test di
                # validazione ne genera di nuovi solo per la prova di login.
                # Una entry il cui setup e' fallito con ConfigEntryAuthFailed
                # non ha listener di update: il reload va fatto esplicitamente.
                candidate[CONF_CLIENT_PROFILE] = discovered["client_profile"]
                return self.async_update_reload_and_abort(
                    entry, data=candidate, reason="reauth_successful"
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME, default=entry.data[CONF_USERNAME]): str,
                vol.Required(CONF_USERUID, default=entry.data[CONF_USERUID]): str,
                vol.Required(CONF_DEVICE_PASSWORD): str,
                vol.Required(CONF_PIN): str,
                vol.Required(
                    CONF_CLIENT_PROFILE,
                    default=entry.data.get(CONF_CLIENT_PROFILE, CLIENT_PROFILE_AUTO),
                ): CLIENT_PROFILE_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={"host": entry.data[CONF_HOST]},
        )


class ByAlarmOptionsFlow(config_entries.OptionsFlowWithReload):
    """Configure real-time updates (all gateways) and SAIG2 native partial modes."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        entry = self.config_entry
        coordinator = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
        if coordinator is None or not coordinator.last_update_success:
            return self.async_abort(reason="unavailable")
        if not coordinator.data:
            return self.async_abort(reason="unavailable")
        partials = available_partials(coordinator.data)  # vuoto sulla SAIG originale: solo il push

        current = entry.options.get(CONF_PARTIAL_MODES, DEFAULT_MODES)
        errors = {}
        if user_input is not None:
            if set(user_input) - {CONF_EXIT_SECONDS, CONF_EXTENDED_DIALOG} != {*partials, CONF_LIVE_PUSH}:
                return self.async_abort(reason="modes_changed")
            seconds = user_input.get(CONF_EXIT_SECONDS, entry.options.get(CONF_EXIT_SECONDS, 0))
            if type(seconds) is not int or seconds < 0:
                errors[CONF_EXIT_SECONDS] = "invalid_seconds"
            try:
                mapping = assign_modes(current, {key: user_input[key] for key in partials})
            except ValueError:
                errors["base"] = "invalid_modes"
            if not errors:
                options = dict(entry.options)
                options[CONF_EXIT_SECONDS] = seconds
                options[CONF_EXTENDED_DIALOG] = user_input.get(
                    CONF_EXTENDED_DIALOG, entry.options.get(CONF_EXTENDED_DIALOG, False)
                )
                options[CONF_PARTIAL_MODES] = mapping
                options[CONF_LIVE_PUSH] = user_input[CONF_LIVE_PUSH]
                return self.async_create_entry(title="", data=options)

        choices = {
            "armed_night": "Night",
            "armed_home": "Home",
            "armed_vacation": "Vacation",
            "armed_custom_bypass": "Custom bypass",
        }
        values = user_input or current
        enabled = (user_input or entry.options).get(CONF_LIVE_PUSH, DEFAULT_LIVE_PUSH)
        fields = {vol.Required(key, default=values[key]): vol.In(choices) for key in partials}
        fields[vol.Required(CONF_LIVE_PUSH, default=enabled)] = bool
        if coordinator.data.saig2:  # conto alla rovescia e pannello esteso: solo By-alarm Plus
            seconds = (user_input or entry.options).get(CONF_EXIT_SECONDS, 0)
            fields[vol.Required(CONF_EXIT_SECONDS, default=seconds)] = int
            extended = (user_input or entry.options).get(CONF_EXTENDED_DIALOG, False)
            fields[vol.Required(CONF_EXTENDED_DIALOG, default=extended)] = bool
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(fields),
            errors=errors,
        )
