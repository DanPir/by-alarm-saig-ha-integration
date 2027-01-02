"""Exercise session loss, recovery and shutdown without a real gateway."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_panels import api, coord_mod, const, area, status
from test_subscription import AREA, ZONE, OK, make_client


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        client = self.client = make_client()
        client._writer = self.writer = Mock(drain=AsyncMock())
        client.subscription_status = "accepted"
        client.subscription_session = 1
        self.observer = coord_mod.WebSocketObserver(client)
        entry = SimpleNamespace(options={const.CONF_LIVE_PUSH: True})
        entry.async_create_background_task = lambda hass, coro, name: asyncio.create_task(coro)
        co = self.co = coord_mod.ByAlarmCoordinator(object(), entry, client, 10, self.observer)
        co.hass, co.config_entry = object(), entry
        co._published_session = 1
        co.last_update_success = True
        co.data = status([area(10, "A", "Dis", "[1]")])
        co.async_request_refresh = AsyncMock()
        client.on_disconnect = co.schedule_recovery

    async def asyncTearDown(self):
        await self.co.async_stop_gateway()

    async def test_silent_keepalive_loss_fails_pending_command_once(self):
        c = self.client
        command = asyncio.create_task(c._send_and_wait("doaction"))
        await asyncio.sleep(0)
        with patch.object(c, "_send_and_wait", side_effect=api.ByAlarmConnectionError("timeout")), \
                patch.object(asyncio, "sleep", new_callable=AsyncMock):
            await c._keepalive_loop()
            self.co.schedule_recovery()
            await self.co._recovery_task
        with self.assertRaises(api.ByAlarmConnectionError):
            await command
        self.assertFalse(c.connected)
        self.assertFalse(c._pending)
        self.writer.close.assert_called_once()
        self.writer.write.assert_called_once()
        self.co.async_request_refresh.assert_awaited_once()
        report = self.observer.report()["stability"]
        self.assertEqual(report["disconnects"], 1)
        self.assertEqual(report["keepalive_failures"], 1)
        self.assertEqual(report["last_disconnect"]["reason"], "keepalive_failed")

    async def test_timeout_includes_blocked_write(self):
        self.writer.drain = asyncio.Event().wait
        with self.assertRaises(api.ByAlarmConnectionError):
            await self.client._send_and_wait("sfdiscovery", timeout=.01)
        self.assertFalse(self.client.connected)
        self.assertFalse(self.client._pending)
        self.assertEqual(self.client.ws_counts["request_timeouts"], 1)

    async def test_optional_read_timeout_keeps_the_session(self):
        with self.assertRaises(api.ByAlarmConnectionError):
            await self.client._send_and_wait("sfdiscovery", timeout=.01, optional=True)
        self.assertTrue(self.client.connected)
        self.assertFalse(self.client._pending)
        self.assertEqual(self.client.ws_counts["request_timeouts"], 1)

    async def test_cancelled_request_cannot_remove_new_future(self):
        c = self.client
        task = asyncio.create_task(c._send_and_wait("sfdiscovery"))
        await asyncio.sleep(0)
        key = next(iter(c._pending))
        replacement = asyncio.get_running_loop().create_future()
        c._pending[key] = replacement
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIs(c._pending.pop(key), replacement)
        replacement.cancel()

    async def test_concurrent_reconnect_and_poll_already_recovered(self):
        c = self.client
        c._drop_session("reader_closed")
        async def connect():
            await asyncio.sleep(0)
            c.connected = True
            c.ws_sessions += 1
        c._connect = AsyncMock(side_effect=connect)
        await asyncio.gather(c.ensure_connected(), c.ensure_connected())
        c._connect.assert_awaited_once()
        self.assertEqual(c.ws_counts["reconnections"], 1)
        self.co._published_session = 2
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            await self.co._recover()
        self.co.async_request_refresh.assert_not_called()

    async def test_shutdown_cancels_recovery_and_prevents_reopening(self):
        c = self.client
        c._drop_session("reader_closed")
        await self.co.async_stop_gateway()
        self.assertTrue(self.co._recovery_task.done())
        self.co.async_request_refresh.assert_not_called()
        with self.assertRaises(api.ByAlarmConnectionError):
            await c.ensure_connected()

    async def test_reconfirm_changed_area_after_fast_reconnect(self):
        self.client.ws_sessions = 2
        armed = status([area(10, "A", "Tot", "[1]")])
        self.client.async_get_status = AsyncMock(side_effect=[armed, self.co.data, self.co.data])
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            result = await self.co._async_update_data()
        self.assertEqual(result.areas[0].insert, "Dis")
        self.assertEqual(self.client.async_get_status.await_count, 3)
        self.assertEqual(self.co._published_session, 2)
        self.assertEqual(self.observer.report()["stability"]["recovered_snapshots"], 1)

    async def test_old_registration_reply_cannot_accept_new_session(self):
        c = self.client

        async def late_reply(*args, **kwargs):
            c.ws_sessions += 1
            c.subscription_status = "waiting"
            return OK

        c._send_and_wait = late_reply
        with self.assertRaises(api.ByAlarmConnectionError):
            await c._register_subscription([AREA, ZONE])
        self.assertEqual(c.subscription_status, "waiting")
        self.assertEqual(c.ws_counts["registrations"], 0)

    async def test_eof_to_recovered_subscription(self):
        c = self.client
        c._reader = asyncio.StreamReader()
        c._reader.feed_eof()
        c._open_ws = AsyncMock(return_value=(Mock(), Mock(drain=AsyncMock())))
        c._local_ip = Mock(return_value="127.0.0.1")
        c._send_and_wait = AsyncMock(side_effect=[
            {"result": [{"token": "dummy", "secureinfo": {"publickey": "dummy"}}]},
            {}, {}, {"result": [AREA, ZONE]}, OK,
        ])
        self.co.async_request_refresh = self.co._async_update_data
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            await c._reader_loop()
            c._reader_loop = AsyncMock()
            c._keepalive_loop = AsyncMock()
            c._ws_recv = AsyncMock(return_value=None)
            await self.co._recovery_task
        self.assertEqual(c.subscription_session, 2)
        self.assertEqual(c.subscription_status, "accepted")
        self.assertEqual(self.co._published_session, 2)
        report = self.observer.report()["stability"]
        for key in ("reconnections", "registrations", "disconnects", "recovered_snapshots"):
            self.assertEqual(report[key], 1, key)

    async def test_no_discovery_across_sessions(self):
        c = self.client
        c._send_and_wait = AsyncMock()
        async def switch(_):
            c.ws_sessions += 1
        with patch.object(asyncio, "sleep", switch):
            with self.assertRaises(api.ByAlarmConnectionError):
                await c.async_get_status()
        c._send_and_wait.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
