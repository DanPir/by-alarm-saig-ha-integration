"""Offline WebSocket reader and diagnostics tests with synthetic messages."""
import asyncio
import json
import types
import unittest
from unittest.mock import AsyncMock, Mock

from test_panels import _load, api, const, coord_mod

diagnostics = _load("diagnostics")


class ObservationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = api.ByAlarmClient(*(["private-canary"] * 7))
        self.observer = coord_mod.WebSocketObserver(self.client)

    async def feed(self, *messages):
        frames = [json.dumps(m).encode() for m in messages]

        async def receive(reader, writer):
            payload = frames.pop(0)
            self.client._closing = not frames
            return payload

        self.client._closing = False
        self.client._ws_recv = receive
        await self.client._reader_loop()

    async def test_response_routing_and_sanitized_export(self):
        future = asyncio.get_running_loop().create_future()
        self.client._pending["1"] = future
        reply = {"msgid": "1", "type": "response", "result": ["private-canary"]}
        await self.feed(reply, reply, {
            "type": "event", "function": "private-canary", "token": "private-canary",
            "args": [{"sstype": "SS_Area_Saig2", "elements": [
                {"sfetype": "SFE_State_Insert", "value": "private-canary"}]}],
        }, {"type": "private-canary", "msgid": "private-canary"})
        self.assertEqual(future.result(), reply)
        self.observer.snapshot_received()
        entry = types.SimpleNamespace(entry_id="private-canary", data={"pin": "private-canary"})
        coordinator = types.SimpleNamespace(ws_observer=self.observer)
        hass = types.SimpleNamespace(data={const.DOMAIN: {entry.entry_id: coordinator}})
        output = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        self.assertNotIn("private-canary", json.dumps(output))
        report = output["websocket"]
        self.assertEqual(report["matched_responses"], 1)
        self.assertEqual(report["stability"]["snapshots"], 1)
        self.assertNotIn("recent_unmatched", report)

    async def test_memory_summary_is_read_only_and_redacted(self):
        entry = types.SimpleNamespace(entry_id="test")
        coord = types.SimpleNamespace(ws_observer=self.observer, last_update_success=True)
        hass = types.SimpleNamespace(data={const.DOMAIN: {"test": coord}})
        export = diagnostics.async_get_config_entry_diagnostics
        coord.data = self.client._parse_sai_discovery([{"sstype": "SS_Service_Saig"}])
        self.assertNotIn("alarm_memory", await export(hass, entry))
        blocks = [
            {"sstype": "SS_SaiPlant_All_Saig2", "elements": [
                {"sfetype": "SFE_Cmd_MuteAll", "value": ""},
                {"sfetype": "SFE_Cmd_MemResetAll", "value": "private-canary",
                 "allowed": "False", "enabled": "private-canary", "pin": "private-canary"}]},
            {"sstype": "SS_Area_Saig2", "idsf": 10, "name": "private-canary", "elements": [
                {"sfetype": "SFE_State_AreaStatus", "value": "[Memory]"},
                {"sfetype": "SFE_State_ZoneAlarm", "value": "[1]"}]},
            {"sstype": "SS_Zone", "idsf": 20, "name": "private-canary", "elements": [
                {"sfetype": "SFE_State_ZoneId", "value": "1"},
                {"sfetype": "SFE_State_AlarmInfo", "value": "Memory"}]},
        ]
        coord.data = self.client._parse_sai_discovery(blocks)
        report = await export(hass, entry)
        self.assertNotIn("private-canary", json.dumps(report))
        metadata = report["alarm_memory"].pop("command_metadata")
        self.assertEqual(set(metadata), {"SFE_Cmd_MuteAll", "SFE_Cmd_MemResetAll"})
        self.assertEqual(metadata["SFE_Cmd_MemResetAll"][0]["other_fields_by_type"], {"str": 1})
        self.assertEqual(report["alarm_memory"], {
            "last_reset_request": None, "areas_with_logical_id": 0,
            "last_update_success": True, "areas_with_memory": 1, "zones_with_memory": 1,
            "areas_with_last_alarm": 1,
            "reset_enable_samples": {},
            "reset_all_descriptors": [{"value_kind": "string", "flags": {"allowed": False},
                                       "enable_present": False}],
        })
        blocks[0]["elements"].pop()
        blocks[1]["elements"][0]["value"] = "[]"
        blocks[2]["elements"][1]["value"] = "Idle"
        coord.data = self.client._parse_sai_discovery(blocks)
        summary = (await export(hass, entry))["alarm_memory"]
        self.assertEqual(summary["reset_all_descriptors"], [])
        self.assertEqual(summary["zones_with_memory"], 0)
        self.assertEqual(summary["areas_with_memory"], 0)
        self.assertEqual(summary["areas_with_last_alarm"], 1)

    def test_reset_enable_distinguishes_absent_false_and_unrecognized(self):
        for value, expected in ((False, False), ("True", True), ("False", False),
                                (True, True), ("private-canary", None), (None, None)):
            descriptor = api._memory_reset_descriptor({"enable": value, "value": ""})
            self.assertTrue(descriptor["enable_present"])
            self.assertEqual(descriptor["flags"], {} if expected is None else {"enable": expected})
            self.assertNotIn("private-canary", json.dumps(descriptor))

    def test_reset_samples_separate_sessions_and_unknown_flags(self):
        from test_panels import area, zone, status

        descriptor = {"sfetype": "SFE_Cmd_MemResetAll", "enable": True}
        plant = {"sstype": "SS_SaiPlant_All_Saig2", "elements": [descriptor]}
        blocks = [plant, area(10, "A", "Dis", "[1]"), zone(20, 1, "private-canary")]
        self.observer.snapshot_received(status(blocks))
        blocks[-1] = zone(20, 1, "private-canary", alarm_info="Memory")
        self.observer.snapshot_received(status(blocks))
        descriptor["enable"] = False
        self.observer.snapshot_received(status(blocks))
        del descriptor["enable"]
        self.observer.snapshot_received(status(blocks))
        self.observer.snapshot_received(status([plant]))
        self.assertEqual(self.observer.reset_samples(), {
            "no_memory_reported": {"true": 1},
            "memory_present": {"true": 1, "false": 1, "unknown": 1},
            "incomplete": {"unknown": 1},
        })
        self.client.ws_sessions += 1
        self.assertEqual(self.observer.reset_samples(), {})
        self.observer.snapshot_received(status(blocks))
        self.assertEqual(self.observer.reset_samples(), {"memory_present": {"unknown": 1}})

    def test_metadata_filters_keys_values_and_duplicates(self):
        element = {"sfetype": "SFE_Cmd_Insert", "allowedValues": '["Tot","private-canary","Dis"]',
                   "value": '{"accesscode":"private-canary"}', "private-canary": 123456,
                   "params": {"private-canary": "private-canary"}, "idsf": 123456}
        data = self.client._parse_sai_discovery([
            {"sstype": "SS_Area_Saig2", "elements": [element, element]},
            {"sstype": "SS_SaiPlant_All_Saig2", "elements": [{"sfetype": "SFE_Cmd_private-canary"}]},
        ])
        self.assertNotIn("private-canary", json.dumps(data.command_metadata))
        self.assertNotIn("123456", json.dumps(data.command_metadata))
        shape, = data.command_metadata["SFE_Cmd_Insert"]
        self.assertEqual(shape["fields"]["allowedvalues"], {
            "kind": "json_list", "count": 3, "known_tokens": ["Dis", "Tot"]})
        self.assertEqual(shape["fields"]["value"], {"kind": "json_dict", "count": 1})

    async def test_reset_request_uses_serialized_area_list_once(self):
        self.client.connected = True
        self.client._sai_accesscode = Mock(return_value="mock")
        self.client._send_and_wait = AsyncMock(return_value={"type": "response", "function": "doaction"})
        await self.client.async_reset_alarm_memory(42, 7)
        self.assertEqual(self.client.last_memory_reset, {"variant": "logical_area_list", "outcome": "acknowledged"})
        self.client._send_and_wait.assert_awaited_once_with(
            "doaction", args=[{"idsf": 42, "sfetype": "SFE_Cmd_MemResetAll", "value": "[7]"}],
            params=[{"accesscode": "mock"}])

    async def test_hypothetical_memory_reset_response_is_not_a_state_change(self):
        # Offline transport only. Exercise response routing without a gateway.
        writer = Mock(drain=AsyncMock())
        for msgid, error in enumerate((0, 11), start=1):
            self.client._writer = writer
            self.client._closing = False
            self.client.connected = True
            self.client._sai_accesscode = Mock(return_value="mock")
            task = asyncio.create_task(self.client.async_reset_alarm_memory(42, 7))
            await asyncio.sleep(0)
            await self.feed({"msgid": str(msgid), "type": "response",
                             "function": "doaction", "error": error, "result": []})
            if error:
                with self.assertRaises(api.ByAlarmError):
                    await task
                self.assertEqual(self.client.last_memory_reset, {
                    "variant": "logical_area_list", "outcome": "rejected", "error_code": 11})
            else:
                await task
            self.assertEqual(writer.write.call_count, msgid)
            self.assertEqual(self.observer.reset_samples(), {})

    async def test_timeout_and_late_reply(self):
        self.client._writer = types.SimpleNamespace(write=Mock(), drain=AsyncMock())
        with self.assertRaises(api.ByAlarmConnectionError):
            await self.client._send_and_wait("keepalive", timeout=0)
        await self.feed({"msgid": "1", "type": "response"})
        self.assertFalse(self.client._pending)
        self.assertEqual(self.observer.report()["matched_responses"], 0)
        self.assertEqual(self.observer.report()["stability"]["request_timeouts"], 1)
        self.client._writer.write.assert_called_once()

    async def test_observer_failure_does_not_stop_reader(self):
        self.client.on_event = Mock(side_effect=RuntimeError("private-canary"))
        future = asyncio.get_running_loop().create_future()
        self.client._pending["2"] = future
        with self.assertLogs(api.__name__, level="WARNING") as logs:
            await self.feed([], {"msgid": [], "type": "event"}, {"msgid": "2"})
        self.assertNotIn("private-canary", str(logs.output))
        self.assertEqual(future.result(), {"msgid": "2"})

    async def test_reconnect_keeps_attachment_count(self):
        client = self.client
        client._open_ws = AsyncMock(return_value=(Mock(), Mock(drain=AsyncMock())))
        client._local_ip = Mock(return_value="127.0.0.1")
        client._ws_recv = AsyncMock(return_value=None)
        client._reader_loop = AsyncMock()
        client._send_and_wait = AsyncMock(return_value={
            "result": [{"token": "private-canary", "secureinfo": {"publickey": "dummy"}}]
        })
        try:
            await client.connect()
            await client.connect()
            self.assertEqual(self.observer.report()["stability"]["attachments"], 2)
        finally:
            await client.disconnect()


if __name__ == "__main__":
    unittest.main()
