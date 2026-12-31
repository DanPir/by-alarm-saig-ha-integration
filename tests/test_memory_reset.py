"""Offline tests of the experimental global SAIG2 action."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from test_panels import HomeAssistantError, api, area, setup, status, zone


def snapshot(memory=True, enabled=True):
    block = area(10, "A", "Dis", "[1]", area_status="[Memory]" if memory else "[]")
    block["elements"].append({"sfetype": "SFE_State_AreaId", "value": "7"})
    return status([
        {"sstype": "SS_SaiPlant_All_Saig2", "idsf": 42, "elements": [
            {"sfetype": "SFE_Cmd_MemResetAll", "enable": enabled, "value": ""}]},
        block,
        zone(20, 1, "Z", alarm_info="Memory" if memory else "Idle"),
    ])


def expansion(value="Memory"):
    data = snapshot(False)
    data.devices.append(api.DeviceStatus(123, "Contatti giorno", "expansion", value))
    return data


class ResetTests(unittest.TestCase):
    def setUp(self):
        self.coord, (self.panel,) = setup(snapshot(), 10, {"extended_dialog": True})
        self.coord.client = AsyncMock()
        self.send = self.coord.client.async_reset_alarm_memory
        self.coord.async_refresh = AsyncMock()

    def test_original_saig_rejects_reset_without_gateway_calls(self):
        self.coord.data = status([
            {"sstype": "SS_Area", "idsf": 10, "name": "A", "elements": [
                {"sfetype": "SFE_State_Insert", "value": "Dis"}]},
            {"sstype": "SS_Service_Saig", "elements": []},
        ])
        self.assertFalse(self.coord.data.saig2)
        with self.assertRaises(HomeAssistantError):
            asyncio.run(self.panel.async_reset_alarm_memory())
        self.coord.async_refresh.assert_not_awaited()
        self.send.assert_not_awaited()

    def refreshes(self, *states):
        pending = iter(states)
        def refresh():
            self.coord.data = next(pending)
        self.coord.async_refresh.side_effect = refresh

    def test_tamper_only(self):
        self.coord.data = expansion()
        attrs = self.panel.extra_state_attributes
        self.assertFalse(attrs["allarme_in_memoria"])
        self.assertEqual(attrs["zone_in_memoria"], [])
        self.assertEqual(attrs["anomalie_impianto"], [])
        self.assertEqual(attrs["anomalie_in_memoria"], [{
            "field": "DeviceTamper", "type": "expansion", "name": "Contatti giorno", "value": "Memory",
        }])
        self.assertFalse(attrs["memory_reset_available"])
        with self.assertRaises(HomeAssistantError):
            asyncio.run(self.panel.async_reset_alarm_memory())
        self.coord.async_refresh.assert_not_awaited()
        self.send.assert_not_awaited()
        self.coord.data = expansion("Idle")
        self.assertEqual(self.panel.extra_state_attributes["anomalie_in_memoria"], [])

    def test_active_tamper_blocks_even_with_area_memory(self):
        data = snapshot()
        data.devices.append(api.DeviceStatus(11, "Hall", "keyboard", "Alarm"))
        self.coord.data = data
        attrs = self.panel.extra_state_attributes
        self.assertEqual(attrs["anomalie_impianto"][0]["type"], "keyboard")
        self.assertEqual(attrs["memory_reset_blocker"], "active_tamper")
        with self.assertRaises(HomeAssistantError):
            asyncio.run(self.panel.async_reset_alarm_memory())
        self.send.assert_not_awaited()

    def test_control_unit_faults_do_not_enable_reset(self):
        data = self.coord.data = snapshot(False)
        data.anomalies = {"SFE_State_MainsACAbsent": "Alarm", "SFE_State_LowBattery": "Memory"}
        attrs = self.panel.extra_state_attributes
        self.assertEqual(attrs["anomalie_impianto"][0]["field"], "MainsACAbsent")
        self.assertFalse(attrs["memory_reset_available"])
        data.anomalies_idsf = 19
        data.anomalies["SFE_State_DeviceTamper"] = "Memory"
        self.assertFalse(self.panel.extra_state_attributes["memory_reset_available"])

    def test_only_tamper_left_before_write(self):
        self.refreshes(expansion())
        with self.assertRaises(HomeAssistantError):
            asyncio.run(self.panel.async_reset_alarm_memory())
        self.send.assert_not_awaited()

    def test_area_reset_can_leave_tamper_memory(self):
        data = self.coord.data = snapshot()
        data.devices.extend(expansion().devices)
        self.refreshes(data, expansion())
        asyncio.run(self.panel.async_reset_alarm_memory())
        self.send.assert_awaited_once_with(42, 7)
        attrs = self.panel.extra_state_attributes
        self.assertFalse(attrs["memory_reset_available"])
        self.assertEqual(attrs["anomalie_in_memoria"][0]["name"], "Contatti giorno")

    def test_confirmed(self):
        self.assertTrue(self.panel.extra_state_attributes["memory_reset_available"])
        self.refreshes(snapshot(), snapshot(False))
        asyncio.run(self.panel.async_reset_alarm_memory())
        self.send.assert_awaited_once_with(42, 7)
        self.assertFalse(self.panel.extra_state_attributes["memory_reset_available"])

    def test_blocker_matches_service_guard(self):
        for reason, change in (
            ("disabled", lambda s: setattr(s, "memory_reset_all_enabled", False)),
            ("unknown_command", lambda s: setattr(s, "memory_reset_all_enabled", None)),
            ("unknown_command", lambda s: setattr(s, "memory_reset_target", None)),
            ("status", lambda s: setattr(s.areas[0], "raw_area_status", None)),
            ("active_alarm", lambda s: setattr(s.zones[0], "alarm_info", "Alarm")),
            ("not_disarmed", lambda s: setattr(s.areas[0], "exit_time", True)),
            ("area_count", lambda s: s.areas.append(s.areas[0])),
        ):
            with self.subTest(reason=reason):
                self.coord.data = snapshot()
                change(self.coord.data)
                attrs = self.panel.extra_state_attributes
                self.assertEqual(attrs["memory_reset_blocker"], reason)
                self.assertFalse(attrs["memory_reset_available"])
                with self.assertRaises(HomeAssistantError):
                    asyncio.run(self.panel.async_reset_alarm_memory())
        self.send.assert_not_awaited()

    def test_recheck_before_send(self):
        armed = snapshot()
        armed.areas[0].raw_insert_state = "Tot"
        multiple = snapshot()
        multiple.areas.append(armed.areas[0])
        for state in (armed, multiple, snapshot(False), snapshot(enabled=False)):
            self.coord.data = snapshot()
            self.refreshes(state)
            with self.assertRaises(HomeAssistantError):
                asyncio.run(self.panel.async_reset_alarm_memory())
        self.send.assert_not_awaited()

    def test_invalid_value_is_not_retried(self):
        self.send.side_effect = api.ByAlarmError(11, "doaction")
        with self.assertRaises(HomeAssistantError) as err:
            asyncio.run(self.panel.async_reset_alarm_memory())
        self.assertEqual(err.exception.translation_key, "reset_invalid_value")
        self.send.assert_awaited_once_with(42, 7)

    def test_logical_area_changed_or_missing(self):
        for value in (None, 8):
            changed = snapshot()
            changed.areas[0].logical_area_id = value
            self.coord.data = snapshot()
            self.refreshes(changed)
            with self.assertRaises(HomeAssistantError):
                asyncio.run(self.panel.async_reset_alarm_memory())
        self.send.assert_not_awaited()

    def test_rejected(self):
        self.send.side_effect = api.ByAlarmError(23, "doaction")
        with self.assertRaises(HomeAssistantError) as err:
            asyncio.run(self.panel.async_reset_alarm_memory())
        self.assertEqual(err.exception.translation_placeholders, {"code": "23"})
        self.send.assert_awaited_once()

    def test_missing_zone_and_timeout_never_retry(self):
        self.send.side_effect = api.ByAlarmConnectionError("timeout")
        missing = snapshot(False)
        missing.zones.clear()
        self.refreshes(snapshot(), snapshot(), missing, missing)
        with patch("asyncio.sleep", new_callable=AsyncMock), self.assertRaises(HomeAssistantError) as err:
            asyncio.run(self.panel.async_reset_alarm_memory())
        self.assertEqual(err.exception.translation_key, "reset_unconfirmed")
        self.send.assert_awaited_once()

    def test_ack_alone_cannot_confirm_incomplete_or_changed_area(self):
        incomplete = snapshot(False)
        incomplete.areas[0].raw_area_status = "unknown"
        changed = snapshot(False)
        changed.memory_reset_target = 99
        missing = snapshot(False)
        missing.areas[0].raw_insert_state = None
        self.refreshes(snapshot(), incomplete, changed, missing)
        with patch("asyncio.sleep", new_callable=AsyncMock), self.assertRaises(HomeAssistantError) as err:
            asyncio.run(self.panel.async_reset_alarm_memory())
        self.assertEqual(err.exception.translation_key, "reset_unconfirmed")
        self.send.assert_awaited_once_with(42, 7)

    def test_invalid_area_ids_are_not_usable(self):
        for value in (None, False, 0, -1, "1.5", "1e2", "9" * 5000, [], {}):
            block = area(10, "A", "Dis", "[1]")
            block["elements"].append({"sfetype": "SFE_State_AreaId", "value": value})
            self.assertIsNone(status([block]).areas[0].logical_area_id)


if __name__ == "__main__":
    unittest.main()
