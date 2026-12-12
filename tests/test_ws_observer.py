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
        self.client.on_event = self.observer.observe

    async def feed(self, *messages):
        frames = iter(json.dumps(m).encode() for m in messages)

        async def receive(reader):
            payload = next(frames, None)
            if payload is None:
                self.client._closing = True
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
        self.assertEqual(report["correlations"], {"repeated_id": 1, "no_id": 1, "unmatched_id": 1})
        self.assertEqual(report["recent_unmatched"][1]["markers"], ["SFE_State_Insert", "area"])
        self.assertEqual(len(report["recent_snapshots_utc"]), 1)

    async def test_timeout_and_late_reply(self):
        self.client._writer = types.SimpleNamespace(write=Mock(), drain=AsyncMock())
        with self.assertRaises(api.ByAlarmConnectionError):
            await self.client._send_and_wait("keepalive", timeout=0)
        await self.feed({"msgid": "1", "type": "response"})
        self.assertEqual(self.observer.report()["correlations"], {"expired_id": 1})
        self.client._writer.write.assert_called_once()

    async def test_observer_failure_does_not_stop_reader(self):
        self.client.on_event = Mock(side_effect=RuntimeError("private-canary"))
        future = asyncio.get_running_loop().create_future()
        self.client._pending["2"] = future
        with self.assertLogs(api.__name__, level="WARNING") as logs:
            await self.feed([], {"msgid": []}, {"msgid": "2"})
        self.assertNotIn("private-canary", str(logs.output))
        self.assertEqual(future.result(), {"msgid": "2"})

    async def test_reconnect_drops_old_ids_but_keeps_observations(self):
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
            client._completed.append("7")
            client._timed_out.append("8")
            self.observer.observe({"msgid": "7"})
            await client.connect()
            self.observer.observe({"msgid": "7"})
            self.observer.observe({"msgid": "8"})
            rows = self.observer.report()["recent_unmatched"]
            self.assertEqual([(r["session"], r["correlation"]) for r in rows], [
                (1, "repeated_id"), (2, "unmatched_id"), (2, "unmatched_id"),
            ])
        finally:
            await client.disconnect()

    async def test_bounded_history_and_scan(self):
        for _ in range(60):
            self.observer.observe({"args": [None] * 500})
            self.observer.snapshot_received()
        report = self.observer.report()
        self.assertEqual(report["unmatched_total"], 60)
        self.assertEqual(len(report["recent_unmatched"]), 50)
        self.assertEqual(len(report["recent_snapshots_utc"]), 10)
        self.assertIn("scan_limit", report["recent_unmatched"][0]["markers"])


if __name__ == "__main__":
    unittest.main()
