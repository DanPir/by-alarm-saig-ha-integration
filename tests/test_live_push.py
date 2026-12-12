"""Offline checks for live SAIG2 notifications."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_panels import api, area, const, coord_mod, status, zone
from test_push_probe import AREA, ZONE, OK, make_client, notification


def snapshot(name="Window"):
    return status([area(10, "House", "Dis", "[1]"), zone(20, 1, name)])


def event(key=20, **fields):
    msg = notification()
    msg["args"] = [{"idsf": key, "elements": [
        {"sfetype": "SFE_State_" + name, "value": value} for name, value in fields.items()
    ]}]
    return msg


class LiveTests(unittest.IsolatedAsyncioTestCase):
    def setup_live(self, enabled=True):
        client = self.client = make_client("both")
        client.probe_session = 1
        client.probe_status = "accepted"
        client.probe_targets = {10: list(api.PROBE_FIELDS["SS_Area_Saig2"]), 20: ["SFE_State_Opened"]}
        observer = coord_mod.WebSocketObserver(client)
        client.on_event = observer.observe
        entry = SimpleNamespace(options={const.CONF_LIVE_PUSH: enabled})
        co = self.co = coord_mod.ByAlarmCoordinator(object(), entry, client, 10, observer)
        co.data = snapshot()
        co._published_session = 1
        co.last_update_success = True
        co.async_update_listeners = Mock()
        co.async_refresh = AsyncMock()

    def setUp(self):
        self.setup_live()

    async def test_batch_and_duplicates(self):
        old = self.co.data
        msg = event(10, Insert="ParA", ExitTimeBuzzer="True", AreaStatus="[Burglar,Memory]")
        msg["args"] += event(Opened=True)["args"]
        for _ in range(10):
            self.client.on_event(msg)
        new = self.co.data
        self.assertTrue(new.area_alarm and new.area_alarm_memory and new.areas[0].exit_time)
        self.assertEqual(new.areas[0].insert, "ParA")
        self.assertTrue(new.zones[0].opened)
        self.assertFalse(old.zones[0].opened or old.areas[0].armed)
        self.co.async_update_listeners.assert_called_once()
        self.co.async_refresh.assert_not_called()
        self.assertEqual(self.co.ws_observer.report()["live_push"]["duplicates"], 9)

    async def test_inflight_read(self):
        async def read():
            self.client.on_event(event(Opened=True))
            self.client.on_event(event(10, Insert="ParA"))
            await asyncio.sleep(.002)
            return snapshot("Renamed")
        self.client.async_get_status = read
        result = await self.co._async_update_data()
        self.assertTrue(result.zones[0].opened)
        self.assertEqual(result.zones[0].name, "Renamed")
        self.assertEqual(result.areas[0].insert, "ParA")
        self.client.async_get_status = AsyncMock(return_value=snapshot())
        self.assertFalse((await self.co._async_update_data()).zones[0].opened)

    async def test_registration_race(self):
        for outcome in ("rejected", "accepted"):
            self.co.data = None
            async def read():
                self.client.probe_status = "pending"
                self.client.on_event(event(Opened=True))
                self.client.probe_status = outcome
                return snapshot()
            self.client.async_get_status = read
            result = await self.co._async_update_data()
            self.assertEqual(result.zones[0].opened, outcome == "accepted")
            self.co.async_update_listeners.assert_not_called()

    async def test_invalid_or_unavailable(self):
        for msg in (event(Opened="invalid"), event(99, Opened=True), event(10, AreaStatus="[,]"),
                    event(10, Insert="unknown"), dict(event(Opened=True), source="other")):
            self.client.on_event(msg)
        self.client.ws_sessions += 1
        self.client.on_event(event(Opened=True))
        self.client.ws_sessions -= 1
        self.co.last_update_success = False
        self.client.on_event(event(Opened=True))
        self.co.async_update_listeners.assert_not_called()
        self.assertFalse(self.co.data.zones[0].opened)

    async def test_passive(self):
        self.setup_live(False)
        self.client.on_event(event(Opened=True))
        self.co.async_update_listeners.assert_not_called()
        self.assertFalse(self.co.data.zones[0].opened)

    async def test_early_confirmation(self):
        self.client.async_insert_saig2 = AsyncMock(side_effect=lambda *_: self.client.on_event(event(10, Insert="ParA")))
        self.co._start_confirm = Mock()
        await self.co.async_arm("ParA")
        self.co._start_confirm.assert_not_called()

    async def test_matching_confirm_only(self):
        self.co._confirm_targets[10] = "ParA"
        self.client.on_event(event(10, Insert="Tot"))
        self.assertIn(10, self.co._confirm_targets)
        self.client.on_event(event(10, Insert="ParA"))
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            await self.co._async_confirm()
        self.co.async_refresh.assert_not_called()

    async def test_reconnect_registers_again(self):
        c = self.client
        c._open_ws = AsyncMock(return_value=(Mock(), Mock(drain=AsyncMock())))
        c._local_ip = Mock(return_value="127.0.0.1")
        c._ws_recv = AsyncMock(return_value=None)
        c._reader_loop = AsyncMock()
        c._send_and_wait = AsyncMock(return_value={
            "result": [{"token": "dummy", "secureinfo": {"publickey": "dummy"}}]})
        try:
            await c.connect()
            self.assertEqual(c.probe_status, "waiting")
            c._send_and_wait = AsyncMock(side_effect=[{}, {}, {"result": [AREA, ZONE]}, OK])
            with patch.object(asyncio, "sleep", new_callable=AsyncMock):
                self.co.data = await self.co._async_update_data()
            self.assertEqual(c.probe_session, 2)
            self.assertEqual(c.probe_status, "accepted")
            c.on_event(event(Opened=True))
            self.assertTrue(self.co.data.zones[0].opened)
        finally:
            await c.disconnect()


if __name__ == "__main__":
    unittest.main()
