"""Offline checks for live SAIG2 notifications."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_panels import api, area, const, coord_mod, status, zone
from test_subscription import AREA, ZONE, OK, make_client, notification


def snapshot(name="Window"):
    return status([area(10, "House", "Dis", "[1]"), zone(20, 1, name)])


def event(key=20, **fields):
    msg = notification()
    msg["args"] = [{"idsf": key, "elements": [
        {"sfetype": "SFE_State_" + name, "value": value} for name, value in fields.items()
    ]}]
    return msg


def eager_task(hass, coro, name):
    """Like ConfigEntry.async_create_background_task: the task runs to its first await at once."""
    return asyncio.eager_task_factory(asyncio.get_running_loop(), coro)


def failing_read(error):
    """A read that fails as a real one does: after the request has gone out, not at once."""
    async def read():
        await asyncio.sleep(0)
        raise error
    return AsyncMock(side_effect=read)


class LiveTests(unittest.IsolatedAsyncioTestCase):
    def setup_live(self, enabled=True):
        client = self.client = make_client(enabled)
        client.subscription_session = 1
        client.subscription_status = "accepted"
        client.subscription_targets = {10: list(api.SUBSCRIPTION_FIELDS["SS_Area_Saig2"]), 20: ["SFE_State_Opened"]}
        observer = coord_mod.WebSocketObserver(client)
        entry = SimpleNamespace(options={const.CONF_LIVE_PUSH: enabled})
        co = self.co = coord_mod.ByAlarmCoordinator(object(), entry, client, 10, observer)
        co.data = snapshot()
        co._published_session = 1
        co.last_update_success = True
        co.async_update_listeners = Mock()
        co.async_refresh = AsyncMock()
        co.hass = object()
        co.config_entry = SimpleNamespace(async_create_background_task=eager_task)
        self.read_areas()

    def read_areas(self, exit_time="False", gate=None):
        """The gateway's answer to a read of the areas: the current insert state and this exit time."""
        async def read():
            await asyncio.sleep(0)  # a real read suspends before the reply
            if gate:
                await gate.wait()
            mode = self.co.data.areas[0].raw_insert_state or "Dis"
            return status([area(10, "House", mode, "[1]", exit_time=exit_time)]).areas
        self.client.async_get_areas = AsyncMock(side_effect=read)

    def setUp(self):
        self.setup_live()

    async def settle(self):
        for _ in range(5):
            await asyncio.sleep(0)

    async def test_arming_is_unknown_until_the_exit_time_arrives(self):
        gate = asyncio.Event()
        self.read_areas("True", gate)
        self.client.on_event(event(10, Insert="Tot"))
        # Published at once, with the exit time unknown: the panel entity shows it as arming.
        self.assertEqual(self.co.data.areas[0].insert, "Tot")
        self.assertEqual(self.co.exit_unknown, {10})
        self.client.on_event(event(10, ExitTimeBuzzer="True"))
        self.assertEqual(self.co.exit_unknown, set())
        self.assertTrue(self.co.data.areas[0].exit_time)
        calls = self.co.async_update_listeners.call_count
        gate.set()
        await self.settle()  # the late reply changes nothing
        self.assertEqual(self.co.async_update_listeners.call_count, calls)
        counts = self.co.ws_observer.live_counts
        self.assertEqual((counts["exit_unknown"], counts["exit_by_push"], counts["exit_by_read"]), (1, 1, 0))

    async def test_arming_without_exit_time_is_settled_by_the_read(self):
        self.client.on_event(event(10, Insert="ParA"))
        self.assertEqual(self.co.exit_unknown, {10})
        calls = self.co.async_update_listeners.call_count
        await self.settle()
        self.client.async_get_areas.assert_awaited_once()
        self.assertEqual(self.co.exit_unknown, set())
        self.assertFalse(self.co.data.areas[0].exit_time)
        self.assertEqual(self.co.async_update_listeners.call_count, calls + 1)
        counts = self.co.ws_observer.live_counts
        self.assertEqual(counts["exit_by_read"], 1)
        # The reply is not a notification: only the Insert was received.
        self.assertEqual((counts["applied"], counts["duplicates"]), (1, 0))

    async def test_read_reporting_the_exit_time_starts_it(self):
        self.read_areas("True")
        self.client.on_event(event(10, Insert="Tot"))
        await self.settle()
        self.assertEqual(self.co.exit_unknown, set())
        self.assertTrue(self.co.data.areas[0].exit_time)
        self.assertEqual(self.co.ws_observer.live_counts["applied"], 1)  # the Insert, not the reply
        self.client.on_event(event(10, ExitTimeBuzzer="True"))  # the notification, late: a duplicate
        self.assertEqual(self.co.ws_observer.live_counts["duplicates"], 1)
        self.assertEqual(self.co.ws_observer.live_counts["exit_after_read"], 0)

    async def test_disarm_before_the_reply_settles_the_area(self):
        gate = asyncio.Event()
        self.read_areas("True", gate)
        self.client.on_event(event(10, Insert="Tot"))
        self.client.on_event(event(10, Insert="Dis"))
        self.assertEqual(self.co.exit_unknown, set())
        gate.set()
        await self.settle()
        self.assertEqual(self.co.data.areas[0].insert, "Dis")
        self.assertFalse(self.co.data.areas[0].exit_time)

    async def test_failed_read_falls_back_to_the_known_state(self):
        self.client.async_get_areas = failing_read(api.ByAlarmConnectionError("lost"))
        self.client.on_event(event(10, Insert="Tot"))
        calls = self.co.async_update_listeners.call_count
        await self.settle()
        self.assertEqual(self.co.exit_unknown, set())
        self.assertEqual(self.co.async_update_listeners.call_count, calls + 1)
        self.assertEqual(self.co.ws_observer.live_counts["exit_read_failed"], 1)

    async def test_exit_time_after_a_read_without_it_is_counted(self):
        self.client.on_event(event(10, Insert="Tot"))
        await self.settle()
        self.client.on_event(event(10, ExitTimeBuzzer="True"))
        self.assertTrue(self.co.data.areas[0].exit_time)
        self.assertEqual(self.co.ws_observer.live_counts["exit_after_read"], 1)

    async def test_arming_with_its_exit_time_needs_no_read(self):
        self.client.on_event(event(10, Insert="Tot", ExitTimeBuzzer="True"))
        await self.settle()
        self.assertEqual(self.co.exit_unknown, set())
        self.client.async_get_areas.assert_not_awaited()

    async def test_mode_change_while_armed_needs_no_read(self):
        self.client.on_event(event(10, Insert="Tot", ExitTimeBuzzer="False"))
        self.client.on_event(event(10, Insert="ParA"))
        await self.settle()
        self.assertEqual(self.co.exit_unknown, set())
        self.client.async_get_areas.assert_not_awaited()

    async def test_stop_drops_the_pending_read(self):
        gate = asyncio.Event()
        self.read_areas("True", gate)
        self.client.disconnect = AsyncMock()
        self.client.on_event(event(10, Insert="Tot"))
        await self.settle()
        await self.co.async_stop_gateway()
        self.assertEqual(self.co.exit_unknown, set())
        self.assertTrue(self.co._exit_task.done())

    async def test_unreadable_reply_does_not_leave_the_area_arming(self):
        self.client.async_get_areas = failing_read(KeyError("result"))
        self.client.on_event(event(10, Insert="Tot"))
        with self.assertLogs(coord_mod._LOGGER, "WARNING"):
            await self.settle()
        self.assertEqual(self.co.exit_unknown, set())
        self.assertEqual(self.co.ws_observer.live_counts["exit_read_failed"], 1)

    async def test_exit_time_by_push_drops_the_read(self):
        gate = asyncio.Event()
        self.read_areas("True", gate)
        self.client.on_event(event(10, Insert="Tot"))
        await self.settle()
        task = self.co._exit_task
        self.client.on_event(event(10, ExitTimeBuzzer="True"))
        await self.settle()
        self.assertTrue(task.cancelled())
        # The next arming asks again.
        self.client.on_event(event(10, Insert="Dis", ExitTimeBuzzer="False"))
        self.client.on_event(event(10, Insert="Tot"))
        self.assertEqual(self.co.exit_unknown, {10})
        self.assertIsNot(self.co._exit_task, task)
        gate.set()
        await self.settle()
        self.assertEqual(self.co.exit_unknown, set())
        self.assertTrue(self.co.data.areas[0].exit_time)

    async def test_reply_about_an_earlier_arming_is_not_used(self):
        def blocks(mode):
            return [area(10, "House", mode, "[1]"), area(11, "Garden", mode, "[2]"), zone(20, 1, "Window")]
        self.co.data = status(blocks("Dis"))
        self.client.subscription_targets[11] = self.client.subscription_targets[10]
        gates = [asyncio.Event(), asyncio.Event()]

        async def read():
            await gates[self.client.async_get_areas.await_count - 1].wait()
            return status(blocks("Tot")).areas  # no exit time
        self.client.async_get_areas = AsyncMock(side_effect=read)
        self.client.on_event(event(10, Insert="Tot"))
        self.client.on_event(event(11, Insert="Tot"))
        await self.settle()
        # Garden is disarmed and armed again while the read is on its way.
        self.client.on_event(event(11, Insert="Dis"))
        self.client.on_event(event(11, Insert="Tot"))
        gates[0].set()
        await self.settle()
        self.assertEqual(self.co.exit_unknown, {11})  # the old reply settled House only
        self.assertEqual(self.client.async_get_areas.await_count, 2)
        gates[1].set()
        await self.settle()
        self.assertEqual(self.co.exit_unknown, set())
        self.assertEqual(self.co.ws_observer.live_counts["exit_by_read"], 2)

    async def test_snapshot_settles_what_is_still_unknown(self):
        gate = asyncio.Event()
        self.read_areas("False", gate)
        self.client.on_event(event(10, Insert="Tot"))
        await self.settle()
        task = self.co._exit_task
        self.client.async_get_status = AsyncMock(
            return_value=status([area(10, "House", "Tot", "[1]"), zone(20, 1, "Window")]))
        await self.co._async_update_data()
        await self.settle()
        self.assertEqual(self.co.exit_unknown, set())
        self.assertTrue(task.cancelled())
        self.assertEqual(self.co.ws_observer.live_counts["exit_by_snapshot"], 1)

    def extended_blocks(self):
        def block(kind, key, **values):
            return {"sstype": kind, **event(key, **values)["args"][0]}
        return [
            area(10, "House", "Tot", "[1]"),
            block("SS_Zone", 20, Opened="False", Mask="False", Tamper="False", Timed="False",
                  Excluded="False", AlarmInfo="Idle", ZoneId="1"),
            block("SS_SaiPlant_ControlUnitAnomalies", 30, DeviceTamper="Idle",
                  MainsACAbsent="Idle", LowBattery="Idle", Unknown="Idle"),
            block("SS_SaiPlant_Keyboard", 40, DeviceTamper="Idle"),
            block("SS_SaiPlant_Expansion", 50, DeviceTamper="Idle"),
        ]

    async def register_extended(self, *replies):
        blocks = self.extended_blocks()
        self.client.subscription_targets.clear()
        self.client._send_and_wait = AsyncMock(side_effect=replies or [OK])
        await self.client._register_subscription(blocks)
        self.co.data = status(blocks)

    async def test_extended_device_isolation(self):
        await self.register_extended()
        old = self.co.data
        self.assertNotIn("SFE_State_Unknown", self.client.subscription_targets[30])
        self.client.on_event(event(30, MainsACAbsent="Alarm", LowBattery="Alarm"))
        self.client.on_event(event(40, DeviceTamper="Alarm"))
        self.assertEqual(self.co.data.devices[0].tamper, "Alarm")
        self.assertEqual(self.co.data.devices[1].tamper, "Idle")
        self.assertEqual(self.co.data.anomalies["SFE_State_DeviceTamper"], "Idle")
        self.assertEqual(self.co.data.anomalies["SFE_State_LowBattery"], "Alarm")
        self.assertEqual(old.anomalies["SFE_State_LowBattery"], "Idle")
        self.assertEqual(old.devices[0].tamper, "Idle")
        self.client.on_event(event(30, MainsACAbsent="Idle"))
        self.assertEqual(self.co.data.anomalies["SFE_State_MainsACAbsent"], "Idle")

    async def test_extended_zone_and_history(self):
        await self.register_extended()
        self.client.on_event(event(20, Mask=True, Tamper="True", Timed=True, Excluded=True, AlarmInfo="Memory"))
        z = self.co.data.zones[0]
        self.assertTrue(z.mask and z.tamper and z.timed and z.excluded)
        self.assertTrue(self.co.data.area_alarm_memory)
        self.client.on_event(event(10, ZoneAlarm="[1]"))
        self.assertTrue(self.co.data.area_alarm)
        self.client.on_event(event(10, ZoneAlarm=[]))
        self.client.on_event(event(20, AlarmInfo="Idle"))
        self.assertFalse(self.co.data.area_alarm or self.co.data.area_alarm_memory)

    async def test_memory_reset_without_rearming(self):
        from itertools import permutations

        for order in permutations(("area", "zone", "last")):
            with self.subTest(order=order):
                await self.register_extended()
                self.client.on_event(event(10, Insert="Dis", AreaStatus="[Memory]", ZoneAlarm="[1]"))
                self.client.on_event(event(20, AlarmInfo="Memory"))
                self.assertTrue(self.co.data.area_alarm_memory)
                self.assertEqual(self.co.data.areas[0].zone_alarms, [1])
                updates = {"area": event(10, AreaStatus="[]"), "zone": event(20, AlarmInfo="Idle"),
                           "last": event(10, ZoneAlarm="[]")}
                for key in order:
                    self.client.on_event(updates.pop(key))
                    self.assertEqual(self.co.data.area_alarm_memory, "area" in updates or "zone" in updates)
                    self.assertEqual(self.co.data.areas[0].zone_alarms, [1] if "last" in updates else [])
                    self.assertEqual(self.co.data.areas[0].insert, "Dis")

    async def test_bad_values_do_not_clear_state(self):
        await self.register_extended()
        self.client.on_event(event(10, ZoneAlarm=[1]))
        old = self.co.data
        for bad in ("not-json", [True], [-1], ["1"], None):
            self.client.on_event(event(10, ZoneAlarm=bad))
        self.client.on_event(event(30, LowBattery="unexpected"))
        self.client.on_event(event(20, Mask=1, AlarmInfo=False))
        self.assertIs(self.co.data, old)
        report = self.co.ws_observer.report()
        self.assertEqual(report["live_push"]["validated_fields"], {"SFE_State_ZoneAlarm": 1})

    async def test_extended_subscription_includes_all_supported_blocks(self):
        await self.register_extended()
        self.assertEqual(set(self.client.subscription_targets), {10, 20, 30, 40, 50})
        self.assertNotIn("SFE_State_Armed", self.client.subscription_targets[20])

    async def test_zone_armed_push_updates_only_the_target_attribute(self):
        blocks = self.extended_blocks()
        blocks[1]["elements"].append({"sfetype": "SFE_State_Armed", "value": "False"})
        blocks.append(zone(21, 2, "Door"))
        self.client.subscription_targets.clear()
        self.client._send_and_wait = AsyncMock(return_value=OK)
        await self.client._register_subscription(blocks)
        self.assertIn("SFE_State_Armed", self.client.subscription_targets[20])
        self.assertNotIn("SFE_State_Armed", self.client.subscription_targets[21])
        self.co.data = status(blocks)
        self.client.on_event(event(20, Armed="True"))
        self.client.on_event(event(20, Armed=True))
        self.client.on_event(event(20, Armed=0))
        self.client.on_event(event(21, Armed=True))
        self.co.async_update_listeners.assert_called_once()
        self.assertTrue(self.co.data.zones[0].armed)
        self.assertFalse(self.co.data.zones[0].opened)
        self.assertIsNone(self.co.data.zones[1].armed)
        self.client.on_event(event(20, Armed=False, Opened=True))
        self.assertFalse(self.co.data.zones[0].armed)
        self.assertTrue(self.co.data.zones[0].opened)

    async def test_armed_push_during_poll_and_later_reconciliation(self):
        self.client.subscription_targets[20].append("SFE_State_Armed")
        blocks = self.extended_blocks()
        blocks[1]["elements"].append({"sfetype": "SFE_State_Armed", "value": "False"})

        async def read():
            self.client.on_event(event(Armed=True))
            return status(blocks)

        self.client.async_get_status = read
        self.assertTrue((await self.co._async_update_data()).zones[0].armed)
        self.client.async_get_status = AsyncMock(return_value=status(blocks))
        self.assertFalse((await self.co._async_update_data()).zones[0].armed)

    async def test_fallback_once(self):
        for reply, expected in ((OK, "accepted"), (api.ByAlarmError(3, "register"), "rejected")):
            await self.register_extended(api.ByAlarmError(2, "register"), reply)
            self.assertEqual(self.client._send_and_wait.await_count, 2)
            self.assertEqual(self.client.subscription_status, expected)
            self.assertEqual(self.client.subscription_targets[20], ["SFE_State_Opened"])
            self.assertEqual(set(self.client.subscription_targets), {10, 20})
            report = self.co.ws_observer.report()["subscription"]
            self.assertTrue(report["fallback_to_basic"])
            self.assertEqual(report["extended_error_code"], 2)

    async def test_fallback_filters_buffered_fields(self):
        async def register(*args, **kwargs):
            if not self.client.subscription_fallback:
                self.client.on_event(event(20, Tamper=True, Opened=True))
                raise api.ByAlarmError(2, "register")
            return OK

        async def read():
            self.client.subscription_targets.clear()
            await self.client._register_subscription(self.extended_blocks())
            return status(self.extended_blocks())

        self.client._send_and_wait = register
        self.client.async_get_status = read
        result = await self.co._async_update_data()
        self.assertTrue(result.zones[0].opened)
        self.assertFalse(result.zones[0].tamper)

    async def test_late_zone_after_rejection(self):
        from test_panels import acp, Entry, HomeAssistantError
        panel = acp.ByAlarmPanel(self.co, Entry(), 10, "House", False)

        async def reject():
            raise api.ByAlarmError(23, "doaction")

        task = asyncio.create_task(panel._run_command("Tot", reject()))
        await asyncio.sleep(0)
        self.assertIsNone(panel._pending)
        self.client.on_event(event(Opened=False))
        await asyncio.sleep(.352)
        self.assertFalse(task.done())
        self.client.on_event(event(Opened=True))
        with self.assertRaises(HomeAssistantError) as caught:
            await task
        self.assertEqual(caught.exception.translation_key, "arm_rejected_late_zones")
        self.assertEqual(caught.exception.translation_placeholders, {"zones": "Window"})
        self.assertFalse(self.co._zone_waiters)
        self.co.async_refresh.assert_not_called()

    async def test_arming_attempts_are_bounded(self):
        from test_panels import acp, Entry
        panel = acp.ByAlarmPanel(self.co, Entry(), 10, "House", False)
        for index in range(12):
            await panel._run_command("Tot", asyncio.sleep(0), immediate=index % 2 == 1)
        self.assertEqual(len(self.co.arming_attempts), 10)
        self.assertTrue(self.co.arming_attempts[-1]["immediate"])
        self.assertEqual(self.co.arming_attempts[-2]["outcome"], "superseded")
        self.assertNotIn("Window", str(self.co.arming_attempts))

    async def test_zone_wait_timeout_and_unsubscribed(self):
        with patch.object(asyncio, "wait_for", side_effect=TimeoutError) as wait:
            self.assertFalse(await self.co.async_wait_for_zone_open({99}))
            wait.assert_not_called()
            self.assertFalse(await self.co.async_wait_for_zone_open({20}))
            self.assertEqual(wait.call_args.kwargs["timeout"], 1.0)
        self.assertFalse(self.co._zone_waiters)

    async def test_zone_wait_cancelled(self):
        task = asyncio.create_task(self.co.async_wait_for_zone_open({20}))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.co._zone_waiters)

    async def test_live_exit_visible_only_during_dispatch(self):
        seen = []
        self.co.async_update_listeners.side_effect = lambda: seen.append(set(self.co.live_exit_starts))
        self.client.on_event(event(10, ExitTimeBuzzer="True"))
        self.client.on_event(event(10, Insert="Tot"))
        self.client.on_event(event(10, ExitTimeBuzzer="False"))
        self.assertEqual(seen, [{10}, set(), set()])
        self.assertFalse(self.co.live_exit_starts)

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
                self.client.subscription_status = "pending"
                self.client.on_event(event(Opened=True))
                self.client.subscription_status = outcome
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

    async def test_disabled(self):
        self.setup_live(False)
        self.assertIsNone(self.client.on_event)
        self.co.async_update_listeners.assert_not_called()
        self.assertFalse(self.co.data.zones[0].opened)

    async def test_external_rearm_refreshes_profile_after_exit(self):
        from test_zone_profiles import sample
        co = self.co
        co.hass = object()
        co.config_entry = SimpleNamespace(
            async_create_background_task=lambda hass, coro, name: asyncio.create_task(coro))
        co.profiles = coord_mod.ZoneProfiles(Mock(), None)
        co.profiles.observe(sample())
        co.data = sample("Dis")
        self.client.async_get_status = AsyncMock(return_value=sample("ParA", (False, True)))
        co.async_request_refresh = AsyncMock(side_effect=co._async_update_data)
        self.client.on_event(event(10, Insert="ParA", ExitTimeBuzzer="True"))
        self.assertEqual(co.profiles.data["10"]["modes"]["ParA"], [5])
        self.assertIsNone(co._profile_task)
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            self.client.on_event(event(10, ExitTimeBuzzer="False"))
            await co._profile_task
        co.async_request_refresh.assert_awaited_once()
        self.assertEqual(co.profiles.data["10"]["modes"]["ParA"], [6])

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
            self.assertEqual(c.subscription_status, "waiting")
            c._send_and_wait = AsyncMock(side_effect=[{}, {}, {"result": [AREA, ZONE]}, OK])
            with patch.object(asyncio, "sleep", new_callable=AsyncMock):
                self.co.data = await self.co._async_update_data()
            self.assertEqual(c.subscription_session, 2)
            self.assertEqual(c.subscription_status, "accepted")
            c.on_event(event(Opened=True))
            self.assertTrue(self.co.data.zones[0].opened)
        finally:
            await c.disconnect()


class OriginalSaigLiveTests(unittest.IsolatedAsyncioTestCase):
    """SAIG originale: SS_Area / SS_Service_Saig invece dei blocchi Saig2."""

    def blocks(self, insert="Dis", opened=False, alarm="False"):
        return [
            {"sstype": "SS_Service_Saig", "idsf": 6, "elements": [
                {"sfetype": "SFE_State_Maintenance", "value": "Off"},
                {"sfetype": "SFE_State_AreaArmed", "value": "False"},
                {"sfetype": "SFE_State_AreaAlarm", "value": alarm}]},
            {"sstype": "SS_Area", "idsf": 5, "name": "Casa", "elements": [
                {"sfetype": "SFE_State_Insert", "value": insert}]},
            zone(20, 1, "Window", opened),
            zone(21, 2, "Door"),
        ]

    async def asyncSetUp(self):
        client = self.client = make_client(True)
        client._send_and_wait = AsyncMock(return_value=OK)
        await client._register_subscription(self.blocks())
        self.assertEqual(client.subscription_status, "accepted")
        observer = coord_mod.WebSocketObserver(client)
        entry = SimpleNamespace(options={const.CONF_LIVE_PUSH: True})
        co = self.co = coord_mod.ByAlarmCoordinator(object(), entry, client, 5, observer)
        co.data = status(self.blocks())
        self.assertFalse(co.data.saig2)
        co._published_session = 1
        co.last_update_success = True
        co.async_update_listeners = Mock()

    def test_zone_area_and_service_updates(self):
        self.client.on_event(event(20, Opened="True"))
        self.assertTrue(self.co.data.zones[0].opened)
        self.assertFalse(self.co.data.zones[1].opened)
        for mode in ("Tot", "Int", "Par", "Dis"):
            self.client.on_event(event(5, Insert=mode))
            self.assertEqual(self.co.data.areas[0].insert, mode)
            self.assertEqual(self.co.data.areas[0].armed, mode != "Dis")
        self.client.on_event(event(6, AreaAlarm="True", Maintenance="On"))
        self.assertTrue(self.co.data.area_alarm)
        self.assertTrue(self.co.data.maintenance)
        self.assertEqual(self.co.async_update_listeners.call_count, 6)

    def test_invalid_and_duplicate_values_are_ignored(self):
        old = self.co.data
        self.client.on_event(event(5, Insert="ParA?"))
        self.client.on_event(event(6, AreaAlarm="maybe", Maintenance="Maybe"))
        self.client.on_event(event(20, Opened="False"))
        self.client.on_event(event(6, AreaAlarm="False"))
        self.assertIs(self.co.data, old)
        self.co.async_update_listeners.assert_not_called()

    def test_arm_confirmed_by_push(self):
        self.co._confirm_targets[5] = "Tot"
        self.client.on_event(event(5, Insert="Tot"))
        self.assertNotIn(5, self.co._confirm_targets)
        self.assertEqual(self.co.ws_observer.live_counts["confirmations"], 1)

    def test_full_arming_pushed_as_on(self):
        self.co._confirm_targets[5] = "Tot"
        self.client.on_event(event(5, Insert="On"))
        area = self.co.data.areas[0]
        self.assertEqual((area.insert, area.raw_insert_state, area.armed), ("Tot", "On", True))
        self.assertNotIn(5, self.co._confirm_targets)

    async def test_live_stays_enabled_after_poll(self):
        self.client.async_get_status = AsyncMock(return_value=status(self.blocks(insert="Int")))
        await self.co._async_update_data()
        self.assertTrue(self.co.ws_observer.live_enabled)


if __name__ == "__main__":
    unittest.main()
