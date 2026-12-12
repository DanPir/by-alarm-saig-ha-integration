"""Offline tests for the opt-in, diagnostic-only subscription."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_panels import api, coord_mod
from test_ws_transport import frame


AREA = {"sstype": "SS_Area_Saig2", "idsf": 10, "elements": [
    {"sfetype": "SFE_State_Insert", "value": "Dis"},
    {"sfetype": "SFE_Cmd_Insert", "value": ""},
]}
ZONE = {"sstype": "SS_Zone", "idsf": 20, "elements": [
    {"sfetype": "SFE_State_Opened", "value": "False"},
]}
OK = {"type": "response", "function": "register", "error": 0, "result": []}


def notification(required=False):
    return {
        "type": "request", "function": "changestatus", "msgid": "1",
        "source": "gateway", "target": "client", "params": [{"requiredresp": required}],
        "args": [{"idsf": 20, "elements": [
            {"sfetype": "SFE_State_Opened", "value": "private-canary"},
        ]}],
    }


def make_client(scope="off"):
    client = api.ByAlarmClient("mock", "user", "uid", "gateway", "dummy", "client", "dummy",
                               push_probe=scope)
    client.connected = True
    client.ws_sessions = 1
    client._session_token = "private-canary"
    client._sai_accesscode = Mock(return_value="dummy")
    return client


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def poll(self, client, reply=OK, blocks=None):
        response = {"result": [AREA, ZONE] if blocks is None else blocks}
        client._send_and_wait = AsyncMock(side_effect=[{}, {}, response, reply])
        with patch.object(api.asyncio, "sleep", new_callable=AsyncMock):
            return await client.async_get_status()

    async def test_only_discovered_fields_and_no_command_or_wildcard(self):
        for scope, ids in (("areas", [10]), ("zones", [20]), ("both", [10, 20])):
            client = make_client(scope)
            await self.poll(client)
            call = client._send_and_wait.await_args
            self.assertEqual(call.args, ("register",))
            self.assertEqual(call.kwargs["args"], [
                {"idsf": i, "sfetype": ["SFE_State_Insert" if i == 10 else "SFE_State_Opened"]}
                for i in ids
            ])
            self.assertEqual(client.probe_status, "accepted")
            await self.poll(client)
            self.assertEqual(client._send_and_wait.await_count, 3)

    async def test_disabled_legacy_and_empty_scope(self):
        for scope, blocks in (("off", [AREA, ZONE]), ("both", [ZONE]), ("zones", [AREA])):
            client = make_client(scope)
            await self.poll(client, blocks=blocks)
            self.assertEqual(client._send_and_wait.await_count, 3)
            self.assertFalse(client.probe_targets)

    async def test_failed_registration_preserves_polling_without_retry(self):
        for reply, state in ((api.ByAlarmError(2, "register"), "rejected"),
                             (api.ByAlarmConnectionError("timeout"), "no_reply"),
                             ({"type": "response", "error": 0}, "unexpected_reply")):
            client = make_client("areas")
            status = await self.poll(client, reply)
            self.assertEqual(status.areas[0].insert, "Dis")
            self.assertEqual(client.probe_status, state)
            client.ws_sessions += 1
            await self.poll(client)
            self.assertEqual(client._send_and_wait.await_count, 3)

    async def test_reader_handles_change_before_registration_reply_and_ack(self):
        client = make_client("zones")
        observer = coord_mod.WebSocketObserver(client)
        client.on_event = observer.observe
        client._reader = asyncio.StreamReader()
        writer = client._writer = Mock(drain=AsyncMock())
        reader = asyncio.create_task(client._reader_loop())
        try:
            task = asyncio.create_task(client._probe_registration([ZONE]))
            await asyncio.sleep(0)
            for msg in (notification(True), {**OK, "msgid": "1"}, notification()):
                client._reader.feed_data(frame(0x81, json.dumps(msg).encode()))
            await asyncio.wait_for(task, 1)
            self.assertEqual(client.probe_status, "accepted")
            self.assertEqual(writer.write.call_count, 2)
            report = observer.report()
            self.assertEqual(report["push_probe"]["acknowledgements"], 1)
            self.assertEqual(report["push_probe"]["values_received"], {"SFE_State_Opened": 2})
            self.assertEqual(report["matched_responses"], 1)
            self.assertNotIn("private-canary", json.dumps(report))
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    async def test_wrong_direction_unrequested_fields_and_old_session(self):
        client = make_client("zones")
        await self.poll(client)
        observer = coord_mod.WebSocketObserver(client)
        observer.observe({**notification(), "target": "other"})
        observer.observe({**notification(), "args": [AREA]})
        observer.observe({**notification(), "args": [{**ZONE, "idsf": 21}]})
        client.ws_sessions += 1
        observer.observe(notification())
        await client._ack_change_if_required(notification(True))
        report = observer.report()["push_probe"]
        self.assertFalse(report["current_session"])
        self.assertEqual(report["values_received"], {})
        self.assertEqual(report["acknowledgements"], 0)


if __name__ == "__main__":
    unittest.main()
