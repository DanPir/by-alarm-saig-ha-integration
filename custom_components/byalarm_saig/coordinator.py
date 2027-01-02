"""Coordinator per l'integrazione Vimar By-alarm (SAIG)."""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    ByAlarmAuthError,
    ByAlarmClient,
    ByAlarmConnectionError,
    ByAlarmError,
    SystemStatus,
)
from .const import (
    CONFIRM_INTERVAL,
    CONFIRM_TIMEOUT,
    DEFAULT_SCAN_INTERVAL,
    RECONNECT_CONFIRM_DELAY,
    RECONNECT_CONFIRM_READS,
)
from .partial_modes import INSERT_MODES
from .zone_profiles import ZoneProfiles
from .push import Changes, merge_changes, parse_changes
from .ws_observer import WebSocketObserver

_LOGGER = logging.getLogger(__name__)


def _area_states(status: SystemStatus) -> dict:
    return {a.idsf: a.insert for a in status.areas}


class ByAlarmCoordinator(DataUpdateCoordinator[SystemStatus]):
    """Mantiene la connessione al gateway e aggiorna periodicamente lo stato."""

    profiles: ZoneProfiles | None = None
    _profile_task: asyncio.Task | None = None
    _mixed_snapshot = False
    _exit_task: asyncio.Task | None = None

    async def _refresh_profiles(self):
        # Push may send one notification per zone.
        await asyncio.sleep(1)
        if self.client.connected and any(a.insert in INSERT_MODES and not a.exit_time for a in self.data.areas):
            await self.async_request_refresh()

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: ByAlarmClient,
        area_idsf: int, observer: WebSocketObserver,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Vimar By-alarm",
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.client = client
        self.ws_observer = observer
        self.area_idsf = area_idsf
        self.arming_attempts = deque(maxlen=10)
        self._confirm_targets: dict[int, str] = {}
        self._confirm_task: asyncio.Task | None = None
        self._zone_waiters: dict[asyncio.Future, tuple[int, set[int]]] = {}
        self._insert_versions: dict[int, int] = {}
        self._recovery_task: asyncio.Task | None = None
        self.live_exit_starts: set[int] = set()
        self._published_session: int | None = None
        self._capture: Changes | None = None
        self._capture_session: int | None = None
        # Areas just armed whose exit time is not known yet: the Plus reports the insert state
        # and the exit time in two notifications, in this order.
        self.exit_unknown: set[int] = set()
        self._no_exit_by_read: set[int] = set()
        observer.live_enabled = client.push_enabled
        if observer.live_enabled:
            client.on_event = self._handle_event

    def schedule_recovery(self) -> None:
        """Coalesce socket failures. Normal polling handles further failures."""
        if self._recovery_task and not self._recovery_task.done():
            return
        self._recovery_task = self.config_entry.async_create_background_task(
            self.hass, self._recover(), name="byalarm_recover"
        )

    async def _recover(self) -> None:
        await asyncio.sleep(2)
        if self.client.connected and self._published_session == self.client.ws_sessions:
            return
        self.client.ws_counts["recovery_refreshes"] += 1
        await self.async_request_refresh()

    async def async_stop_gateway(self) -> None:
        self.client.on_disconnect = None
        if self._profile_task and not self._profile_task.done():
            self._profile_task.cancel()
            await asyncio.gather(self._profile_task, return_exceptions=True)
        if self._recovery_task and not self._recovery_task.done():
            self._recovery_task.cancel()
            await asyncio.gather(self._recovery_task, return_exceptions=True)
        for future in self._zone_waiters:
            if not future.done():
                future.set_result(set())
        if self._exit_task and not self._exit_task.done():
            self._exit_task.cancel()
            await asyncio.gather(self._exit_task, return_exceptions=True)
        self.exit_unknown.clear()
        await self.client.disconnect()

    async def async_wait_for_zone_open(self, zone_ids: set[int]) -> set[int]:
        """Wait only for a relevant opening on the current live subscription."""
        client = self.client
        if not (self.ws_observer.live_enabled and self.last_update_success and client.connected
                and client.subscription_status == "accepted"
                and client.subscription_session == client.ws_sessions == self._published_session):
            return set()
        targets = {key for key in zone_ids if "SFE_State_Opened" in client.subscription_targets.get(key, ())}
        if not targets:
            return set()
        future = asyncio.get_running_loop().create_future()
        self._zone_waiters[future] = (client.ws_sessions, targets)
        try:
            return await asyncio.wait_for(future, timeout=1.0)
        except TimeoutError:
            return set()
        finally:
            del self._zone_waiters[future]

    def _handle_event(self, message: dict) -> None:
        """Run synchronously on the reader's event loop, without scheduling a refresh."""
        client = self.client
        if (not client.connected or client.subscription_status not in ("pending", "accepted")
                or not client.is_subscription_change(message)):
            return
        counts = self.ws_observer.live_counts
        changes = parse_changes(message, client.subscription_targets)
        if not changes:
            counts["ignored"] += 1
            return
        self.ws_observer.validated_fields.update(name for _, name in changes)
        if self._capture is not None:
            if self._capture_session != client.ws_sessions:
                self._capture.clear()
                self._capture_session = client.ws_sessions
            self._capture.update(changes)
        if (client.subscription_status != "accepted" or self._published_session != client.ws_sessions
                or not self.last_update_success or self.data is None):
            counts["deferred"] += 1
            return
        self._track_exit(changes)
        self._apply_changes(changes)
        # Started after the merge: the task runs at once, and must see this arming already counted.
        if self.exit_unknown and (not self._exit_task or self._exit_task.done()):
            self._exit_task = self.config_entry.async_create_background_task(
                self.hass, self._resolve_exit(), name="byalarm_exit_time"
            )

    def _track_exit(self, changes: Changes) -> None:
        """An arming says nothing about the exit time: mark it unknown, for the gateway to be asked.

        The answer is the exit time notification, which follows when an exit time runs, or the
        reply to a read of the areas, whichever comes first.
        """
        counts = self.ws_observer.live_counts
        for area in self.data.areas:
            insert = changes.get((area.idsf, "SFE_State_Insert"))
            exit_time = changes.get((area.idsf, "SFE_State_ExitTimeBuzzer"))
            if exit_time is not None:
                if area.idsf in self.exit_unknown:
                    self._settle_exit(area.idsf)
                    counts["exit_by_push"] += 1
                elif exit_time and area.idsf in self._no_exit_by_read:
                    counts["exit_after_read"] += 1  # the read answered before the panel started it
                self._no_exit_by_read.discard(area.idsf)
            elif insert is None:
                continue
            elif insert == "Dis":
                self._settle_exit(area.idsf)
                self._no_exit_by_read.discard(area.idsf)
            elif (area.insert == "Dis" and not area.exit_time
                    and "SFE_State_ExitTimeBuzzer" in self.client.subscription_targets.get(area.idsf, ())):
                self.exit_unknown.add(area.idsf)
                counts["exit_unknown"] += 1

    def _settle_exit(self, idsf: int) -> None:
        """The exit time of this area is known again. Nothing left to ask: drop the read."""
        self.exit_unknown.discard(idsf)
        if not self.exit_unknown:
            task, self._exit_task = self._exit_task, None
            if task and not task.done():
                task.cancel()

    async def _resolve_exit(self) -> None:
        client, session = self.client, self.client.ws_sessions
        counts = self.ws_observer.live_counts
        while self.exit_unknown:
            # The answer is about the arming that was asked about, not a later one of the same area.
            asked = {key: self._insert_versions.get(key) for key in self.exit_unknown}
            try:
                areas = await client.async_get_areas()
            except (ByAlarmConnectionError, ByAlarmError):
                areas = None
            except Exception:  # a reply that cannot be read must not leave an area arming
                _LOGGER.warning("Unexpected reply reading the exit time", exc_info=True)
                areas = None
            if areas is not None:
                # A notification received meanwhile has already settled its area.
                asked = {key for key, version in asked.items()
                         if key in self.exit_unknown and self._insert_versions.get(key) == version}
                if not asked:
                    continue  # armed again meanwhile: ask again
            else:
                asked = set(self.exit_unknown)
            self.exit_unknown -= asked
            usable = (areas is not None and client.connected and client.ws_sessions == session
                      and self._published_session == session and self.last_update_success
                      and self.data is not None)
            if not usable:
                counts["exit_read_failed"] += len(asked)
                self.exit_unknown.clear()
                self.async_update_listeners()  # back to what the last snapshot says
                return
            changes: Changes = {}
            for area in areas:
                if area.idsf in asked and area.exit_known:
                    changes[area.idsf, "SFE_State_ExitTimeBuzzer"] = area.exit_time
                    if not area.exit_time:
                        self._no_exit_by_read.add(area.idsf)
            counts["exit_by_read"] += len(asked)
            before = self.data
            self._apply_changes(changes, received=False)
            if self.data is before:
                self.async_update_listeners()  # no exit time: the area now shows as armed

    def _apply_changes(self, changes: Changes, received: bool = True) -> None:
        """Merge changes into the data. received=False: read by us, not a notification to count."""
        client = self.client
        counts = self.ws_observer.live_counts
        updated = merge_changes(self.data, changes)
        for future, (session, targets) in self._zone_waiters.items():
            if session == client.ws_sessions and not future.done():
                opened = {z.idsf for z in updated.zones if z.idsf in targets and not z.excluded
                          and changes.get((z.idsf, "SFE_State_Opened")) is True}
                if opened:
                    future.set_result(opened)
        confirmed = False
        for area in updated.areas:
            if (area.idsf, "SFE_State_Insert") in changes:
                self._insert_versions[area.idsf] = self._insert_versions.get(area.idsf, 0) + 1
                if self._confirm_targets.get(area.idsf) == area.insert:
                    self._confirm_targets.pop(area.idsf, None)
                    counts["confirmations"] += 1
                    confirmed = True
        if self.profiles:
            for old, area in zip(self.data.areas, updated.areas):
                if area.insert in INSERT_MODES and (old.insert != area.insert or old.exit_time != area.exit_time):
                    if not area.exit_time and (not self._profile_task or self._profile_task.done()):
                        self._profile_task = self.config_entry.async_create_background_task(
                            self.hass, self._refresh_profiles(), name="byalarm_zone_profiles"
                        )
        changed = updated is not self.data
        if received:
            counts["applied" if changed else "duplicates"] += 1
        if changed or confirmed:
            # async_set_updated_data would postpone periodic reconciliation on every event.
            self.data = updated
            # Only a live edge gives a start time. A snapshot can arrive mid-exit.
            self.live_exit_starts = {key for (key, field), value in changes.items()
                                     if field == "SFE_State_ExitTimeBuzzer" and value is True}
            try:
                self.async_update_listeners()
            finally:
                self.live_exit_starts.clear()

    async def _read_snapshot(self) -> SystemStatus:
        """Overlay only fields received during this read, including registration."""
        self._mixed_snapshot = False
        if not self.ws_observer.live_enabled:
            return await self.client.async_get_status()
        self._capture = {}
        try:
            status = await self.client.async_get_status()
            if (self._capture and self.client.connected and self.client.subscription_status == "accepted"
                    and self._capture_session == self.client.ws_sessions):
                # Registration may have fallen back while the reader buffered events.
                accepted = {key: value for key, value in self._capture.items()
                            if key[1] in self.client.subscription_targets.get(key[0], ())}
                self._mixed_snapshot = any(field in ("SFE_State_Insert", "SFE_State_ExitTimeBuzzer",
                                                     "SFE_State_Armed", "SFE_State_Excluded")
                                           for _, field in accepted)
                if accepted:
                    self.ws_observer.live_counts["snapshot_merges"] += 1
                    return merge_changes(status, accepted)
            return status
        finally:
            self._capture = None

    async def _async_update_data(self) -> SystemStatus:
        try:
            status = await self._read_snapshot()
            session = getattr(self.client, "ws_sessions", None)
            changed = session is not None and self._published_session not in (None, session)
            if self.data is not None and (changed or not self.last_update_success):
                status = await self._async_confirm_after_reconnect(status)
                if session is not None:
                    if not self.client.connected or session != self.client.ws_sessions:
                        raise ByAlarmConnectionError("Session changed during recovery")
                    self.client.ws_counts["recovered_snapshots"] += 1
            self.ws_observer.live_enabled = self.client.push_enabled
            self._published_session = session
            if getattr(self, "exit_unknown", None) and not self._mixed_snapshot:
                # Read after the arming: it says whether the exit time is running.
                for key in {a.idsf for a in status.areas if a.exit_known} & self.exit_unknown:
                    self._settle_exit(key)
                    self.ws_observer.live_counts["exit_by_snapshot"] += 1
            self.ws_observer.snapshot_received()
            if self.profiles:
                self.profiles.observe(status, mixed=self._mixed_snapshot)
            return status
        except ByAlarmAuthError as err:
            # il gateway rifiuta le credenziali salvate (es. password del
            # dispositivo rigenerata): ferma il polling e avvia il reauth
            raise ConfigEntryAuthFailed(str(err)) from err
        except (ByAlarmConnectionError, ByAlarmError) as err:
            raise UpdateFailed(f"Errore comunicando con il gateway: {err}") from err

    @property
    def saig2(self) -> bool:
        return bool(self.data and self.data.saig2)

    async def _async_confirm_after_reconnect(self, status: SystemStatus) -> SystemStatus:
        """Appena ricollegati, la prima lettura puo' essere sbagliata (visto su una By-alarm Plus
        dopo un cambio dei permessi del codice utente: un'area inserita letta "Dis" per un giro).
        Se lo stato di un'area e' cambiato rispetto a prima della disconnessione, si rilegge
        finche' due letture di fila sono d'accordo."""
        if _area_states(status) == _area_states(self.data):
            return status
        for _ in range(RECONNECT_CONFIRM_READS):
            await asyncio.sleep(RECONNECT_CONFIRM_DELAY)
            again = await self._read_snapshot()
            if _area_states(again) == _area_states(status):
                return again
            status = again
        return status

    async def _send_insert(self, area_idsf: int, mode: str, *, special: bool = False, inhibit: bool = False) -> None:
        version = self._insert_versions.get(area_idsf, 0)
        if inhibit:
            await self.client.async_insert_saig2(area_idsf, mode, special=special, inhibit=True)
        elif special:
            await self.client.async_insert_saig2(area_idsf, mode, special=True)
        else:
            await self.client.async_insert_saig2(area_idsf, mode)
        if (self._insert_versions.get(area_idsf, 0) != version and self.last_update_success
                and self.area_insert(area_idsf) == mode):
            self._confirm_targets.pop(area_idsf, None)
            self.async_update_listeners()
            self.ws_observer.live_counts["confirmations"] += 1
            return
        self._start_confirm(area_idsf, mode)

    async def async_arm(self, mode: str, area_idsf: int | None = None, *, special: bool = False, inhibit: bool = False) -> None:
        area_idsf = area_idsf if area_idsf is not None else self.area_idsf
        if inhibit and (not self.saig2 or mode not in INSERT_MODES):
            raise ValueError("Temporary exclusion requires SAIG2 arming")
        if self.saig2:
            return await self._send_insert(area_idsf, mode, special=special, inhibit=inhibit)
        if special:
            raise ValueError("Immediate activation requires SAIG2")
        await self.client.async_arm(mode, area_idsf)
        self._start_confirm(area_idsf, mode)

    async def async_disarm(self, area_idsf: int | None = None) -> None:
        area_idsf = area_idsf if area_idsf is not None else self.area_idsf
        if self.saig2:
            return await self._send_insert(area_idsf, "Dis")
        else:
            await self.client.async_disarm(area_idsf)
        self._start_confirm(area_idsf, "Dis")

    def area_insert(self, area_idsf: int) -> str | None:
        """Stato di inserimento attuale dell'area ("Dis"/"Tot"/...), None se sconosciuto."""
        areas = self.data.areas if self.data else []
        area = next((a for a in areas if a.idsf == area_idsf), areas[0] if len(areas) == 1 else None)
        return area.insert if area else None

    def _start_confirm(self, area_idsf: int, target: str) -> None:
        # il comando e' partito: la centrale cambia stato dopo qualche secondo, quindi invece di
        # aspettare la lettura normale (ogni 30 s) si rilegge spesso finche' non conferma.
        # Un solo ciclo per tutti i comandi in attesa; il task e' legato alla config entry,
        # quindi viene cancellato se l'entry viene scaricata o ricaricata.
        self._confirm_targets[area_idsf] = target
        if self._confirm_task and not self._confirm_task.done():
            self._confirm_task.cancel()
        self._confirm_task = self.config_entry.async_create_background_task(
            self.hass, self._async_confirm(), name="byalarm_confirm"
        )

    async def _async_confirm(self) -> None:
        for _ in range(CONFIRM_TIMEOUT // CONFIRM_INTERVAL):
            await asyncio.sleep(CONFIRM_INTERVAL)
            if not self._confirm_targets:
                return
            await self.async_refresh()
            if not self.last_update_success:
                continue
            for area_idsf, target in list(self._confirm_targets.items()):
                if self.area_insert(area_idsf) == target:
                    del self._confirm_targets[area_idsf]
            if not self._confirm_targets:
                return
        for area_idsf, target in self._confirm_targets.items():
            _LOGGER.warning(
                "Il gateway non ha confermato '%s' sull'area %s entro %s s", target, area_idsf, CONFIRM_TIMEOUT
            )
        self._confirm_targets.clear()
