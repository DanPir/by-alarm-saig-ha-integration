"""Client asyncio per il gateway Vimar By-alarm (SAIG) via ipconnector-protocol.

Protocollo interamente ricostruito via reverse engineering (decompilazione di
By-alarm Manager, delle app Vimar View e View Pro, cattura di rete e
instrumentazione runtime). Funziona in totale autonomia sulla porta 20615,
senza bisogno di VIEW Pro.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import random
import socket
import ssl
import string
import struct
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key

_LOGGER = logging.getLogger(__name__)

WS_PATH = "/wss"
WS_SUBPROTOCOL = "ipconnector-protocol"

# clientinfo dell'app "installer" (View Pro) - valori CRITICI: con
# clienttag="userapp" (l'app consumer) un account installatore viene rifiutato.
CLIENT_TAG = "instapp"
MANUFACTURER_TAG = "Vimar"
SF_MODEL_VERSION = "1.0.0"
PROTOCOL_VERSION = "2.2"

# Client profiles for the attach clientinfo. An installer account needs the
# View Pro values; a plain user account (View mobile app, no View Pro) needs
# the consumer app values and is rejected with the installer ones. Both kinds
# of account log in with an email, so the profile cannot be guessed from the
# username: it is an explicit option, and "auto" tries installer first and
# falls back to user only if the gateway rejects the attach.
CLIENT_PROFILE_AUTO = "auto"
CLIENT_PROFILE_INSTALLER = "installer"
CLIENT_PROFILE_USER = "user"
CLIENT_PROFILES = {
    CLIENT_PROFILE_INSTALLER: (CLIENT_TAG, PROTOCOL_VERSION),
    CLIENT_PROFILE_USER: ("userapp", "2.4"),
}
# Attach errors that another client profile cannot fix: no fallback for them.
# 3 = invalid target (wrong DUID), 21 = invalid password.
NO_PROFILE_FALLBACK_ERRORS = (3, 21)

KEEPALIVE_INTERVAL = 25  # secondi (dal codice originale: TimeSpan 0:0:25)
REQUEST_TIMEOUT = 15
CONNECT_TIMEOUT = 10  # secondi per TLS e per l'handshake WebSocket

ARM_COMMANDS = {
    "Tot": ("SFE_Cmd_On", "On"),
    "Int": ("SFE_Cmd_Int", "Int"),
    "Par": ("SFE_Cmd_Par", "Par"),
}
DISARM_COMMAND = ("SFE_Cmd_Dis", "Dis")
# SAIG originale: con il totale inserito (da tastiera o da HA) lo stato riporta "On", come il
# comando; il resto dell'integrazione usa "Tot".
INSERT_STATE_ALIASES = {"On": "Tot"}


def normalize_insert(value: str) -> str:
    return INSERT_STATE_ALIASES.get(value, value)

# By-alarm Plus (Saig2): un solo comando per area, SFE_Cmd_Insert, con valore JSON
# {"mode": "Tot"/"Dis"/"ParA".., "special", "forced", "inhibitZones"} (special = immediate activation, inhibitZones = temporary exclusion, forced unverified)
# (stesso formato dell'app Vimar VIEW). I modi ammessi per il codice utente stanno in SFE_AvailableInsertMode.
SAIG2_INSERT_COMMAND = "SFE_Cmd_Insert"
ZONE_ALARM_MEMORY = "Memory"  # valore di SFE_State_AlarmInfo per una zona con allarme in memoria
# SFE_State_AreaStatus (By-alarm Plus): elenco con "Burglar" (intrusione), "Technical" (tecnico), "Memory"
AREA_STATE_MEMORY = "Memory"
AREA_STATES_ALARM = ("Burglar", "Technical")

# Messaggi leggibili per i codici di errore piu' comuni (codice IPErrorType)
ERROR_MESSAGES = {
    2: "Permesso negato (credenziali/permessi non validi per questo dispositivo)",
    3: "Target non valido (duid errato per questo gateway)",
    6: "Tipo di richiesta non valido",
    7: "Argomenti della richiesta malformati",
    10: "Dati non validi per il comando richiesto",
    11: "Valore dell'elemento non valido",
    16: "Errore di sessione",
    21: "Password del dispositivo non valida",
    23: "Blocco di sistema: il pannello rifiuta il comando in queste condizioni "
        "(es. zone aperte che impediscono l'inserimento richiesto)",
    25: "Parametri della richiesta incompleti o malformati",
}


class ByAlarmError(Exception):
    """Errore restituito dal gateway (codice IPErrorType)."""

    def __init__(self, code: int, function: str):
        self.code = code
        self.function = function
        friendly = ERROR_MESSAGES.get(code, "")
        text = f"Errore {code} su '{function}'"
        if friendly:
            text += f": {friendly}"
        super().__init__(text)


class ByAlarmConnectionError(Exception):
    """Errore di connessione/rete verso il gateway."""


class ByAlarmAuthError(Exception):
    """Credenziali rifiutate dal gateway (attach fallito)."""

    def __init__(self, message: str = "", code: int | None = None):
        super().__init__(message)
        self.code = code


@dataclass
class AreaStatus:
    idsf: int
    name: str
    insert: str  # "Dis" / "Tot" / "Int" / "Par"
    armed: bool
    status: str
    zone_alarms: list = field(default_factory=list)
    zone_ids: list = field(default_factory=list)
    alarm: bool = False  # area in allarme (By-alarm Plus, blocchi Saig2: vedi _saig2_area_alarm)
    insert_modes: dict = field(default_factory=dict)  # Saig2: modo -> {"specialAllowed", "forcedAllowed", ...}
    exit_time: bool = False  # Saig2: tempo di uscita in corso (SFE_State_ExitTimeBuzzer)
    area_states: list = field(default_factory=list)  # Saig2: SFE_State_AreaStatus, es. ["Burglar", "Memory"]
    raw_insert_state: str | None = None
    raw_area_status: str | None = None
    logical_area_id: int | None = None
    exit_known: bool = False


@dataclass
class ZoneStatus:
    idsf: int
    name: str
    zone_id: int
    opened: bool
    tamper: bool
    mask: bool
    excluded: bool
    timed: bool
    alarm_info: str
    armed: bool | None = None
    inclusion_enabled: bool | None = None
    exclusion_known: bool = False
    opening_known: bool = False


@dataclass
class DeviceStatus:
    """Tastiera o espansione (By-alarm Plus): per ora solo il tamper."""
    idsf: int
    name: str
    kind: str  # "keyboard" / "expansion"
    tamper: str  # "Idle" = a riposo


@dataclass
class ActivationLine:
    """Linea di attivazione (By-alarm Plus, SS_ByalarmCommand_Saig2): un gruppo di uscite della centrale."""
    idsf: int
    name: str
    on_off: str  # "On" / "Off"
    trigger: str  # SFE_State_Trigger


@dataclass
class SystemStatus:
    maintenance: bool
    area_armed: bool
    area_alarm: bool
    area_alarm_memory: bool
    zone_mask: bool
    zone_tamper: bool
    device_tamper_alarm: bool
    device_tamper_alarm_memory: bool
    areas: list = field(default_factory=list)
    zones: list = field(default_factory=list)
    saig2: bool = False  # By-alarm Plus: i campi generali qui sopra non esistono, vedi anomalies/devices
    anomalies: dict = field(default_factory=dict)  # SFE_State_* di SS_SaiPlant_ControlUnitAnomalies -> valore
    anomalies_idsf: int | None = None
    service_idsf: int | None = None  # SAIG originale: blocco SS_Service_Saig (aggiornamenti push)
    devices: list = field(default_factory=list)
    lines: list = field(default_factory=list)  # linee di attivazione (By-alarm Plus)
    communicator_batteries: dict[int, int | None] = field(default_factory=dict)
    memory_reset_target: int | None = None
    memory_reset_all_enabled: bool | None = None
    inclusion_flags: dict[str, int] = field(default_factory=lambda: {
        "no_command": 0, "absent": 0, "unrecognized": 0, "true": 0, "false": 0,
    })


    def system_anomalies(self) -> tuple[list[dict], list[dict]]:
        """Separate current plant faults from latched events, independent of areas."""
        active, memory = [], []

        def add(kind, key, name, value):
            if value and value != "Idle":
                entries = memory if value == "Memory" else active
                entries.append({"type": kind, "field": key, "name": name, "value": value})

        for key in ANOMALY_FIELDS:
            add("control_unit", key.removeprefix("SFE_State_"), "", self.anomalies.get(key))
        for device in self.devices:
            add(device.kind, "DeviceTamper", device.name, device.tamper)
        return active, memory

    def has_active_tamper(self) -> bool:
        """Latched tamper is independent of area and zone memory."""
        active, _ = self.system_anomalies()
        return any(item["field"] == "DeviceTamper" for item in active)


def _logical_area_id(value: object) -> int | None:
    if type(value) not in (str, int):
        return None
    text = str(value)
    if not (1 <= len(text) <= 10 and text.isascii() and text.isdecimal()):
        return None
    return int(text) or None


def _battery_percentage(value: object) -> int | None:
    """Accept integer percentages, including the gateway's decimal strings."""
    if isinstance(value, str) and 1 <= len(value) <= 3 and value.isascii() and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 <= value <= 100 else None


def parse_gateway_bool(value: object) -> bool | None:
    """Accept only the boolean encodings used in discovery and push messages."""
    if isinstance(value, bool):
        return value
    if value in ("True", "False"):
        return value == "True"
    return None


def _parse_area_states(raw: str | None) -> list:
    """SFE_State_AreaStatus (By-alarm Plus): elenco come "[Memory]" o "[Burglar,Memory]", senza
    virgolette (non e' JSON valido), oppure in JSON. Restituisce es. ["Burglar", "Memory"]."""
    if not raw:
        return []
    try:
        value = json.loads(raw)
        if isinstance(value, list):
            return [str(v) for v in value]
    except (json.JSONDecodeError, TypeError):
        pass
    return [v.strip().strip('"') for v in raw.strip().strip("[]").split(",") if v.strip()]


def _saig2_area_alarm(area_states: list, zone_alarms: list, insert: str) -> bool:
    """Area in allarme (By-alarm Plus). Lo dice SFE_State_AreaStatus (Burglar / Technical); l'elenco
    SFE_State_ZoneAlarm resta pieno anche dopo la fine dell'allarme e dopo il disinserimento (visto il
    26/10/2026), quindi si usa solo se la centrale non manda lo stato dell'area, e solo ad area inserita."""
    if area_states:
        return any(s in AREA_STATES_ALARM for s in area_states)
    return bool(zone_alarms) and insert != "Dis"


def _session_attach_port(raw: bytes | str | None, default: int) -> int:
    """Porta per l'attach letta dalla risposta di "session" (communication.ipport).

    Restituisce ``default`` se la risposta non e' JSON, e' un errore o non
    contiene una porta valida.
    """
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        reply = json.loads(raw) if raw else {}
        if not isinstance(reply, dict) or reply.get("error", 0) != 0:
            return default
        port = int(reply["result"][0]["communication"]["ipport"])
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return default
    return port if 0 < port < 65536 else default


def _gen_key(n: int = 12) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(random.choice(alphabet) for _ in range(n))


def _make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    except ssl.SSLError:
        ctx.set_ciphers("ALL")
    return ctx


MAX_WS_MESSAGE_BYTES = 16 * 1024 * 1024
BASE_SUBSCRIPTION_FIELDS = {
    "SS_Area_Saig2": ("SFE_State_Insert", "SFE_State_AreaStatus", "SFE_State_ExitTimeBuzzer"),
    "SS_Area": ("SFE_State_Insert",),  # SAIG originale
    "SS_Zone": ("SFE_State_Opened",),
}


ZONE_FLAGS = {
    "SFE_State_Armed": "armed",
    "SFE_State_Opened": "opened", "SFE_State_Tamper": "tamper",
    "SFE_State_Mask": "mask", "SFE_State_Excluded": "excluded", "SFE_State_Timed": "timed",
}
ANOMALY_FIELDS = tuple("SFE_State_" + name for name in (
    "DeviceTamper", "ControlUnitNoLink", "MainsACAbsent", "LowBattery",
    "BatteryDisconnected", "BatteryShortCircuit", "BatteryInefficiency",
    "PSTNNoLine", "GSMNoLine", "GSMJamming", "SomeDeviceBatteryLow",
))
# SS_Service_Saig (SAIG originale): stato generale dell'impianto -> attributo di SystemStatus
SERVICE_FIELDS = {
    "SFE_State_Maintenance": "maintenance",
    "SFE_State_AreaArmed": "area_armed",
    "SFE_State_AreaAlarm": "area_alarm",
    "SFE_State_AreaAlarmMemory": "area_alarm_memory",
    "SFE_State_ZoneMask": "zone_mask",
    "SFE_State_ZoneTamper": "zone_tamper",
    "SFE_State_DeviceTamperAlarm": "device_tamper_alarm",
    "SFE_State_DeviceTamperAlarmMemory": "device_tamper_alarm_memory",
}
SUBSCRIPTION_FIELDS = {
    "SS_Area_Saig2": (*BASE_SUBSCRIPTION_FIELDS["SS_Area_Saig2"], "SFE_State_ZoneAlarm"),
    "SS_Area": BASE_SUBSCRIPTION_FIELDS["SS_Area"],
    "SS_Service_Saig": tuple(SERVICE_FIELDS),
    "SS_Zone": (*ZONE_FLAGS, "SFE_State_AlarmInfo"),
    "SS_SaiPlant_ControlUnitAnomalies": ANOMALY_FIELDS,
    "SS_SaiPlant_Keyboard": ("SFE_State_DeviceTamper",),
    "SS_SaiPlant_Expansion": ("SFE_State_DeviceTamper",),
}


class _FrameError(ByAlarmConnectionError):
    """Malformed or oversized WebSocket message."""


def _build_ws_frame(text: str) -> bytes:
    return _masked_frame(1, text.encode("utf-8"))


def _masked_frame(opcode: int, payload: bytes) -> bytes:
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    n = len(payload)
    if n <= 125:
        header = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
    elif n <= 65535:
        header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
    return header + mask + masked


class ByAlarmClient:
    """Client asyncio per il gateway Vimar By-alarm (SAIG)."""

    def __init__(
        self,
        host: str,
        username: str,
        useruid: str,
        duid: str,
        device_password: str,
        source_uid: str,
        pin: str,
        port: int = 20615,
        on_event: Optional[Callable[[dict], None]] = None,
        push_enabled: bool = False,
        client_profile: str = CLIENT_PROFILE_AUTO,
    ) -> None:
        if client_profile != CLIENT_PROFILE_AUTO and client_profile not in CLIENT_PROFILES:
            raise ValueError(f"client_profile sconosciuto: {client_profile!r}")
        self.host = host
        self.port = port
        self.client_profile = client_profile
        # Profile the last successful attach used (useful with "auto").
        self.client_profile_used: str | None = None
        self.username = username
        self.useruid = useruid
        self.duid = duid
        self.device_password = device_password
        self.source_uid = source_uid
        self.pin = pin
        self.on_event = on_event
        self.on_disconnect: Callable[[], None] | None = None
        self._connect_lock = asyncio.Lock()
        self._stopped = False
        self.last_disconnect: dict | None = None
        self.last_connected_utc: str | None = None
        self.last_keepalive_utc: str | None = None

        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._session_token: Optional[str] = None
        self._public_key_pem: Optional[str] = None
        self._sai_counter = 0

        self._msgid_counter = 0
        self._pending: dict[str, asyncio.Future] = {}
        self.ws_sessions = 0
        self.matched_responses = 0
        self.last_memory_reset: dict | None = None
        self.ws_counts: Counter[str] = Counter()
        # Only runtime clients opt in. Validation and reauthentication never subscribe.
        self.push_enabled = push_enabled
        self.subscription_status = "waiting" if push_enabled else "disabled"
        self.subscription_session: int | None = None
        self.subscription_error: int | None = None
        self.subscription_targets: dict[int, list[str]] = {}
        self.subscription_fallback = False
        self.extended_error: int | None = None
        self.subscription_acks = 0

        self._reader_task: Optional[asyncio.Task] = None
        self._keepalive_task: Optional[asyncio.Task] = None
        self._closing = False
        self.connected = False

    # -- basso livello: WebSocket handshake / framing ------------------------

    async def _ws_handshake(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {WS_PATH} HTTP/1.1\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Connection: Upgrade\r\nUpgrade: websocket\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Protocol: {WS_SUBPROTOCOL}\r\n"
            f"Host: {self.host}:{self.port}\r\nCache-Control: no-cache\r\n"
            f"Cookie: Token={_gen_key(12)}\r\n\r\n"
        )
        writer.write(request.encode())
        await writer.drain()
        response = await reader.readuntil(b"\r\n\r\n")
        if b"101" not in response.split(b"\r\n", 1)[0]:
            raise ByAlarmConnectionError(f"upgrade WebSocket fallito: {response!r}")

    async def _ws_recv(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bytes:
        """Return one complete message, handling controls between fragments."""
        fragments = None
        # The temporary session socket is outside the persistent reader's metrics.
        counts = self.ws_counts if reader is self._reader else Counter()
        while True:
            b0, b1 = await reader.readexactly(2)
            final, opcode = bool(b0 & 0x80), b0 & 0x0F
            length = b1 & 0x7F
            if b0 & 0x70 or opcode not in (0, 1, 2, 8, 9, 10):
                raise _FrameError("Unexpected WebSocket header")
            if opcode >= 8 and (not final or length > 125 or (opcode == 8 and length == 1)):
                raise _FrameError("Invalid WebSocket control frame")
            if opcode < 8 and (opcode == 0) != (fragments is not None):
                raise _FrameError("Invalid WebSocket fragment sequence")
            if length == 126:
                length = struct.unpack("!H", await reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await reader.readexactly(8))[0]
            if opcode < 8 and length + (len(fragments) if fragments is not None else 0) > MAX_WS_MESSAGE_BYTES:
                raise _FrameError("WebSocket message too large")
            mask = await reader.readexactly(4) if b1 & 0x80 else None
            payload = await reader.readexactly(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            counts["frames"] += 1
            if opcode >= 8:
                counts[{8: "close", 9: "ping", 10: "pong"}[opcode]] += 1
                if opcode != 10:
                    writer.write(_masked_frame(10 if opcode == 9 else 8, payload))
                    await asyncio.wait_for(writer.drain(), timeout=REQUEST_TIMEOUT)
                if opcode == 8:
                    raise ByAlarmConnectionError("WebSocket closed by peer")
                continue
            if fragments is None:
                if final:
                    return payload
                fragments = bytearray()
            fragments.extend(payload)
            if final:
                counts["fragmented_messages"] += 1
                return bytes(fragments)

    async def _open_ws(self, port: int | None = None):
        """Apre TLS + handshake WebSocket; ogni errore di rete diventa ByAlarmConnectionError."""
        port = port or self.port
        ctx = _make_ssl_context()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, port, ssl=ctx, server_hostname=self.host),
                timeout=CONNECT_TIMEOUT,
            )
        except (OSError, asyncio.TimeoutError) as err:
            raise ByAlarmConnectionError(
                f"impossibile connettersi a {self.host}:{port}: {err!r}"
            ) from err

        handshake_ok = False
        try:
            await asyncio.wait_for(self._ws_handshake(reader, writer), timeout=CONNECT_TIMEOUT)
            handshake_ok = True
        except (
            OSError,
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ) as err:
            raise ByAlarmConnectionError(
                f"handshake WebSocket con {self.host}:{port} fallito: {err!r}"
            ) from err
        finally:
            if not handshake_ok:
                writer.close()
        return reader, writer

    # -- messaggi applicativi --------------------------------------------------

    def _next_msgid(self) -> str:
        self._msgid_counter += 1
        return str(self._msgid_counter)

    def _base_msg(self, function: str, args=None, params=None) -> dict:
        return {
            "type": "request",
            "function": function,
            "source": self.source_uid,
            "target": self.duid,
            "token": self._session_token or _gen_key(12),
            "msgid": self._next_msgid(),
            "args": args if args is not None else [],
            "params": params if params is not None else [],
        }

    async def _send_and_wait(self, function: str, args=None, params=None, timeout: float = REQUEST_TIMEOUT,
                             optional: bool = False) -> dict:
        if not self._writer or self._closing:
            raise ByAlarmConnectionError("non connesso")
        msg = self._base_msg(function, args, params)
        msgid = msg["msgid"]
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending[msgid] = fut

        writer = self._writer
        try:
            async with asyncio.timeout(timeout):
                writer.write(_build_ws_frame(json.dumps(msg)))
                await writer.drain()
                resp = await fut
        except TimeoutError as err:
            self.ws_counts["request_timeouts"] += 1
            # An optional read must not cost the session: the periodic one decides that.
            if writer is self._writer and function == "sfdiscovery" and not optional:
                self._drop_session("discovery_timeout")
            raise ByAlarmConnectionError(f"nessuna risposta a '{function}' entro {timeout}s") from err
        except OSError as err:
            if writer is self._writer:
                self._drop_session("write_error")
            raise ByAlarmConnectionError(f"invio di '{function}' fallito: {err!r}") from err
        finally:
            # IDs restart on attach. Never remove another session's future.
            if self._pending.get(msgid) is fut:
                del self._pending[msgid]
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                fut.exception()  # A disconnect can fail the future while drain is pending.

        if resp.get("error", 0) != 0:
            if type(resp["error"]) is not int:
                raise ByAlarmConnectionError("Unexpected gateway error format")
            raise ByAlarmError(resp["error"], function)
        return resp

    async def _reader_loop(self):
        try:
            while not self._closing:
                payload = await self._ws_recv(self._reader, self._writer)
                self.ws_counts["messages"] += 1
                try:
                    obj = json.loads(payload.decode("utf-8"))
                except (ValueError, RecursionError):
                    self.ws_counts["json_errors"] += 1
                    continue
                if not isinstance(obj, dict):
                    self.ws_counts["non_object"] += 1
                    continue
                msgid = obj.get("msgid")
                if type(msgid) is int:
                    msgid = str(msgid)
                elif not isinstance(msgid, str):
                    msgid = None
                kind = obj.get("type")
                # Original SAIG replies may use an unfamiliar type or omit it.
                # Gateway-initiated messages can reuse an outstanding request ID.
                reply = kind not in ("request", "event", "notification")
                if kind not in ("response", "error", "request", "event", "notification"):
                    self.ws_counts["unclassified"] += 1
                if not reply and msgid in self._pending:
                    self.ws_counts["id_collisions"] += 1
                fut = self._pending.pop(msgid, None) if reply else None
                if fut and not fut.done():
                    self.matched_responses += 1
                    fut.set_result(obj)
                elif not reply and self.on_event:
                    try:
                        self.on_event(obj)
                    except Exception:
                        _LOGGER.warning("WebSocket event callback failed")
                if kind == "request" and obj.get("function") == "changestatus":
                    await self._ack_change_if_required(obj)
        except (asyncio.IncompleteReadError, OSError, ByAlarmConnectionError) as err:
            if isinstance(err, _FrameError):
                self.ws_counts["frame_errors"] += 1
            _LOGGER.debug("Connessione al gateway By-alarm interrotta: %s", err)
            self._drop_session("frame_error" if isinstance(err, _FrameError) else "reader_closed")
        except Exception:
            _LOGGER.warning("Unexpected WebSocket reader failure")
            self._drop_session("reader_error")

    def _drop_session(self, reason: str | None = None) -> None:
        """Invalidate the socket and wake all callers exactly once. Never replay actions."""
        lost = self.connected and reason is not None
        self.connected = False
        self._closing = True
        for task in (self._reader_task, self._keepalive_task):
            if task and task is not asyncio.current_task() and not task.done():
                task.cancel()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(ByAlarmConnectionError("connessione interrotta"))
        self._pending.clear()
        if self._writer:
            self._writer.close()
        if lost:
            self.ws_counts["disconnects"] += 1
            self.last_disconnect = {"reason": reason, "utc": datetime.now(timezone.utc).isoformat()}
            if self.on_disconnect:
                self.on_disconnect()

    async def _keepalive_loop(self):
        try:
            while not self._closing:
                await asyncio.sleep(KEEPALIVE_INTERVAL)
                if self._closing:
                    return
                await self._send_and_wait("keepalive", timeout=10)
                self.ws_counts["keepalives"] += 1
                self.last_keepalive_utc = datetime.now(timezone.utc).isoformat()
        except Exception as err:  # noqa: BLE001 - qualunque errore chiude la sessione
            _LOGGER.debug("Keepalive fallito, connessione considerata interrotta: %s", err)
            self.ws_counts["keepalive_failures"] += 1
            self._drop_session("keepalive_failed")

    # -- cifratura PIN SAI -----------------------------------------------------

    def _sai_accesscode(self) -> str:
        self._sai_counter += 1
        plaintext = f"{self._session_token}:{self.pin}:{self._sai_counter}".encode("utf-8")
        pub = load_pem_public_key(self._public_key_pem.encode("utf-8"))
        ciphertext = pub.encrypt(plaintext, padding.PKCS1v15())
        return base64.b64encode(ciphertext).decode("ascii")

    # -- ciclo di vita -----------------------------------------------------------

    async def connect(self) -> None:
        async with self._connect_lock:
            self._stopped = False
            await self._connect()

    async def _connect(self) -> None:
        """Apre la connessione: session (temporanea) -> attach (definitiva).

        Errori di rete -> ByAlarmConnectionError, credenziali rifiutate ->
        ByAlarmAuthError. Se qualcosa fallisce a meta', socket e task creati
        finora vengono chiusi, cosi' un retry non lascia risorse appese.
        Con il profilo "auto" un attach rifiutato con il profilo installer
        viene ritentato (con una nuova session) con il profilo utente.
        """
        if self.client_profile == CLIENT_PROFILE_AUTO:
            profiles = [CLIENT_PROFILE_INSTALLER, CLIENT_PROFILE_USER]
        else:
            profiles = [self.client_profile]

        for index, profile in enumerate(profiles):
            # chiude eventuali resti di una sessione precedente caduta
            await self._cleanup()
            attach_port = await self._session_phase()
            try:
                await self._attach_phase(attach_port, profile)
            except ByAlarmAuthError as err:
                if index + 1 < len(profiles) and err.code not in NO_PROFILE_FALLBACK_ERRORS:
                    _LOGGER.debug(
                        "Attach rifiutato con il profilo %s (errore %s), riprovo con %s",
                        profile, err.code, profiles[index + 1],
                    )
                    continue
                raise
            self.client_profile_used = profile
            return

    async def _session_phase(self) -> int:
        """Fase "session" su una connessione temporanea, come fa il client ufficiale.

        Restituisce la porta su cui aprire l'attach: il gateway la indica nella
        risposta (communication.ipport). I firmware recenti usano una porta
        dedicata diversa da quella configurata; se la risposta non la contiene
        (o non e' leggibile) si usa la porta configurata, come prima.
        """
        reader1, writer1 = await self._open_ws()
        attach_port = self.port
        try:
            session_msg = {
                "type": "request", "function": "session",
                "source": self.source_uid, "target": self.duid,
                "token": _gen_key(12), "msgid": "1",
                "args": [{"communication": {
                    "ipaddress": self._local_ip(), "ipport": 9999,
                    "communicationmode": 4, "requireencryption": True,
                }}],
                "params": [],
            }
            try:
                writer1.write(_build_ws_frame(json.dumps(session_msg)))
                await asyncio.wait_for(writer1.drain(), timeout=CONNECT_TIMEOUT)
            except OSError as err:
                raise ByAlarmConnectionError(f"invio di 'session' fallito: {err!r}") from err
            try:
                raw = await asyncio.wait_for(self._ws_recv(reader1, writer1), timeout=10)
                attach_port = _session_attach_port(raw, self.port)
            except Exception:  # noqa: BLE001 - risposta assente o illeggibile: porta configurata
                pass
        finally:
            writer1.close()
        if attach_port != self.port:
            _LOGGER.debug("Attach sulla porta indicata dalla session: %s", attach_port)
        return attach_port

    async def _attach_phase(self, attach_port: int, profile: str) -> None:
        """Nuova connessione per l'attach vero e proprio, con il profilo indicato."""
        client_tag, protocol_version = CLIENT_PROFILES[profile]
        self._reader, self._writer = await self._open_ws(attach_port)
        self._closing = False
        self._msgid_counter = 0
        self.ws_sessions += 1
        if self.push_enabled:
            self.subscription_status = "waiting"
            self.subscription_session = None
            self.subscription_fallback = False
            self.extended_error = None
            self.subscription_targets.clear()
            self.subscription_error = None
        try:
            self._reader_task = asyncio.create_task(self._reader_loop())

            attach_args = [{
                "credential": {
                    "username": self.username,
                    "useruid": self.useruid,
                    "password": self.device_password,
                },
                "clientinfo": {
                    "manufacturertag": MANUFACTURER_TAG,
                    "clienttag": client_tag,
                    "sfmodelversion": SF_MODEL_VERSION,
                    "lang": "it",
                    "protocolversion": protocol_version,
                },
                "communication": {"ipaddress": self.host},
            }]
            try:
                resp = await self._send_and_wait("attach", args=attach_args)
            except ByAlarmError as err:
                raise ByAlarmAuthError(
                    f"Attach rifiutato dal gateway (errore {err.code})", code=err.code
                ) from err

            if self._closing:
                raise ByAlarmConnectionError("Connection closed during attach")
            try:
                result = resp["result"][0]
                self._session_token = result["token"]
                self._public_key_pem = result["secureinfo"]["publickey"]
            except (KeyError, IndexError, TypeError) as err:
                raise ByAlarmConnectionError("Malformed attach response") from err
            self._sai_counter = 0
            self.connected = True
            self.ws_counts["attachments"] += 1
            self.last_connected_utc = datetime.now(timezone.utc).isoformat()

            self._keepalive_task = asyncio.create_task(self._keepalive_loop())
        except BaseException:
            await self._cleanup()
            raise

    async def _cleanup(self) -> None:
        self._drop_session()
        tasks = [task for task in (self._reader_task, self._keepalive_task) if task]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._reader_task = self._keepalive_task = None
        self._writer = self._reader = None

    async def disconnect(self) -> None:
        self._stopped = True
        async with self._connect_lock:
            await self._cleanup()

    async def ensure_connected(self) -> None:
        async with self._connect_lock:
            if self._stopped:
                raise ByAlarmConnectionError("Client stopped")
            if not self.connected:
                self.ws_counts["reconnect_attempts"] += 1
                await self._connect()
                self.ws_counts["reconnections"] += 1

    @staticmethod
    def _local_ip() -> str:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        except Exception:  # noqa: BLE001
            return "0.0.0.0"
        finally:
            s.close()

    # -- API pubblica --------------------------------------------------------------

    async def async_get_status(self) -> SystemStatus:
        await self.ensure_connected()
        session = self.ws_sessions

        def check_session():
            if not self.connected or self.ws_sessions != session:
                raise ByAlarmConnectionError("Session changed during discovery")

        await self._send_and_wait("sfdiscovery", args=[{"sfcategory": "ConfGateway"}])
        await asyncio.sleep(0.3)
        check_session()
        await self._send_and_wait("sfdiscovery", args=[{"sfcategory": "InfoGateway"}])
        await asyncio.sleep(0.3)
        check_session()

        blocks = await self._sai_discovery()
        check_session()
        status = self._parse_sai_discovery(blocks)
        # stesso meccanismo register/changestatus su SAIG originale e By-alarm Plus: si chiedono
        # solo i campi trovati nella discovery; se il gateway rifiuta, resta il polling
        if self.subscription_status == "waiting":
            await self._register_subscription(blocks)
            check_session()
        return status

    async def _sai_discovery(self, optional: bool = False) -> list:
        resp = await self._send_and_wait(
            "sfdiscovery",
            args=[{"sfcategory": "Sai"}],
            params=[{"accesscode": self._sai_accesscode(), "idambient": [], "withvalues": True}],
            optional=optional,
        )
        return resp["result"]

    async def async_get_areas(self) -> list[AreaStatus]:
        """Read the alarm section alone, on the current session: one request instead of three.

        Unlike the full read, no answer does not drop the session.
        """
        return self._parse_sai_discovery(await self._sai_discovery(optional=True)).areas

    async def _register_subscription(self, blocks: list) -> None:
        """Retry the proven subset only after an explicit extended registration rejection."""
        baseline: dict[int, list[str]] = {}
        self.subscription_session = self.ws_sessions
        for block in blocks:
            kind, key = block.get("sstype"), block.get("idsf")
            if type(key) is not int or kind not in SUBSCRIPTION_FIELDS:
                continue
            fields = [name for name in SUBSCRIPTION_FIELDS[kind]
                      if any(e.get("sfetype") == name for e in block.get("elements", []))]
            if fields:
                self.subscription_targets[key] = fields
                basic = [name for name in fields if name in BASE_SUBSCRIPTION_FIELDS.get(kind, ())]
                if basic:
                    baseline[key] = basic
        if not self.subscription_targets:
            self.subscription_status = "no_targets"
            return
        await self._register_targets()
        if self.subscription_status == "rejected" and self.connected and baseline and baseline != self.subscription_targets:
            self.subscription_fallback = True
            self.extended_error = self.subscription_error
            self.subscription_error = None
            self.subscription_targets = baseline
            await self._register_targets()

    async def _register_targets(self) -> None:
        session = self.ws_sessions
        self.ws_counts["registration_attempts"] += 1
        self.subscription_status = "pending"
        args = [{"idsf": key, "sfetype": fields} for key, fields in self.subscription_targets.items()]
        try:
            reply = await self._send_and_wait("register", args=args, timeout=5)
        except asyncio.CancelledError:
            if session == self.ws_sessions:
                self.subscription_status = "waiting"
                self.subscription_session = None
                self.subscription_targets.clear()
            raise
        except ByAlarmError as err:
            if session != self.ws_sessions:
                raise ByAlarmConnectionError("Session changed during registration") from err
            self.subscription_status = "rejected"
            self.subscription_error = err.code if type(err.code) is int else None
        except ByAlarmConnectionError:
            if session != self.ws_sessions:
                raise
            self.subscription_status = "no_reply"
            if not self.connected:
                raise
        else:
            if session != self.ws_sessions:
                raise ByAlarmConnectionError("Session changed during registration")
            accepted = (
                reply.get("type") == "response" and reply.get("function") == "register"
                and type(reply.get("error")) is int and reply["error"] == 0
            )
            self.subscription_status = "accepted" if accepted else "unexpected_reply"
            if accepted:
                self.ws_counts["registrations"] += 1

    def is_subscription_change(self, message: dict) -> bool:
        """Check session and direction before processing a notification."""
        return (
            self.subscription_session == self.ws_sessions
            and self.subscription_status in ("pending", "accepted", "no_reply", "unexpected_reply")
            and message.get("type") == "request"
            and message.get("function") == "changestatus"
            and message.get("source") == self.duid
            and message.get("target") == self.source_uid
        )

    async def _ack_change_if_required(self, message: dict) -> None:
        if not self.is_subscription_change(message):
            return
        params = message.get("params")
        key = message.get("msgid")
        if not (isinstance(params, list) and len(params) == 1 and isinstance(params[0], dict)
                and params[0].get("requiredresp") is True and type(key) in (str, int)
                and self._writer and self._session_token):
            return
        response = {
            "type": "response", "function": "changestatus", "msgid": key,
            "source": self.source_uid, "target": self.duid, "token": self._session_token,
            "error": 0, "result": [],
        }
        self._writer.write(_build_ws_frame(json.dumps(response)))
        await asyncio.wait_for(self._writer.drain(), timeout=REQUEST_TIMEOUT)
        self.subscription_acks += 1

    def _parse_sai_discovery(self, blocks: list) -> SystemStatus:
        def get_elem(elements, sfetype):
            for e in elements:
                if e.get("sfetype") == sfetype:
                    return e.get("value")
            return None

        status = SystemStatus(
            maintenance=False, area_armed=False, area_alarm=False,
            area_alarm_memory=False, zone_mask=False, zone_tamper=False,
            device_tamper_alarm=False, device_tamper_alarm_memory=False,
        )

        reset_seen = False
        for block in blocks:
            sstype = block.get("sstype")
            elements = block.get("elements", [])
            # By-alarm Plus: il gateway usa "SS_SaiPlant_All_Saig2" e "SS_Area_Saig2" al posto di
            # "SS_Service_Saig" e "SS_Area". SS_SaiPlant_All_Saig2 contiene solo comandi (MuteAll,
            # MemResetAll): gli stati generali stanno in ControlUnitAnomalies, Keyboard ed Expansion.
            if sstype == "SS_SaiPlant_All_Saig2":
                status.saig2 = True
                for element in elements or ():
                    if not isinstance(element, dict) or element.get("sfetype") != "SFE_Cmd_MemResetAll":
                        continue
                    # Duplicate descriptors make the target ambiguous.
                    if reset_seen:
                        status.memory_reset_target = None
                        status.memory_reset_all_enabled = None
                        break
                    reset_seen = True
                    target = block.get("idsf")
                    if type(target) is int and target > 0:
                        status.memory_reset_target = target
                    status.memory_reset_all_enabled = parse_gateway_bool(element.get("enable"))

            elif sstype == "SS_SaiPlant_ControlUnitAnomalies":
                status.saig2 = True
                status.anomalies_idsf = block.get('idsf')
                status.anomalies = {e.get("sfetype"): e.get("value") for e in elements
                                    if str(e.get("sfetype", "")).startswith("SFE_State_")}

            elif sstype == "SS_SaiPlant_MobileCommunicator":
                key = block.get("idsf")
                if type(key) is int:
                    status.communicator_batteries[key] = _battery_percentage(
                        get_elem(elements, "SFE_State_DeviceBatteryLevel")
                    )

            elif sstype == "SS_ByalarmCommand_Saig2":
                status.lines.append(ActivationLine(
                    idsf=block.get("idsf"),
                    name=block.get("name", ""),
                    on_off=get_elem(elements, "SFE_State_OnOff") or "",
                    trigger=get_elem(elements, "SFE_State_Trigger") or "",
                ))

            elif sstype in ("SS_SaiPlant_Keyboard", "SS_SaiPlant_Expansion"):
                status.devices.append(DeviceStatus(
                    idsf=block.get("idsf"),
                    name=block.get("name", ""),
                    kind="keyboard" if sstype == "SS_SaiPlant_Keyboard" else "expansion",
                    tamper=get_elem(elements, "SFE_State_DeviceTamper") or "",
                ))

            elif sstype == "SS_Service_Saig":
                status.service_idsf = block.get("idsf")
                status.maintenance = get_elem(elements, "SFE_State_Maintenance") == "On"
                status.area_armed = get_elem(elements, "SFE_State_AreaArmed") == "True"
                status.area_alarm = get_elem(elements, "SFE_State_AreaAlarm") == "True"
                status.area_alarm_memory = get_elem(elements, "SFE_State_AreaAlarmMemory") == "True"
                status.zone_mask = get_elem(elements, "SFE_State_ZoneMask") == "True"
                status.zone_tamper = get_elem(elements, "SFE_State_ZoneTamper") == "True"
                status.device_tamper_alarm = get_elem(elements, "SFE_State_DeviceTamperAlarm") == "True"
                status.device_tamper_alarm_memory = get_elem(elements, "SFE_State_DeviceTamperAlarmMemory") == "True"

            elif sstype in ("SS_Area", "SS_Area_Saig2"):
                if sstype == "SS_Area_Saig2":
                    status.saig2 = True
                raw_insert_state = get_elem(elements, "SFE_State_Insert")
                raw_area_status = get_elem(elements, "SFE_State_AreaStatus")
                logical_id = get_elem(elements, "SFE_State_AreaId")
                insert = normalize_insert(raw_insert_state or "Dis")
                try:
                    zone_ids = json.loads(get_elem(elements, "SFE_State_Zones") or "[]")
                except json.JSONDecodeError:
                    zone_ids = []
                try:
                    zone_alarms = json.loads(get_elem(elements, "SFE_State_ZoneAlarm") or "[]")
                except json.JSONDecodeError:
                    zone_alarms = []
                try:
                    insert_modes = {m["mode"]: m for m in json.loads(get_elem(elements, "SFE_AvailableInsertMode") or "[]")
                                    if isinstance(m, dict) and "mode" in m}
                except (json.JSONDecodeError, TypeError):
                    insert_modes = {}
                area_states = _parse_area_states(raw_area_status) if sstype == "SS_Area_Saig2" else []
                status.areas.append(AreaStatus(
                    idsf=block.get("idsf"),
                    name=block.get("name", ""),
                    insert=insert,
                    armed=insert != "Dis",
                    status=get_elem(elements, "SFE_State_Status") or raw_area_status or "",
                    raw_insert_state=raw_insert_state,
                    raw_area_status=raw_area_status,
                    logical_area_id=_logical_area_id(logical_id),
                    zone_alarms=zone_alarms,
                    zone_ids=zone_ids,
                    alarm=sstype == "SS_Area_Saig2" and _saig2_area_alarm(area_states, zone_alarms, insert),
                    insert_modes=insert_modes,
                    exit_time=sstype == "SS_Area_Saig2" and parse_gateway_bool(get_elem(elements, "SFE_State_ExitTimeBuzzer")) is True,
                    exit_known=parse_gateway_bool(get_elem(elements, "SFE_State_ExitTimeBuzzer")) is not None,
                    area_states=area_states,
                ))

            elif sstype == "SS_Zone":
                commands = [e for e in elements or ()
                            if isinstance(e, dict) and e.get("sfetype") == "SFE_Cmd_Inclusion"]
                enabled = None
                if not commands:
                    flag = "no_command"
                elif len(commands) != 1:
                    flag = "unrecognized"
                elif "enable" not in commands[0]:
                    flag = "absent"
                else:
                    enabled = parse_gateway_bool(commands[0]["enable"])
                    flag = {True: "true", False: "false", None: "unrecognized"}[enabled]
                status.inclusion_flags[flag] += 1
                status.zones.append(ZoneStatus(
                    idsf=block.get("idsf"),
                    name=block.get("name", ""),
                    zone_id=int(get_elem(elements, "SFE_State_ZoneId") or 0),
                    opened=parse_gateway_bool(get_elem(elements, "SFE_State_Opened")) is True,
                    opening_known=parse_gateway_bool(get_elem(elements, "SFE_State_Opened")) is not None,
                    tamper=get_elem(elements, "SFE_State_Tamper") == "True",
                    mask=get_elem(elements, "SFE_State_Mask") == "True",
                    excluded=parse_gateway_bool(get_elem(elements, "SFE_State_Excluded")) is True,
                    exclusion_known=parse_gateway_bool(get_elem(elements, "SFE_State_Excluded")) is not None,
                    timed=get_elem(elements, "SFE_State_Timed") == "True",
                    alarm_info=get_elem(elements, "SFE_State_AlarmInfo") or "",
                    inclusion_enabled=enabled,
                    armed=parse_gateway_bool(get_elem(elements, "SFE_State_Armed")),
                ))

        if status.saig2:
            status.area_alarm = any(a.alarm for a in status.areas)
            # sulla Plus la memoria d'allarme e' per zona: SFE_State_AlarmInfo Idle / Alarm / Memory
            status.area_alarm_memory = any(z.alarm_info == ZONE_ALARM_MEMORY for z in status.zones) or any(
                AREA_STATE_MEMORY in a.area_states for a in status.areas)
        return status

    async def _do_area_action(self, idsf: int, sfetype: str, value: str) -> None:
        await self.ensure_connected()
        code = self._sai_accesscode()
        await self._send_and_wait(
            "doaction",
            args=[{"idsf": idsf, "sfetype": sfetype, "value": value}],
            params=[{"accesscode": code}],
        )

    async def async_reset_alarm_memory(self, target: int, area_id: int) -> None:
        """VIEW sends a JSON array encoded as a string to the global block."""
        if type(area_id) is not int or area_id <= 0:
            raise ValueError("Invalid logical area ID")
        if not self.connected:
            raise ByAlarmConnectionError("Gateway disconnected")
        code = self._sai_accesscode()
        attempt = {"variant": "logical_area_list",
                   "outcome": "unknown"}
        self.last_memory_reset = attempt
        try:
            reply = await self._send_and_wait(
                "doaction", args=[{"idsf": target, "sfetype": "SFE_Cmd_MemResetAll", "value": json.dumps([area_id])}],
                params=[{"accesscode": code}],
            )
        except ByAlarmError as err:
            attempt.update(outcome="rejected", error_code=err.code)
            raise
        if reply.get("type") != "response" or reply.get("function") != "doaction":
            raise ByAlarmConnectionError("Unexpected reset reply")
        attempt["outcome"] = "acknowledged"

    async def async_arm(self, mode: str, area_idsf: int) -> None:
        if mode not in ARM_COMMANDS:
            raise ValueError(f"mode deve essere uno tra {list(ARM_COMMANDS)}")
        sfetype, value = ARM_COMMANDS[mode]
        await self._do_area_action(area_idsf, sfetype, value)

    async def async_disarm(self, area_idsf: int) -> None:
        sfetype, value = DISARM_COMMAND
        await self._do_area_action(area_idsf, sfetype, value)

    async def async_insert_saig2(self, area_idsf: int, mode: str, special: bool = False, *, inhibit: bool = False) -> None:
        """By-alarm Plus: inserisce ("Tot", "ParA".."ParD") o disinserisce ("Dis") un'area."""
        value = json.dumps({"mode": mode, "special": special, "forced": False, "inhibitZones": inhibit},
                           separators=(",", ":"))
        await self._do_area_action(area_idsf, SAIG2_INSERT_COMMAND, value)
