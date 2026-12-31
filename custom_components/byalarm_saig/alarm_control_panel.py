"""Alarm panels with per-area permissions and configurable SAIG2 partials."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import (
    AREA_STATE_MEMORY, ZONE_ALARM_MEMORY, AreaStatus, ByAlarmConnectionError,
    ByAlarmError, parse_gateway_bool,
)
from .const import CONF_DUID, CONF_EXIT_SECONDS, CONF_EXTENDED_DIALOG, CONFIRM_TIMEOUT, DOMAIN
from .coordinator import ByAlarmCoordinator
from .memory_reset import has_reset_status, reset_blocker
from .partial_modes import CONF_PARTIAL_MODES, DEFAULT_MODES, INSERT_MODES

_PARTIAL_FEATURES = {
    "armed_night": AlarmControlPanelEntityFeature.ARM_NIGHT,
    "armed_home": AlarmControlPanelEntityFeature.ARM_HOME,
    "armed_vacation": AlarmControlPanelEntityFeature.ARM_VACATION,
    "armed_custom_bypass": AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS,
}

_LOGGER = logging.getLogger(__name__)

# stato SAI ("Dis"/"Tot"/"Int"/"Par") -> stato Home Assistant
_STATE_MAP = {
    "Dis": AlarmControlPanelState.DISARMED,
    "Tot": AlarmControlPanelState.ARMED_AWAY,
    "Int": AlarmControlPanelState.ARMED_HOME,
    "Par": AlarmControlPanelState.ARMED_NIGHT,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Crea un'entita alarm_control_panel per ogni area del gateway."""
    coordinator: ByAlarmCoordinator = hass.data[DOMAIN][entry.entry_id]
    status = coordinator.data
    areas = status.areas if status and status.areas else []
    if areas:
        entities = [ByAlarmPanel(coordinator, entry, a.idsf, a.name, multi=len(areas) > 1) for a in areas]
    else:
        entities = [ByAlarmPanel(coordinator, entry, coordinator.area_idsf, None, multi=False)]
    async_add_entities(entities)


class ByAlarmPanel(CoordinatorEntity[ByAlarmCoordinator], AlarmControlPanelEntity):
    """Rappresenta un'area antifurto del gateway By-alarm."""

    _attr_has_entity_name = True
    _attr_translation_key = "vimar_alarm"
    _attr_code_arm_required = False  # il PIN e' gia' configurato nell'integrazione

    def __init__(
        self,
        coordinator: ByAlarmCoordinator,
        entry: ConfigEntry,
        area_idsf: int,
        area_name: str | None,
        multi: bool,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._partials = entry.options.get(CONF_PARTIAL_MODES, DEFAULT_MODES)
        self._area_idsf = area_idsf
        self._multi = multi
        self._resetting = False
        self._unknown_inserts: set[str] = set()
        self._exit_seconds = entry.options.get(CONF_EXIT_SECONDS, 0)
        self._exit_end: float | None = None
        self._arm_requested: float | None = None
        self._exit_session = getattr(getattr(coordinator, "client", None), "ws_sessions", None)
        area = self._area()
        self._exit_active = bool(area and area.exit_time)
        self._last_insert = area.insert if area else None
        # comando appena mandato: (stato atteso "Dis"/"Tot"/..., scadenza) finche' la centrale non conferma
        self._attempt = None
        self._observed_open = None
        self._pending: tuple[str, float] | None = None
        duid = entry.data[CONF_DUID]
        self._attr_unique_id = f"{duid}_area_{area_idsf}"
        # con una sola area il nome resta quello del dispositivo (come l'originale)
        self._attr_name = area_name if multi and area_name else None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, duid)},
            name=entry.title,
            manufacturer="Vimar",
            model="By-alarm (SAIG)",
        )

    def _saig2_modes(self) -> dict | None:
        """By-alarm Plus: modi ammessi per quest'area (None sulla SAIG originale)."""
        status = self.coordinator.data
        if not (status and status.saig2):
            return None
        area = self._area()
        return area.insert_modes if area else {}

    @property
    def supported_features(self) -> AlarmControlPanelEntityFeature:
        modes = self._saig2_modes()
        if modes is not None:
            features = AlarmControlPanelEntityFeature(0)
            if "Tot" in modes:
                features |= AlarmControlPanelEntityFeature.ARM_AWAY
            for partial, state in self._partials.items():
                if partial in modes:
                    features |= _PARTIAL_FEATURES[state]
            return features
        return (
            AlarmControlPanelEntityFeature.ARM_HOME
            | AlarmControlPanelEntityFeature.ARM_AWAY
            | AlarmControlPanelEntityFeature.ARM_NIGHT
        )

    def _area(self) -> AreaStatus | None:
        status = self.coordinator.data
        if status is None or not status.areas:
            return None
        return next((a for a in status.areas if a.idsf == self._area_idsf), None if self._multi else status.areas[0])

    @property
    def available(self) -> bool:
        return super().available and self._area() is not None

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        area = self._area()
        if area is None:
            return None
        status = self.coordinator.data
        # stato di allarme: per area (sulla Plus da SFE_State_AreaStatus); con una sola area vale anche quello generale
        if area.alarm or (not self._multi and status.area_alarm):
            return AlarmControlPanelState.TRIGGERED
        if self._pending:
            return AlarmControlPanelState.DISARMING if self._pending[0] == "Dis" else AlarmControlPanelState.ARMING
        if area.exit_time and area.insert != "Dis":  # By-alarm Plus: tempo di uscita in corso
            return AlarmControlPanelState.ARMING
        if status.saig2 and area.insert in self._partials:
            return AlarmControlPanelState(self._partials[area.insert])
        state = _STATE_MAP.get(area.insert)
        if state is not None:
            return state
        # valore mai visto: sulla SAIG originale tutto cio' che non e' "Dis" vale come inserito
        # (SFE_State_AreaArmed non aiuta: resta "False" anche con il totale inserito)
        if area.insert not in self._unknown_inserts:
            self._unknown_inserts.add(area.insert)
            _LOGGER.warning("Stato di inserimento By-alarm sconosciuto: %r (area %s)",
                            area.raw_insert_state, self._area_idsf)
        return None if status.saig2 else AlarmControlPanelState.ARMED_AWAY

    def _update_exit_estimate(self) -> None:
        if not self._exit_seconds:
            return
        coord = self.coordinator
        area = self._area()
        session = getattr(getattr(coord, "client", None), "ws_sessions", None)
        valid = coord.last_update_success and area and coord.data.saig2
        if (not valid or session != self._exit_session
                or (area.insert == "Dis" and self._last_insert != "Dis")):
            self._exit_end = self._arm_requested = None
        elif not area.exit_time:
            self._exit_end = None
        elif not self._exit_active:
            start = self._arm_requested
            if area.idsf in getattr(coord, "live_exit_starts", ()):
                start = time.time()
            if start is not None:
                self._exit_end = start + self._exit_seconds
        self._exit_active = bool(valid and area.exit_time)
        self._last_insert = area.insert if valid else None
        self._exit_session = session

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_exit_estimate()
        if self._observed_open is not None:
            self._observed_open.update(self._active_zone_ids())
        attempt = self._attempt
        if attempt and not self.coordinator.last_update_success:
            attempt["outcome"] = "unconfirmed"
            self._attempt = None
        elif attempt:
            area = self._area()
            if area and area.insert == attempt["mode"]:
                attempt["outcome"] = "exit_delay" if area.exit_time else "confirmed"
                if not area.exit_time:
                    self._attempt = None
            elif attempt["outcome"] == "exit_delay":
                attempt["outcome"] = "exit_interrupted"
                self._attempt = None
            elif self._pending and time.monotonic() >= self._pending[1]:
                attempt["outcome"] = "unconfirmed"
                self._attempt = None
        if self._pending:
            area = self._area()
            if (area and area.insert == self._pending[0]) or time.monotonic() >= self._pending[1]:
                self._pending = None
                self._arm_requested = None
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict:
        status = self.coordinator.data
        area = self._area()
        if status is None or area is None:
            return {}
        attrs = {"id_area": area.idsf}
        if not status.saig2:  # sulla By-alarm Plus questi campi non esistono: sarebbero sempre falsi
            attrs.update({
                "manutenzione": status.maintenance,
                "allarme_in_memoria": status.area_alarm_memory,
                "tamper_zona": status.zone_tamper,
                "tamper_dispositivo": status.device_tamper_alarm,
            })
        zones = status.zones
        if self._multi and area.zone_ids:  # con piu' aree solo le zone dell'area; con una sola, tutte (come l'originale)
            zones = [z for z in zones if z.zone_id in area.zone_ids]
        if status.saig2:  # memoria d'allarme per zona (SFE_State_AlarmInfo) e per area (SFE_State_AreaStatus)
            in_memoria = [z.name for z in zones if z.alarm_info == ZONE_ALARM_MEMORY]
            attrs["allarme_in_memoria"] = bool(in_memoria) or AREA_STATE_MEMORY in area.area_states
            attrs["zone_in_memoria"] = in_memoria
            attrs["anomalie_impianto"], attrs["anomalie_in_memoria"] = status.system_anomalies()
            attrs["stato_area"] = area.area_states  # "Burglar" (intrusione), "Technical" (tecnico), "Memory"
            attrs["tempo_di_uscita"] = area.exit_time
            if self._entry.options.get(CONF_EXTENDED_DIALOG) is True:
                attrs["byalarm_extended_dialog"] = True
                attrs["memory_reset_all_enabled"] = status.memory_reset_all_enabled
                reason = self._reset_blocker()
                attrs["memory_reset_available"] = reason is None
                if reason and (attrs["allarme_in_memoria"] or any(
                    item["field"] == "DeviceTamper" for item in attrs["anomalie_in_memoria"]
                )):
                    attrs["memory_reset_blocker"] = reason
                if self._exit_seconds:
                    attrs["estimated_exit_duration"] = self._exit_seconds
            if (area.exit_time and self.alarm_state == AlarmControlPanelState.ARMING
                    and self._exit_end is not None and self._exit_end > time.time()):
                attrs["estimated_exit_end"] = self._exit_end
            attrs["raw_insert_state"] = area.raw_insert_state
            attrs["available_insert_modes"] = list(area.insert_modes)
            attrs["immediate_insert_modes"] = self._immediate_modes()
            attrs["partial_mode_mapping"] = dict(self._partials)
            profiles = getattr(self.coordinator, "profiles", None)
            if profiles and self.coordinator.last_update_success:
                attrs["zone_aperte_per_parziale"] = profiles.partial_warnings(area, zones)
            attrs["exclusion_confirmations"] = self._exclusion_confirmations()
            attrs["raw_area_status"] = area.raw_area_status
        else:  # SAIG originale: valore grezzo per diagnosticare lo stato di inserimento
            attrs["raw_insert_state"] = area.raw_insert_state
        attrs["zone_aperte"] = [z.name for z in zones if z.opened]
        attrs["zone_tamper"] = [z.name for z in zones if z.tamper]
        attrs["zone_escluse"] = [z.name for z in zones if z.excluded]
        # SFE_State_ZoneAlarm: zone dell'ultimo allarme, restano finche' la memoria non viene azzerata (By-alarm Plus)
        attrs["zone_ultimo_allarme"] = [z.name for z in zones if z.zone_id in area.zone_alarms]
        return attrs

    def _exclusion_confirmations(self) -> dict[str, str]:
        """Expose a preview only for modes with relevant open zones."""
        return {mode: preview for mode, preview in self._exclusion_previews().items()
                if "." in preview}

    def _exclusion_previews(self) -> dict[str, str]:
        """Keep layout checks separate from the open subset of each mode."""
        area = self._area()
        status = self.coordinator.data
        if (not self.coordinator.last_update_success or not status or not status.saig2
                or not area or area.idsf != self._area_idsf or area.raw_insert_state != "Dis"
                or self.alarm_state != AlarmControlPanelState.DISARMED or self._pending
                or not area.exit_known or area.exit_time or not isinstance(area.zone_ids, list)
                or not area.zone_ids or any(type(i) is not int or i <= 0 for i in area.zone_ids)):
            return {}
        zones = [z for z in status.zones if z.zone_id in area.zone_ids]
        if (sorted(z.zone_id for z in zones) != sorted(area.zone_ids)
                or len(set(area.zone_ids)) != len(area.zone_ids)
                or any(type(z.idsf) is not int for z in zones)
                or len({z.idsf for z in zones}) != len(zones)):
            return {}
        layout = sorted((z.zone_id, z.idsf, z.name) for z in zones)
        result = {}
        for mode in INSERT_MODES:
            descriptor = area.insert_modes.get(mode, {})
            if parse_gateway_bool(descriptor.get("inhibitZonesAllowed")) is not True:
                continue
            members = self._relevant_activity(mode, {z.idsf for z in zones})
            relevant = [z for z in zones if z.idsf in members]
            if not relevant or any(not z.opening_known or not z.exclusion_known for z in relevant):
                continue
            payload = [area.idsf, mode, self._partials.get(mode), layout,
                       sorted((z.idsf, z.excluded) for z in relevant)]
            scope = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
            # Stable per-zone markers distinguish equal names and allow closures
            # without approving a different sensor that just opened.
            opened = sorted(hashlib.sha256(f"{scope}:{z.idsf}".encode()).hexdigest()[:24]
                            for z in relevant if z.opened and not z.excluded)
            result[mode] = ".".join([scope, *opened])
        return result

    async def async_arm_with_exclusions(self, mode: str, immediate: bool, confirmation: str) -> None:
        """One explicit, area-wide request. Never silently retry a refusal."""
        def preview():
            if immediate and mode not in self._immediate_modes():
                return None
            return self._exclusion_previews().get(mode)

        if not confirmation or "." not in confirmation or preview() != confirmation:
            raise HomeAssistantError("Exclusion preview expired or unavailable. Review the zones again.")
        await self.coordinator.async_refresh()
        current = preview()
        scope, *approved = confirmation.split(".")
        fresh_scope, *opened = (current or "").split(".")
        if fresh_scope != scope or not set(opened).issubset(approved):
            raise HomeAssistantError("Zone state or permissions changed. Review the zones again.")
        inhibit = bool(opened)
        await self._run_command(
            mode, self.coordinator.async_arm(mode, self._area_idsf, special=immediate, inhibit=inhibit),
            immediate=immediate, inhibit=inhibit,
        )

    def _immediate_modes(self) -> list[str]:
        """Return modes with explicit immediate activation permission for this area."""
        modes = self._saig2_modes() or {}
        return [mode for mode in INSERT_MODES
                if parse_gateway_bool(modes.get(mode, {}).get("specialAllowed")) is True]

    async def async_arm_immediate(self, mode: str) -> None:
        area = self._area()
        if (not self.coordinator.last_update_success or not area or area.idsf != self._area_idsf
                or area.exit_time or self.alarm_state != AlarmControlPanelState.DISARMED
                or mode not in self._immediate_modes()):
            raise HomeAssistantError("Immediate activation is unavailable for this area or mode")
        await self._run_command(mode, self.coordinator.async_arm(mode, self._area_idsf, special=True), immediate=True)

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        self._check_saig2_mode("Dis")
        await self._run_command("Dis", self.coordinator.async_disarm(self._area_idsf))

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        self._check_saig2_mode("Tot")
        await self._run_command("Tot", self.coordinator.async_arm("Tot", self._area_idsf))

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._arm_partial("armed_home", "Int")

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        await self._arm_partial("armed_night", "Par")

    async def async_alarm_arm_vacation(self, code: str | None = None) -> None:
        await self._arm_partial("armed_vacation")

    async def async_alarm_arm_custom_bypass(self, code: str | None = None) -> None:
        await self._arm_partial("armed_custom_bypass")

    async def _arm_partial(self, state: str, legacy: str | None = None) -> None:
        mode = legacy
        if self._saig2_modes() is not None:
            mode = next((key for key, value in self._partials.items() if value == state), None)
        if mode is None:
            raise HomeAssistantError(f"Unsupported alarm mode: {state}")
        self._check_saig2_mode(mode)
        await self._run_command(mode, self.coordinator.async_arm(mode, self._area_idsf))

    def _check_saig2_mode(self, mode: str) -> None:
        """By-alarm Plus: niente comando al gateway se il modo non e' ammesso per il codice utente."""
        modes = self._saig2_modes()
        if modes is not None and mode not in modes:
            raise HomeAssistantError(
                f"Mode '{mode}' is not available for this area with the configured user code"
            )

    def _active_zone_ids(self) -> set[int]:
        """Capture observed activity, never infer which zones blocked arming."""
        status = self.coordinator.data
        area = self._area()
        if not (status and status.saig2 and area and isinstance(area.zone_ids, list)
                and self.coordinator.last_update_success):
            return set()
        return {z.idsf for z in status.zones
                if z.opened and not z.excluded and z.zone_id in area.zone_ids}

    def _relevant_activity(self, mode, ids):
        area = self._area()
        profiles = getattr(self.coordinator, "profiles", None)
        if profiles and area:
            return profiles.partial_activity(area, mode, self.coordinator.data.zones, ids)
        return ids

    async def _arm_rejection(self, before: set[int], mode: str, attempt=None) -> HomeAssistantError:
        # Filter BEFORE waiting: an unrelated PIR must not mask a late window event.
        active = self._relevant_activity(mode, before | self._active_zone_ids())
        status = self.coordinator.data
        area = self._area()
        late = False
        if (not active and status and area and isinstance(area.zone_ids, list)
                and area.zone_ids and self.coordinator.last_update_success):
            eligible = {z.idsf for z in status.zones if z.zone_id in area.zone_ids and not z.excluded}
            eligible = self._relevant_activity(mode, eligible)
            start = time.monotonic()
            if eligible:
                active = await self.coordinator.async_wait_for_zone_open(eligible)
            if active and attempt is not None:
                attempt["late_push_ms"] = round((time.monotonic() - start) * 1000)
            if not active:
                try:
                    await self.coordinator.async_refresh()
                    if attempt is not None:
                        attempt["refresh_success"] = self.coordinator.last_update_success
                except Exception:
                    # Preserve the original rejection even if the follow-up read fails.
                    if attempt is not None:
                        attempt["refresh_success"] = False
                    _LOGGER.debug("Could not refresh zone state after rejection")
            active = self._relevant_activity(mode, active | self._active_zone_ids())
            late = bool(active)
            status = self.coordinator.data
            area = self._area()
        if attempt is not None:
            attempt["relevant_observed"] = len(active)
            attempt["late_activity"] = late
        names = []
        if (status and status.saig2 and area and isinstance(area.zone_ids, list)
                and self.coordinator.last_update_success):
            names = list(dict.fromkeys(
                z.name.strip() for z in status.zones
                if z.idsf in active and z.zone_id in area.zone_ids and not z.excluded
                and isinstance(z.name, str) and z.name.strip()
            ))
        key = "arm_rejected_late_zones" if late else "arm_rejected_active_zones"
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key if names else "arm_rejected",
            translation_placeholders={"zones": ", ".join(names)} if names else {},
        )

    def _reset_blocker(self) -> str | None:
        return reset_blocker(
            self.coordinator, self._area_idsf, multi=self._multi, pending=bool(self._pending)
        )

    def _reset_target(self) -> tuple[int, int] | None:
        if self._reset_blocker() is not None:
            return None
        data = self.coordinator.data
        return data.memory_reset_target, data.areas[0].logical_area_id

    async def async_reset_alarm_memory(self) -> None:
        """One global request, followed only by readback of visible memory."""
        coord = self.coordinator
        target = self._reset_target()
        if self._resetting or target is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="reset_unavailable")
        tampers = {key for key, value in coord.data.tamper_states().items() if value == "Memory"}
        self._resetting = True
        try:
            await coord.async_refresh()
            if self._reset_target() != target or tampers != {
                key for key, value in coord.data.tamper_states().items() if value == "Memory"
            }:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="reset_unavailable")
            zones = {z.idsf for z in coord.data.zones if z.alarm_info == ZONE_ALARM_MEMORY}
            try:
                await coord.client.async_reset_alarm_memory(*target)
            except ByAlarmError as err:
                if err.code == 11:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="reset_invalid_value") from err
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="reset_rejected",
                                         translation_placeholders={"code": str(err.code)}) from err
            except ByAlarmConnectionError:
                # The command may have reached the device. Never retry a write.
                pass
            for delay in (0, 1, 2):
                if delay:
                    await asyncio.sleep(delay)
                await coord.async_refresh()
                data = coord.data
                if (coord.last_update_success and data and data.saig2 and len(data.areas) == 1
                        and data.areas[0].idsf == self._area_idsf and has_reset_status(data.areas[0])
                        and data.areas[0].raw_insert_state == "Dis" and not data.areas[0].exit_time
                        and data.memory_reset_target == target[0]
                        and data.areas[0].logical_area_id == target[1]
                        and not data.area_alarm_memory and not data.area_alarm
                        and tampers <= {k for k, v in data.tamper_states().items() if v == "Idle"}
                        and not any(v and v != "Idle" for v in data.tamper_states().values())
                        and not any(z.alarm_info == "Alarm" for z in data.zones)
                        and zones <= {z.idsf for z in data.zones if z.alarm_info == "Idle"}):
                    return
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="reset_unconfirmed")
        finally:
            self._resetting = False

    async def _run_command(self, target: str, coro, *, immediate=False, inhibit=False) -> None:
        arming_plus = target != "Dis" and self._saig2_modes() is not None
        before = self._active_zone_ids() if arming_plus else set()
        attempt = None
        observed = set(before)
        started = time.monotonic()
        if arming_plus:
            profiles = getattr(self.coordinator, "profiles", None)
            area = self._area()
            attempt = {
                "mode": target, "immediate": immediate, "inhibit_requested": inhibit,
                "profile_known": bool(profiles and area and profiles.has_profile(area, target)),
                "open_before": len(before),
                "relevant_before": len(self._relevant_activity(target, before)),
                "outcome": "pending",
            }
            if self._attempt is not None:
                self._attempt["outcome"] = "superseded"
            self._attempt = attempt
            self._observed_open = observed
            self.coordinator.arming_attempts.append(attempt)
        # subito "in corso" sul pannello: la conferma della centrale arriva dopo qualche secondo
        self._arm_requested = time.time() if arming_plus and self._exit_seconds else None
        self._pending = (target, time.monotonic() + CONFIRM_TIMEOUT)
        self.async_write_ha_state()
        try:
            await coro
        except Exception as err:
            if attempt is not None:
                attempt["outcome"] = "rejected" if isinstance(err, ByAlarmError) else "failed"
                if isinstance(err, ByAlarmError) and type(err.code) is int and 0 <= err.code <= 35:
                    attempt["error"] = err.code
                if self._attempt is attempt:
                    self._attempt = None
            self._arm_requested = None
            self._pending = None
            self.async_write_ha_state()
            if isinstance(err, ByAlarmError):
                _LOGGER.error("Comando rifiutato dal gateway By-alarm: %s", err)
                if arming_plus and err.function == "doaction" and err.code == 23:
                    attempt["reply_ms"] = round((time.monotonic() - started) * 1000)
                    at_reply = self._active_zone_ids()
                    attempt["open_at_reply"] = len(at_reply)
                    attempt["relevant_at_reply"] = len(self._relevant_activity(target, at_reply))
                    raise await self._arm_rejection(observed, target, attempt) from err
            raise
        finally:
            if attempt is not None:
                attempt.setdefault("reply_ms", round((time.monotonic() - started) * 1000))
                if "open_at_reply" not in attempt:
                    at_reply = self._active_zone_ids()
                    attempt["open_at_reply"] = len(at_reply)
                    attempt["relevant_at_reply"] = len(self._relevant_activity(target, at_reply))
                if self._observed_open is observed:
                    self._observed_open = None
                if attempt["outcome"] == "pending":
                    attempt["outcome"] = "awaiting_confirmation"
