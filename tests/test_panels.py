"""Prove della logica dei pannelli multi-area, con controfigure minime delle classi di Home Assistant."""
import asyncio
import enum
import itertools
import json
import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "custom_components", "byalarm_saig")


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


# --- controfigure di homeassistant ---------------------------------------------------------
class AlarmControlPanelState(str, enum.Enum):
    DISARMED = "disarmed"; ARMED_AWAY = "armed_away"; ARMED_HOME = "armed_home"
    ARMED_VACATION = "armed_vacation"; ARMED_CUSTOM_BYPASS = "armed_custom_bypass"
    ARMED_NIGHT = "armed_night"; TRIGGERED = "triggered"; ARMING = "arming"; DISARMING = "disarming"


class HomeAssistantError(Exception):
    def __init__(self, *args, translation_domain=None, translation_key=None, translation_placeholders=None):
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders


class AlarmControlPanelEntityFeature(enum.IntFlag):
    ARM_HOME = 1; ARM_AWAY = 2; ARM_NIGHT = 4; ARM_VACATION = 8; ARM_CUSTOM_BYPASS = 16


class CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator

    def __class_getitem__(cls, item):
        return cls

    @property
    def available(self):
        return True

    def async_write_ha_state(self):
        pass

    def _handle_coordinator_update(self):
        pass


class DataUpdateCoordinator:
    def __init__(self, *a, **k):
        pass

    def __class_getitem__(cls, item):
        return cls


for name in ("homeassistant", "homeassistant.components", "homeassistant.helpers"):
    _mod(name)
_mod("homeassistant.components.alarm_control_panel", AlarmControlPanelEntity=object,
     AlarmControlPanelEntityFeature=AlarmControlPanelEntityFeature, AlarmControlPanelState=AlarmControlPanelState)
_mod("homeassistant.config_entries", ConfigEntry=object)
_mod("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
_mod("homeassistant.exceptions", ConfigEntryAuthFailed=Exception, ConfigEntryNotReady=Exception,
     HomeAssistantError=HomeAssistantError)
_mod("homeassistant.helpers.device_registry", DeviceInfo=dict)
_mod("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
_mod("homeassistant.helpers.update_coordinator", CoordinatorEntity=CoordinatorEntity,
     DataUpdateCoordinator=DataUpdateCoordinator, UpdateFailed=Exception)

# --- carico il pacchetto dell'integrazione ------------------------------------------------------
pkg = types.ModuleType("byalarm_saig"); pkg.__path__ = [PKG]; sys.modules["byalarm_saig"] = pkg


def _load(sub):
    spec = importlib.util.spec_from_file_location(f"byalarm_saig.{sub}", os.path.join(PKG, f"{sub}.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules[f"byalarm_saig.{sub}"] = m
    spec.loader.exec_module(m)
    return m


partials = _load("partial_modes")
api = _load("api"); const = _load("const"); coord_mod = _load("coordinator"); acp = _load("alarm_control_panel")
S = AlarmControlPanelState


# modi ammessi come li manda il gateway a un codice utente con permessi di comando
MODES_DIS_TOT = ('[{"forcedAllowed":false,"inhibitZonesAllowed":false,"mode":"Dis","specialAllowed":false},'
                 '{"forcedAllowed":false,"inhibitZonesAllowed":false,"mode":"Tot","specialAllowed":true}]')


def area(idsf, name, insert, zones, zone_alarm="[]", modes="[]", exit_time="False", area_status="[]"):
    return {"sstype": "SS_Area_Saig2", "idsf": idsf, "name": name, "elements": [
        {"sfetype": "SFE_State_Insert", "value": insert}, {"sfetype": "SFE_State_Zones", "value": zones},
        {"sfetype": "SFE_State_ZoneAlarm", "value": zone_alarm},
        {"sfetype": "SFE_State_ExitTimeBuzzer", "value": exit_time},
        {"sfetype": "SFE_State_AreaStatus", "value": area_status},
        {"sfetype": "SFE_AvailableInsertMode", "value": modes}, {"sfetype": "SFE_Cmd_Insert", "value": ""}]}


def zone(idsf, zid, name, opened=False, alarm_info="Idle"):
    return {"sstype": "SS_Zone", "idsf": idsf, "name": name, "elements": [
        {"sfetype": "SFE_State_ZoneId", "value": str(zid)}, {"sfetype": "SFE_State_Opened", "value": str(opened)},
        {"sfetype": "SFE_State_AlarmInfo", "value": alarm_info}]}


def status(blocks):
    c = api.ByAlarmClient(host="x", username="x", useruid="x", duid="x", device_password="x", source_uid="x", pin="x")
    return c._parse_sai_discovery(blocks)


class FakeCoord:
    async def async_refresh(self):
        pass

    last_update_success = True

    async def async_wait_for_zone_open(self, zone_ids):
        return set()

    def __init__(self, data, area_idsf):
        self.data = data; self.area_idsf = area_idsf; self.calls = []
        self.arming_attempts = []

    async def async_arm(self, mode, area_idsf=None):
        self.calls.append(("arm", mode, area_idsf))

    async def async_disarm(self, area_idsf=None):
        self.calls.append(("disarm", area_idsf))


class FailingCoord(FakeCoord):
    async def async_arm(self, mode, area_idsf=None):
        raise api.ByAlarmError(11, "doaction")


class Entry:
    options = {}
    data = {const.CONF_DUID: "TESTDUID000001"}
    title = "Vimar By-alarm"
    entry_id = "e1"


def setup(data, first_idsf, options=None):
    coord = FakeCoord(data, first_idsf)
    hass = types.SimpleNamespace(data={const.DOMAIN: {"e1": coord}})
    out = []
    entry = Entry()
    entry.options = options or {}
    asyncio.run(acp.async_setup_entry(hass, entry, out.extend))
    return coord, out


PLUS = [area(21001, "Area A", "Tot", "[1,2]"), area(21002, "Area B", "Tot", "[3,4]"),
        area(21003, "Area C", "Dis", "[4]"),
        zone(22001, 1, "Zona 1", opened=True), zone(22003, 3, "Zona 3"), zone(22004, 4, "Zona 4", opened=True)]


class FakeTask:
    def __init__(self):
        self.cancelled = False

    def done(self):
        return self.cancelled

    def cancel(self):
        self.cancelled = True


def new_coord(data, started):
    """Coordinatore senza HA: i task di conferma passano dalla config entry (cancellati allo scaricamento)."""
    co = coord_mod.ByAlarmCoordinator.__new__(coord_mod.ByAlarmCoordinator)
    co._insert_versions = {}
    co.last_update_success = True
    co.data, co.hass, co._confirm_targets, co._confirm_task = data, object(), {}, None

    def create_task(hass, coro, name):
        started.append(name)
        coro.close()
        return FakeTask()
    co.config_entry = types.SimpleNamespace(async_create_background_task=create_task)
    return co


class TestPanels(unittest.TestCase):
    def test_un_pannello_per_area_con_nomi_e_id(self):
        _, ents = setup(status(PLUS), 21001)
        self.assertEqual([e._attr_name for e in ents], ["Area A", "Area B", "Area C"])
        self.assertEqual(ents[0]._attr_unique_id, "TESTDUID000001_area_21001")  # uguale all'originale

    def test_stati(self):
        _, ents = setup(status(PLUS), 21001)
        self.assertEqual([e.alarm_state for e in ents], [S.ARMED_AWAY, S.ARMED_AWAY, S.DISARMED])

    def test_allarme_solo_nell_area_giusta(self):
        blocks = [area(21001, "Area A", "Tot", "[1,2]", zone_alarm="[1]"), area(21002, "Area B", "Tot", "[3,4]")]
        _, ents = setup(status(blocks), 21001)
        self.assertEqual([e.alarm_state for e in ents], [S.TRIGGERED, S.ARMED_AWAY])

    def test_zone_filtrate_per_area(self):
        _, ents = setup(status(PLUS), 21001)
        self.assertEqual(ents[0].extra_state_attributes["zone_aperte"], ["Zona 1"])
        self.assertEqual(ents[2].extra_state_attributes["zone_aperte"], ["Zona 4"])

    def test_plus_senza_permessi_sola_lettura(self):
        coord, ents = setup(status(PLUS), 21001)  # codice senza permessi: nessun modo ammesso
        self.assertEqual([int(e.supported_features) for e in ents], [0, 0, 0])
        with self.assertRaises(HomeAssistantError):
            asyncio.run(ents[1].async_alarm_arm_away())
        with self.assertRaises(HomeAssistantError):
            asyncio.run(ents[2].async_alarm_disarm())
        self.assertEqual(coord.calls, [])  # niente mandato al gateway

    def test_plus_con_permessi_comandi_all_area_giusta(self):
        blocks = [area(21001, "Area A", "Tot", "[1,2]", modes=MODES_DIS_TOT),
                  area(21002, "Area B", "Dis", "[3,4]", modes=MODES_DIS_TOT)]
        coord, ents = setup(status(blocks), 21001)
        F = AlarmControlPanelEntityFeature
        self.assertEqual([e.supported_features for e in ents], [F.ARM_AWAY, F.ARM_AWAY])
        asyncio.run(ents[1].async_alarm_arm_away())
        asyncio.run(ents[0].async_alarm_disarm())
        self.assertEqual(coord.calls, [("arm", "Tot", 21002), ("disarm", 21001)])
        with self.assertRaises(HomeAssistantError):  # nessun "Int" sulla Plus
            asyncio.run(ents[1].async_alarm_arm_home())
        self.assertEqual(len(coord.calls), 2)

    def test_saig2_diagnostics_preserve_unknown_state_and_raw_status(self):
        block = area(21001, "A", "Unmapped", "[1]", modes=MODES_DIS_TOT, area_status="[Memory]")
        block["elements"].append({"sfetype": "SFE_State_Status", "value": "Other"})
        _, (panel,) = setup(status([block]), 21001)
        self.assertIsNone(panel.alarm_state)
        attrs = panel.extra_state_attributes
        self.assertEqual(attrs["raw_insert_state"], "Unmapped")
        self.assertEqual(attrs["available_insert_modes"], ["Dis", "Tot"])
        self.assertEqual(attrs["raw_area_status"], "[Memory]")
        self.assertEqual(attrs["stato_area"], ["Memory"])

    def test_saig2_diagnostics_do_not_substitute_missing_values(self):
        block = area(21001, "A", "", "[]")
        block["elements"] = [e for e in block["elements"] if e["sfetype"] != "SFE_State_AreaStatus"]
        _, (panel,) = setup(status([block]), 21001)
        attrs = panel.extra_state_attributes
        self.assertEqual(attrs["raw_insert_state"], "")
        self.assertIsNone(attrs["raw_area_status"])
        self.assertEqual(attrs["available_insert_modes"], [])

    def test_every_partial_assignment_round_trip(self):
        defaults = partials.DEFAULT_MODES
        for permutation in itertools.permutations(defaults.values()):
            mapping = partials.assign_modes(defaults, dict(zip(defaults, permutation)))
            self.assertEqual(tuple(mapping.values()), permutation)
            for key, state in mapping.items():
                with self.subTest(mapping=mapping, partial=key):
                    modes = json.dumps([{"mode": key}])
                    data = status([area(21001, "A", key, "[1]", modes=modes)])
                    coord, (panel,) = setup(data, 21001, {partials.CONF_PARTIAL_MODES: mapping})
                    self.assertEqual(panel.alarm_state, S(state))
                    self.assertEqual(panel.extra_state_attributes["partial_mode_mapping"], mapping)
                    suffix = state.removeprefix("armed_")
                    flag = getattr(AlarmControlPanelEntityFeature, "ARM_" + suffix.upper())
                    self.assertEqual(panel.supported_features, flag)
                    asyncio.run(getattr(panel, "async_alarm_arm_" + suffix)())
                    self.assertEqual(coord.calls, [("arm", key, 21001)])
                    panel._handle_coordinator_update()
                    self.assertEqual(panel.alarm_state, S(state))

    def test_partial_options_and_area_permissions(self):
        data = status([area(21001, "A", "Dis", "[1]", modes='[{"mode":"ParC"}]'),
                       area(21002, "B", "Dis", "[2]", modes='[{"mode":"ParA"}]')])
        self.assertEqual(partials.available_partials(data), ["ParA", "ParC"])
        mapping = partials.assign_modes(partials.DEFAULT_MODES, {"ParA": "armed_home"})
        self.assertEqual(mapping["ParB"], "armed_night")
        coord, (first, second) = setup(data, 21001, {partials.CONF_PARTIAL_MODES: mapping})
        with self.assertRaises(HomeAssistantError):
            asyncio.run(first.async_alarm_arm_home())
        asyncio.run(second.async_alarm_arm_home())
        self.assertEqual(coord.calls, [("arm", "ParA", 21002)])
        for changes in ({"ParA": "armed_home", "ParC": "armed_home"}, {"ParA": "armed_away"}):
            with self.assertRaises(ValueError):
                partials.assign_modes(mapping, changes)

    def test_partial_a_read_only_and_other_partials(self):
        for mode, expected in (("ParA", S.ARMED_NIGHT), ("ParB", S.ARMED_HOME),
                               ("ParC", S.ARMED_VACATION), ("ParD", S.ARMED_CUSTOM_BYPASS)):
            with self.subTest(mode=mode):
                coord, (panel,) = setup(status([area(21001, "A", mode, "[1]")]), 21001)
                self.assertEqual(panel.alarm_state, expected)
                self.assertEqual(panel.supported_features, 0)
                with self.assertRaises(HomeAssistantError):
                    asyncio.run(panel.async_alarm_arm_night())
                self.assertEqual(coord.calls, [])

    def test_partial_a_permissions_and_confirmation(self):
        blocks = [
            area(21001, "A", "Dis", "[1]", modes=MODES_DIS_TOT),
            area(21002, "B", "Dis", "[2]", modes='[{"mode":"ParA"}]'),
            area(21003, "C", "Dis", "[3]", modes='[{"mode":"Tot"},{"mode":"ParA"}]'),
        ]
        coord, (first, second, third) = setup(status(blocks), 21001)
        F = AlarmControlPanelEntityFeature
        self.assertEqual(first.supported_features, F.ARM_AWAY)
        self.assertEqual(second.supported_features, F.ARM_NIGHT)
        self.assertEqual(third.supported_features, F.ARM_AWAY | F.ARM_NIGHT)
        with self.assertRaises(HomeAssistantError):
            asyncio.run(first.async_alarm_arm_night())
        asyncio.run(second.async_alarm_arm_night())
        self.assertEqual(coord.calls, [("arm", "ParA", 21002)])
        second._handle_coordinator_update()
        self.assertEqual(second.alarm_state, S.ARMING)
        blocks[1] = area(21002, "B", "ParA", "[2]")
        coord.data = status(blocks)
        second._handle_coordinator_update()
        self.assertEqual(second.alarm_state, S.ARMED_NIGHT)

    def test_dialog_marker_is_opt_in(self):
        data = status([area(10, "A", "Dis", "[1]")])
        data.memory_reset_all_enabled = True
        _, (panel,) = setup(data, 10)
        self.assertNotIn("memory_reset_all_enabled", panel.extra_state_attributes)
        self.assertNotIn("byalarm_extended_dialog", panel.extra_state_attributes)
        _, (panel,) = setup(data, 10, {"extended_dialog": True, "exit_delay_seconds": 75})
        self.assertTrue(panel.extra_state_attributes["byalarm_extended_dialog"])
        self.assertTrue(panel.extra_state_attributes["memory_reset_all_enabled"])
        self.assertEqual(panel.extra_state_attributes["estimated_exit_duration"], 75)

    def test_exit_estimate_poll_after_command_and_early_end(self):
        def snapshot(mode, delay):
            return status([area(10, "A", mode, "[1]", modes=MODES_DIS_TOT, exit_time=delay)])

        coord, (panel,) = setup(snapshot("Dis", "False"), 10, {"exit_delay_seconds": 90})
        asyncio.run(panel.async_alarm_arm_away())
        self.assertNotIn("estimated_exit_end", panel.extra_state_attributes)
        coord.data = snapshot("Tot", "True")
        panel._handle_coordinator_update()
        self.assertEqual(panel.alarm_state, S.ARMING)
        end = panel.extra_state_attributes["estimated_exit_end"]
        self.assertAlmostEqual(end, acp.time.time() + 90, delta=2)
        panel._handle_coordinator_update()
        self.assertEqual(panel.extra_state_attributes["estimated_exit_end"], end)
        coord.data = snapshot("Tot", "False")
        panel._handle_coordinator_update()
        self.assertNotIn("estimated_exit_end", panel.extra_state_attributes)
        self.assertEqual(panel.alarm_state, S.ARMED_AWAY)

    def test_live_exit_per_area_and_reconnect(self):
        def snapshot(delay):
            return status([area(i, str(i), "Tot", "[1]", exit_time=delay) for i in (10, 11)])

        coord, (a, b) = setup(snapshot("False"), 10, {"exit_delay_seconds": 60})
        coord.data = snapshot("True")
        coord.live_exit_starts = {10}
        for panel in (a, b):
            panel._handle_coordinator_update()
        end = a.extra_state_attributes["estimated_exit_end"]
        self.assertNotIn("estimated_exit_end", b.extra_state_attributes)
        a._handle_coordinator_update()
        self.assertEqual(a.extra_state_attributes["estimated_exit_end"], end)
        coord.client = types.SimpleNamespace(ws_sessions=2)
        a._handle_coordinator_update()
        self.assertNotIn("estimated_exit_end", a.extra_state_attributes)
        self.assertEqual(a.alarm_state, S.ARMING)

    def test_split_exit_events_and_disarm(self):
        for first in ("buzzer", "mode"):
            coord, (panel,) = setup(status([area(10, "A", "Dis", "[1]")]), 10,
                                    {"exit_delay_seconds": 60})
            def update(mode, buzzer, live):
                coord.live_exit_starts = {10} if live else set()
                coord.data = status([area(10, "A", mode, "[1]", exit_time=str(buzzer))])
                panel._handle_coordinator_update()
                return panel.extra_state_attributes

            attrs = update("Dis" if first == "buzzer" else "Tot", first == "buzzer", first == "buzzer")
            self.assertNotIn("estimated_exit_end", attrs)
            self.assertIn("estimated_exit_end", update("Tot", True, first == "mode"))
            self.assertNotIn("estimated_exit_end", update("Dis", True, False))
            self.assertNotIn("estimated_exit_end", update("Tot", True, False))

    def test_exit_reload_disabled_or_instant_partial(self):
        for mode, delay, seconds in (("Tot", "True", 60), ("Tot", "True", 0), ("ParA", "False", 60)):
            coord, (panel,) = setup(status([area(10, "A", mode, "[1]", exit_time=delay)]),
                                    10, {"exit_delay_seconds": seconds})
            panel._handle_coordinator_update()
            self.assertNotIn("estimated_exit_end", panel.extra_state_attributes)

    def test_partial_a_state_priority(self):
        for kwargs, expected in (({"exit_time": "True"}, S.ARMING), ({"area_status": "[Burglar]"}, S.TRIGGERED)):
            _, (panel,) = setup(status([area(21001, "A", "ParA", "[1]", **kwargs)]), 21001)
            self.assertEqual(panel.alarm_state, expected)

    def test_stato_in_corso_fino_alla_conferma(self):
        blocks = [area(21001, "Area A", "Dis", "[1,2]", modes=MODES_DIS_TOT)]
        coord, ents = setup(status(blocks), 21001)
        asyncio.run(ents[0].async_alarm_arm_away())
        self.assertEqual(ents[0].alarm_state, S.ARMING)  # comando partito, centrale non ancora aggiornata
        ents[0]._handle_coordinator_update()  # lettura con lo stato vecchio: resta "in corso"
        self.assertEqual(ents[0].alarm_state, S.ARMING)
        coord.data = status([area(21001, "Area A", "Tot", "[1,2]", modes=MODES_DIS_TOT)])
        ents[0]._handle_coordinator_update()  # la centrale conferma
        self.assertEqual(ents[0].alarm_state, S.ARMED_AWAY)

    def test_in_corso_scade_se_la_centrale_non_conferma(self):
        blocks = [area(21001, "Area A", "Tot", "[1,2]", modes=MODES_DIS_TOT)]
        _, ents = setup(status(blocks), 21001)
        asyncio.run(ents[0].async_alarm_disarm())
        self.assertEqual(ents[0].alarm_state, S.DISARMING)
        ents[0]._pending = ("Dis", 0)  # scadenza passata
        ents[0]._handle_coordinator_update()
        self.assertEqual(ents[0].alarm_state, S.ARMED_AWAY)  # torna allo stato vero

    def test_arm_rejection_collects_both_observations(self):
        data = status([area(10, "A", "Dis", "[1,2,3,4]", modes='[{"mode":"ParA"}]'),
                       area(11, "B", "Dis", "[5]"), zone(20, 1, "Study PIR", True),
                       zone(21, 2, "Window"), zone(22, 3, "Excluded", True),
                       zone(23, 4, "Window"), zone(24, 5, "Other", True)])
        data.zones[2].excluded = True
        coord, (panel, _) = setup(data, 10)

        async def reject(*args):
            data.zones[0].opened = False
            data.zones[1].opened = True
            data.zones[3].opened = True
            raise api.ByAlarmError(23, "doaction")

        coord.async_arm = reject
        with self.assertRaises(HomeAssistantError) as caught:
            asyncio.run(panel.async_alarm_arm_night())
        err = caught.exception
        self.assertEqual(err.translation_domain, const.DOMAIN)
        self.assertEqual(err.translation_key, "arm_rejected_active_zones")
        self.assertEqual(err.translation_placeholders, {"zones": "Study PIR, Window"})
        self.assertIsNone(panel._pending)
        self.assertEqual(err.__cause__.code, 23)

    def test_arm_rejection_generic_and_unrelated_errors(self):
        for ids, opened, success in (("[]", True, True), ("[1]", False, True), ("[1]", True, False)):
            coord, (panel,) = setup(status([area(10, "A", "Dis", ids, modes=MODES_DIS_TOT),
                                            zone(20, 1, "Study PIR", opened)]), 10)
            coord.last_update_success = success

            async def reject(*args):
                raise api.ByAlarmError(23, "doaction")

            coord.async_arm = coord.async_disarm = reject
            with self.assertRaises(HomeAssistantError) as caught:
                asyncio.run(panel.async_alarm_arm_away())
            self.assertEqual(caught.exception.translation_key, "arm_rejected")
            self.assertEqual(caught.exception.translation_placeholders, {})
            with self.assertRaises(api.ByAlarmError):
                asyncio.run(panel.async_alarm_disarm())

    def test_arm_rejection_translations(self):
        for path in ("strings.json", "translations/it.json", "translations/en.json"):
            with open(os.path.join(PKG, path), encoding="utf-8") as file:
                errors = json.load(file)["exceptions"]
            self.assertIn("23", errors["arm_rejected"]["message"])
            self.assertIn("PIR", errors["arm_rejected_active_zones"]["message"].format(zones="PIR"))

    def test_comando_rifiutato_niente_in_corso(self):
        blocks = [area(21001, "Area A", "Dis", "[1,2]", modes=MODES_DIS_TOT)]
        data = status(blocks)
        coord = FailingCoord(data, 21001)
        hass = types.SimpleNamespace(data={const.DOMAIN: {"e1": coord}})
        ents = []
        asyncio.run(acp.async_setup_entry(hass, Entry(), ents.extend))
        with self.assertRaises(api.ByAlarmError):
            asyncio.run(ents[0].async_alarm_arm_away())
        self.assertEqual(ents[0].alarm_state, S.DISARMED)

    def test_plus_niente_attributi_sempre_falsi(self):
        _, ents = setup(status(PLUS), 21001)
        attrs = ents[0].extra_state_attributes
        for k in ("manutenzione", "tamper_zona", "tamper_dispositivo"):
            self.assertNotIn(k, attrs)  # sulla Plus questi campi non esistono
        self.assertFalse(attrs["allarme_in_memoria"])  # questo invece si', calcolato dalle zone

    def test_plus_allarme_in_memoria_per_area(self):
        blocks = [area(21001, "Area A", "Dis", "[1,2]"), area(21002, "Area B", "Dis", "[3]"),
                  zone(22001, 1, "Zona 1"), zone(22002, 2, "Zona 2", alarm_info="Memory"), zone(22003, 3, "Zona 3")]
        _, ents = setup(status(blocks), 21001)
        self.assertEqual((ents[0].extra_state_attributes["allarme_in_memoria"],
                          ents[0].extra_state_attributes["zone_in_memoria"]), (True, ["Zona 2"]))
        self.assertEqual((ents[1].extra_state_attributes["allarme_in_memoria"],
                          ents[1].extra_state_attributes["zone_in_memoria"]), (False, []))
        self.assertEqual([e.alarm_state for e in ents], [S.DISARMED, S.DISARMED])  # memoria non e' allarme in corso

    def test_plus_tempo_di_uscita(self):
        blocks = [area(21001, "Area A", "Tot", "[1]"), area(21002, "Area B", "Tot", "[2]")]
        _, ents = setup(status(blocks), 21001)
        ents[0].coordinator.exit_unknown = {21001}  # appena inserita, tempo di uscita non ancora noto
        self.assertEqual([e.alarm_state for e in ents], [S.ARMING, S.ARMED_AWAY])
        ents[0].coordinator.exit_unknown = set()
        self.assertEqual([e.alarm_state for e in ents], [S.ARMED_AWAY, S.ARMED_AWAY])
        blocks = [area(21001, "Area A", "Tot", "[1]", exit_time="True"), area(21002, "Area B", "Tot", "[2]")]
        _, ents = setup(status(blocks), 21001)
        self.assertEqual([e.alarm_state for e in ents], [S.ARMING, S.ARMED_AWAY])
        self.assertTrue(ents[0].extra_state_attributes["tempo_di_uscita"])

    def test_plus_stato_area(self):
        blocks = [area(21001, "Area A", "Dis", "[1]", area_status='["Memory"]'), area(21002, "Area B", "Tot", "[2]")]
        _, ents = setup(status(blocks), 21001)
        a = ents[0].extra_state_attributes
        self.assertEqual((a["stato_area"], a["allarme_in_memoria"], a["zone_in_memoria"]), (["Memory"], True, []))
        self.assertEqual(ents[1].extra_state_attributes["stato_area"], [])
        self.assertTrue(ents[0].coordinator.data.area_alarm_memory)

    def test_plus_dopo_allarme_e_disinserimento(self):
        # visto il 26/10/2026: dopo il disinserimento ZoneAlarm resta "[6]" e AreaStatus e' "[Memory]" (senza virgolette)
        blocks = [area(21002, "Area B", "Dis", "[6]", zone_alarm="[6]", area_status="[Memory]"),
                  zone(22006, 6, "Zona 6", alarm_info="Memory")]
        _, ents = setup(status(blocks), 21002)
        self.assertEqual(ents[0].alarm_state, S.DISARMED)
        a = ents[0].extra_state_attributes
        self.assertEqual((a["stato_area"], a["allarme_in_memoria"], a["zone_in_memoria"]), (["Memory"], True, ["Zona 6"]))
        self.assertEqual(a["zone_ultimo_allarme"], ["Zona 6"])  # resta finche' la memoria non viene azzerata

    def test_plus_allarme_dallo_stato_area(self):
        cases = [("Tot", "[Burglar]", "[6]", S.TRIGGERED), ("Tot", "[Technical]", "[]", S.TRIGGERED),
                 ("Tot", "[Memory]", "[6]", S.ARMED_AWAY),  # sirena finita, area ancora inserita
                 ("Tot", "[]", "[6]", S.TRIGGERED),  # senza stato dell'area: dall'elenco delle zone
                 ("Dis", "[]", "[6]", S.DISARMED)]
        for insert, st, za, expected in cases:
            _, ents = setup(status([area(21001, "Area A", insert, "[6]", zone_alarm=za, area_status=st)]), 21001)
            self.assertEqual(ents[0].alarm_state, expected, (insert, st, za))

    def test_lettura_stato_area(self):
        f = api._parse_area_states
        self.assertEqual([f(None), f(""), f("[]"), f("[Memory]"), f("[Burglar, Memory]"), f('["Technical"]')],
                         [[], [], [], ["Memory"], ["Burglar", "Memory"], ["Technical"]])

    def test_saig_allarme_solo_dal_campo_generale(self):
        # sulla SAIG originale l'elenco delle zone in allarme dell'area non cambia lo stato (come prima)
        blocks = [{"sstype": "SS_Area", "idsf": 5, "name": "Casa", "elements": [
                      {"sfetype": "SFE_State_Insert", "value": "Tot"}, {"sfetype": "SFE_State_ZoneAlarm", "value": "[3]"}]},
                  {"sstype": "SS_Service_Saig", "elements": [{"sfetype": "SFE_State_AreaAlarm", "value": "False"},
                                                              {"sfetype": "SFE_State_Maintenance", "value": "On"}]}]
        _, ents = setup(status(blocks), 5)
        self.assertEqual(ents[0].alarm_state, S.ARMED_AWAY)
        self.assertTrue(ents[0].extra_state_attributes["manutenzione"])

    def test_area_unica_tutte_le_zone(self):
        # con una sola area gli attributi elencano tutte le zone, anche quelle fuori da SFE_State_Zones (come l'originale)
        blocks = [area(21001, "Area A", "Tot", "[1]"), zone(22001, 1, "Zona 1"), zone(22003, 3, "Zona 3", opened=True)]
        _, ents = setup(status(blocks), 21001)
        self.assertEqual(ents[0].extra_state_attributes["zone_aperte"], ["Zona 3"])

    def test_area_unica_come_originale(self):
        blocks = [{"sstype": "SS_Area", "idsf": 5, "name": "Casa", "elements": [{"sfetype": "SFE_State_Insert", "value": "Int"}]},
                  {"sstype": "SS_Service_Saig", "elements": [{"sfetype": "SFE_State_AreaAlarm", "value": "False"}]}]
        _, ents = setup(status(blocks), 5)
        self.assertEqual(len(ents), 1)
        self.assertIsNone(ents[0]._attr_name)
        self.assertEqual(ents[0].alarm_state, S.ARMED_HOME)
        for key in ("available_insert_modes", "raw_area_status", "partial_mode_mapping"):
            self.assertNotIn(key, ents[0].extra_state_attributes)
        self.assertEqual(ents[0].extra_state_attributes["raw_insert_state"], "Int")

    def test_saig_comandi_come_originale(self):
        blocks = [{"sstype": "SS_Area", "idsf": 5, "name": "Casa", "elements": [{"sfetype": "SFE_State_Insert", "value": "Dis"}]},
                  {"sstype": "SS_Service_Saig", "elements": [{"sfetype": "SFE_State_AreaAlarm", "value": "False"}]}]
        coord, ents = setup(status(blocks), 5)
        F = AlarmControlPanelEntityFeature
        self.assertEqual(ents[0].supported_features, F.ARM_HOME | F.ARM_AWAY | F.ARM_NIGHT)
        asyncio.run(ents[0].async_alarm_arm_away())
        asyncio.run(ents[0].async_alarm_disarm())
        self.assertEqual(coord.calls, [("arm", "Tot", 5), ("disarm", 5)])
        asyncio.run(ents[0].async_alarm_arm_night())
        self.assertEqual(coord.calls[-1], ("arm", "Par", 5))


class TestStatoInserimentoSaig(unittest.TestCase):
    """SAIG originale: il totale arriva come "On", e un valore nuovo non deve dare unknown."""

    def panel(self, insert):
        blocks = [{"sstype": "SS_Area", "idsf": 5, "name": "Casa",
                   "elements": [{"sfetype": "SFE_State_Insert", "value": insert}]},
                  {"sstype": "SS_Service_Saig", "elements": [
                      {"sfetype": "SFE_State_AreaArmed", "value": "False"}]}]  # resta False anche inserito
        _, ents = setup(status(blocks), 5)
        return ents[0]

    def test_totale_riportato_come_on(self):
        panel = self.panel("On")
        self.assertEqual(panel.alarm_state, S.ARMED_AWAY)
        self.assertEqual(panel.coordinator.data.areas[0].insert, "Tot")
        self.assertEqual(panel.extra_state_attributes["raw_insert_state"], "On")

    def test_valore_sconosciuto_vale_come_inserito(self):
        panel = self.panel("Xyz")
        with self.assertLogs(acp._LOGGER, "WARNING") as logs:
            self.assertEqual(panel.alarm_state, S.ARMED_AWAY)
            self.assertEqual(panel.alarm_state, S.ARMED_AWAY)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("Xyz", logs.output[0])


class TestComandoSaig2(unittest.TestCase):
    def test_immediate_permission_and_pending(self):
        modes_to_test = ("Tot", "ParA", "ParB", "ParC", "ParD")
        for mode in modes_to_test:
            modes = MODES_DIS_TOT.replace("Tot", mode)
            coord, (panel,) = setup(status([area(10, "A", "Dis", "[1]", modes=modes)]), 10)
            self.assertEqual(panel.extra_state_attributes["immediate_insert_modes"], [mode])
            async def arm(target, idsf, *, special):
                coord.calls.append((target, idsf, special))
            coord.async_arm = arm
            for invalid in {"Dis", "ParE", *modes_to_test} - {mode}:
                with self.assertRaises(acp.HomeAssistantError):
                    asyncio.run(panel.async_arm_immediate(invalid))
            coord.last_update_success = False
            with self.assertRaises(acp.HomeAssistantError):
                asyncio.run(panel.async_arm_immediate(mode))
            coord.last_update_success = True
            asyncio.run(panel.async_arm_immediate(mode))
            with self.assertRaises(acp.HomeAssistantError):
                asyncio.run(panel.async_arm_immediate(mode))
            self.assertEqual(coord.calls, [(mode, 10, True)])

    def test_original_saig_rejects_immediate_without_arm_command(self):
        data = status([
            {"sstype": "SS_Area", "idsf": 10, "name": "A", "elements": [
                {"sfetype": "SFE_State_Insert", "value": "Dis"}]},
            {"sstype": "SS_Service_Saig", "elements": []},
        ])
        self.assertFalse(data.saig2)
        coord, (panel,) = setup(data, 10)
        self.assertEqual(panel.alarm_state, S.DISARMED)
        for mode in ("Tot", "ParA", "ParB", "ParC", "ParD"):
            with self.subTest(mode=mode), self.assertRaises(acp.HomeAssistantError):
                asyncio.run(panel.async_arm_immediate(mode))
        self.assertFalse(coord.calls)

    def test_immediate_denied(self):
        for modes, state in [(MODES_DIS_TOT.replace("true", "false"), "Dis"),
                             ('[{"mode":"Tot"}]', "Dis"), (MODES_DIS_TOT, "Tot")]:
            coord, (panel,) = setup(status([area(10, "A", state, "[1]", modes=modes)]), 10)
            with self.assertRaises(acp.HomeAssistantError):
                asyncio.run(panel.async_arm_immediate("Tot"))
            self.assertFalse(coord.calls)

    def test_valore_come_app_view(self):
        c = api.ByAlarmClient(host="x", username="x", useruid="x", duid="x", device_password="x", source_uid="x", pin="x")
        sent = []

        async def fake(idsf, sfetype, value):
            sent.append((idsf, sfetype, value))
        c._do_area_action = fake
        co = new_coord(status(PLUS), [])
        co.client = c
        asyncio.run(co.async_arm("ParA", 21001, inhibit=True))
        self.assertEqual(sent.pop(), (21001, "SFE_Cmd_Insert",
            '{"mode":"ParA","special":false,"forced":false,"inhibitZones":true}'))
        asyncio.run(co.async_arm("ParA", 21001, special=True))
        self.assertEqual(sent.pop(), (21001, "SFE_Cmd_Insert",
            '{"mode":"ParA","special":true,"forced":false,"inhibitZones":false}'))
        asyncio.run(c.async_insert_saig2(21001, "Tot"))
        asyncio.run(c.async_insert_saig2(21001, "Dis"))
        self.assertEqual(sent, [
            (21001, "SFE_Cmd_Insert", '{"mode":"Tot","special":false,"forced":false,"inhibitZones":false}'),
            (21001, "SFE_Cmd_Insert", '{"mode":"Dis","special":false,"forced":false,"inhibitZones":false}')])

    def test_coordinatore_sceglie_il_comando(self):
        sent = []

        class Client:
            async def async_insert_saig2(self, idsf, mode):
                sent.append(("saig2", idsf, mode))

            async def async_arm(self, mode, idsf):
                sent.append(("arm", idsf, mode))

            async def async_disarm(self, idsf):
                sent.append(("disarm", idsf))

        started = []
        for data in (status(PLUS), status([{"sstype": "SS_Area", "idsf": 5, "name": "Casa", "elements": []}])):
            co = new_coord(data, started)
            co.client, co.area_idsf = Client(), 5
            asyncio.run(co.async_arm("Tot", 21001 if data.saig2 else None))
            asyncio.run(co.async_disarm(21001 if data.saig2 else None))
        self.assertEqual(sent, [("saig2", 21001, "Tot"), ("saig2", 21001, "Dis"), ("arm", 5, "Tot"), ("disarm", 5)])
        self.assertEqual(len(started), 4)  # dopo ogni comando parte la conferma con letture ravvicinate

    def test_nuovo_comando_un_solo_ciclo_di_conferma(self):
        # il ciclo precedente viene cancellato e quello nuovo aspetta entrambe le aree
        started = []
        co = new_coord(status(PLUS), started)
        co._start_confirm(21001, "Dis")
        primo = co._confirm_task
        co._start_confirm(21002, "Dis")
        self.assertTrue(primo.cancelled)
        self.assertFalse(co._confirm_task.cancelled)
        self.assertEqual(co._confirm_targets, {21001: "Dis", 21002: "Dis"})
        self.assertEqual(len(started), 2)

    def test_conferma_aspetta_tutte_le_aree(self):
        co = new_coord(status([area(21001, "Area A", "Tot", "[1]"), area(21002, "Area B", "Tot", "[2]")]), [])
        co._confirm_targets = {21001: "Dis", 21002: "Dis"}
        letture = []

        async def refresh():
            letture.append(1)
            if len(letture) == 1:  # prima si disinserisce l'area A, poi la B
                co.data = status([area(21001, "Area A", "Dis", "[1]"), area(21002, "Area B", "Tot", "[2]")])
            if len(letture) == 3:
                co.data = status([area(21001, "Area A", "Dis", "[1]"), area(21002, "Area B", "Dis", "[2]")])
        co.async_refresh = refresh
        sleep = coord_mod.asyncio.sleep
        coord_mod.asyncio.sleep = lambda s: sleep(0)
        try:
            asyncio.run(co._async_confirm())
        finally:
            coord_mod.asyncio.sleep = sleep
        self.assertEqual((len(letture), co._confirm_targets), (3, {}))

    def test_conferma_si_ferma_appena_la_centrale_cambia(self):
        co = new_coord(status([area(21001, "Area A", "Dis", "[1]")]), [])
        co._confirm_targets = {21001: "Tot"}
        letture = []

        async def refresh():
            letture.append(1)
            if len(letture) == 3:  # alla terza lettura la centrale e' inserita
                co.data = status([area(21001, "Area A", "Tot", "[1]")])
        co.async_refresh = refresh
        sleep = coord_mod.asyncio.sleep
        coord_mod.asyncio.sleep = lambda s: sleep(0)
        try:
            asyncio.run(co._async_confirm())
        finally:
            coord_mod.asyncio.sleep = sleep
        self.assertEqual(len(letture), 3)


class TestRicollegamento(unittest.TestCase):
    """Dopo una disconnessione, un cambio di stato di un'area vale solo se una nuova lettura lo conferma."""

    def run_update(self, prima, letture):
        co = coord_mod.ByAlarmCoordinator.__new__(coord_mod.ByAlarmCoordinator)
        co.data = status([area(21001, "Area A", prima, "[1]")])
        co.last_update_success = False  # la lettura precedente era fallita
        fatte = []

        class Client:
            push_enabled = False

            async def async_get_status(self):
                fatte.append(1)
                return status([area(21001, "Area A", letture[len(fatte) - 1], "[1]")])
        co.client = Client()
        co.ws_observer = coord_mod.WebSocketObserver(co.client)
        sleep = coord_mod.asyncio.sleep
        coord_mod.asyncio.sleep = lambda s: sleep(0)
        try:
            res = asyncio.run(co._async_update_data())
        finally:
            coord_mod.asyncio.sleep = sleep
        return res.areas[0].insert, len(fatte)

    def test_lettura_sbagliata_scartata(self):
        self.assertEqual(self.run_update("Tot", ["Dis", "Tot", "Tot"]), ("Tot", 3))

    def test_cambio_vero_confermato(self):
        self.assertEqual(self.run_update("Tot", ["Dis", "Dis"]), ("Dis", 2))

    def test_nessun_cambio_nessuna_lettura_in_piu(self):
        self.assertEqual(self.run_update("Tot", ["Tot"]), ("Tot", 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
