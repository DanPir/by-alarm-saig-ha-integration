"""Read-only, per-area arming history."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from test_panels import HomeAssistantError, api, const, area, coord_mod, setup, status, zone


def sample(mode="ParA", armed=(True, False)):
    blocks = [area(10, "House", mode, "[5,6]", modes='[{"mode":"ParA"},{"mode":"Tot"}]')]
    for index, value in enumerate(armed):
        block = zone(20 + index, 5 + index, ["Door", "PIR"][index], True)
        block["elements"].extend([
            {"sfetype": "SFE_State_Armed", "value": str(value)},
            {"sfetype": "SFE_State_Excluded", "value": "False"},
        ])
        blocks.append(block)
    return status(blocks)


class ProfileTests(unittest.TestCase):
    def test_original_saig_rejects_exclusions_before_refresh_or_arm(self):
        data = status([
            {"sstype": "SS_Area", "idsf": 10, "name": "Casa", "elements": [
                {"sfetype": "SFE_State_Insert", "value": "Dis"}]},
            {"sstype": "SS_Service_Saig", "elements": []},
        ])
        self.assertFalse(data.saig2)
        coord, (panel,) = setup(data, 10)
        coord.async_refresh = AsyncMock()
        coord.async_arm = AsyncMock()
        for mode in ("Tot", "ParA", "ParB", "ParC", "ParD"):
            for immediate in (False, True):
                with self.subTest(mode=mode, immediate=immediate), self.assertRaises(HomeAssistantError):
                    asyncio.run(panel.async_arm_with_exclusions(mode, immediate, "scope.1"))
        coord.async_refresh.assert_not_awaited()
        coord.async_arm.assert_not_called()

    def setUp(self):
        self.store = Mock()
        self.profiles = coord_mod.ZoneProfiles(self.store, None)
        self.profiles.observe(sample())

    def exclusion_panel(self):
        data = sample("Dis")
        data.areas[0].insert_modes["ParA"].update(inhibitZonesAllowed=True, specialAllowed=True)
        coord, (panel,) = setup(data, 10, {const.CONF_EXTENDED_DIALOG: True})
        coord.profiles = self.profiles
        coord.async_arm = AsyncMock()
        return coord, panel, panel.extra_state_attributes["exclusion_confirmations"]["ParA"]

    def test_exclusion_requires_unchanged_review(self):
        for change in ("permission", "immediate", "layout", "armed", "failed", "stale"):
            with self.subTest(change=change):
                coord, panel, token = self.exclusion_panel()
                async def refresh():
                    data = coord.data
                    descriptor = data.areas[0].insert_modes["ParA"]
                    if change == "permission":
                        descriptor["inhibitZonesAllowed"] = False
                    elif change == "immediate":
                        descriptor["specialAllowed"] = False
                    elif change == "layout":
                        data.zones[1].idsf = 81
                    elif change == "armed":
                        data.areas[0].insert = "Tot"
                    elif change == "failed":
                        coord.last_update_success = False
                coord.async_refresh = refresh
                with self.assertRaises(HomeAssistantError):
                    asyncio.run(panel.async_arm_with_exclusions("ParA", True, "old" if change == "stale" else token))
                coord.async_arm.assert_not_awaited()

    def test_irrelevant_pir_does_not_invalidate_confirmation(self):
        for opened in (True, False):
            coord, panel, token = self.exclusion_panel()
            coord.data.zones[1].opened = not opened
            self.assertEqual(panel._exclusion_confirmations()["ParA"], token)
            coord.async_refresh = AsyncMock(side_effect=lambda: setattr(coord.data.zones[1], "opened", opened))
            asyncio.run(panel.async_arm_with_exclusions("ParA", False, token))
            coord.async_arm.assert_awaited_once_with("ParA", 10, special=False, inhibit=True)

    def test_last_relevant_zone_closes_while_pir_stays_open(self):
        coord, panel, token = self.exclusion_panel()
        coord.async_refresh = AsyncMock(side_effect=lambda: setattr(coord.data.zones[0], "opened", False))
        asyncio.run(panel.async_arm_with_exclusions("ParA", True, token))
        coord.async_arm.assert_awaited_once_with("ParA", 10, special=True, inhibit=False)

    def test_only_new_relevant_openings_require_review(self):
        for opening in (True, False):
            coord, panel, _ = self.exclusion_panel()
            self.profiles.observe(sample(armed=(True, True)))
            coord.data.zones[1].opened = not opening
            token = panel._exclusion_confirmations()["ParA"]
            coord.async_refresh = AsyncMock(side_effect=lambda: setattr(coord.data.zones[1], "opened", opening))
            if opening:
                with self.assertRaises(HomeAssistantError):
                    asyncio.run(panel.async_arm_with_exclusions("ParA", False, token))
                coord.async_arm.assert_not_awaited()
            else:
                asyncio.run(panel.async_arm_with_exclusions("ParA", False, token))
                coord.async_arm.assert_awaited_once_with("ParA", 10, special=False, inhibit=True)

    def test_inhibition_is_explicit_and_never_retried(self):
        for immediate in (False, True):
            coord, panel, token = self.exclusion_panel()
            coord.async_arm.side_effect = api.ByAlarmError(23, "doaction")
            with self.assertRaises(HomeAssistantError):
                asyncio.run(panel.async_arm_with_exclusions("ParA", immediate, token))
            coord.async_arm.assert_awaited_once_with("ParA", 10, special=immediate, inhibit=True)
            self.assertTrue(coord.arming_attempts[-1]["inhibit_requested"])

    def test_pir_only_does_not_offer_inhibition(self):
        coord, panel, _ = self.exclusion_panel()
        coord.data.zones[0].opened = False
        self.assertEqual(panel.extra_state_attributes["exclusion_confirmations"], {})

    def test_persistence_replacement_and_fallback(self):
        saved = self.store.async_delay_save.call_args.args[0]()
        self.assertNotIn("Door", str(saved))
        profiles = coord_mod.ZoneProfiles(self.store, saved)
        profiles.observe(sample("Tot", (True, True)))
        dis = sample("Dis")
        profiles.observe(dis)
        def select(mode, active):
            return profiles.partial_activity(dis.areas[0], mode, dis.zones, active)
        self.assertEqual(select("ParA", {20, 21}), {20})
        self.assertEqual(select("ParA", {21}), set())
        self.assertEqual(select("ParB", {21}), {21})
        self.assertEqual(select("Tot", {20, 21}), {20, 21})
        profiles.observe(sample("ParA", (False, True)))
        self.assertEqual(select("ParA", {20, 21}), {21})
        excluded = sample()
        excluded.zones[1].excluded = True
        profiles.observe(excluded)
        profiles.observe(dis)
        self.assertEqual(select("ParA", {20, 21}), {21})

    def test_preserve_last_clean_profile_only_for_unchanged_layout(self):
        for issue in ("excluded", "exit", "unknown", "mixed", "layout", "overlap", "empty", "missing"):
            with self.subTest(issue=issue):
                self.profiles.observe(sample())
                data = sample()
                if issue == "excluded":
                    data.zones[1].excluded = True
                if issue == "exit":
                    data.areas[0].exit_time = True
                if issue == "unknown":
                    data.zones[1].armed = None
                if issue == "layout":
                    data.areas[0].insert = "Dis"
                    data.zones[1].idsf = 77
                if issue == "overlap":
                    data.areas.append(api.AreaStatus(11, "Other", "Dis", False, "", zone_ids=[6]))
                if issue == "empty":
                    data.zones[0].armed = False
                if issue == "missing":
                    data.zones[0].exclusion_known = False
                self.profiles.observe(data, mixed=issue == "mixed")
                expected = {} if issue in ("layout", "overlap") else {"ParA": [5]}
                self.assertEqual(self.profiles.data.get("10", {}).get("modes", {}), expected)
                fresh = coord_mod.ZoneProfiles(Mock(), None)
                fresh.observe(data, mixed=issue == "mixed")
                self.assertFalse(fresh.data.get("10", {}).get("modes"))

    def test_exclusion_then_restart_keeps_card_and_error_in_sync(self):
        data = sample()
        data.zones[0].armed = False
        data.zones[0].excluded = True
        self.profiles.observe(data)
        self.profiles.observe(sample("Dis"))
        saved = self.store.async_delay_save.call_args.args[0]()
        coord, (panel,) = setup(sample("Dis"), 10)
        coord.profiles = coord_mod.ZoneProfiles(Mock(), saved)
        coord.profiles.observe(coord.data)
        coord.data.areas[0].insert_modes["ParA"]["inhibitZonesAllowed"] = True
        attrs = panel.extra_state_attributes
        self.assertIn("ParA", attrs["exclusion_confirmations"])
        self.assertEqual(attrs["zone_aperte_per_parziale"]["ParA"], ["Door"])
        coord.async_arm = AsyncMock(side_effect=api.ByAlarmError(23, "doaction"))
        with self.assertRaises(HomeAssistantError) as caught:
            asyncio.run(panel.async_alarm_arm_night())
        self.assertEqual(caught.exception.translation_placeholders, {"zones": "Door"})
        record, = coord.arming_attempts
        self.assertEqual(record["open_at_reply"], 2)
        self.assertEqual(record["relevant_at_reply"], 1)

    def test_partial_warnings_preserve_general_badges(self):
        coord, (panel,) = setup(sample("Dis"), 10)
        coord.profiles = self.profiles
        self.assertEqual(panel.extra_state_attributes["zone_aperte"], ["Door", "PIR"])
        self.assertEqual(panel.extra_state_attributes["zone_aperte_per_parziale"], {"ParA": ["Door"]})
        error = asyncio.run(panel._arm_rejection({20, 21}, "ParA"))
        self.assertEqual(error.translation_placeholders, {"zones": "Door"})
        self.assertEqual(coord.calls, [])

    def test_unrelated_pir_does_not_hide_delayed_window(self):
        for push in (True, False):
            data = sample("Dis")
            data.zones[0].opened = False
            coord, (panel,) = setup(data, 10)
            coord.profiles = self.profiles
            coord.async_arm = AsyncMock(side_effect=api.ByAlarmError(23, "doaction"))
            coord.async_wait_for_zone_open = AsyncMock(return_value={20} if push else set())
            coord.async_refresh = AsyncMock(side_effect=lambda: setattr(data.zones[0], "opened", True))
            with self.assertRaises(HomeAssistantError) as caught:
                asyncio.run(panel.async_alarm_arm_night())
            coord.async_wait_for_zone_open.assert_awaited_once_with({20})
            self.assertEqual(coord.async_refresh.await_count, int(not push))
            coord.async_arm.assert_awaited_once_with("ParA", 10)
            self.assertEqual(caught.exception.translation_placeholders, {"zones": "Door"})
            record, = coord.arming_attempts
            self.assertEqual(record["error"], 23)
            self.assertEqual(record["outcome"], "rejected")
            self.assertEqual(record["open_before"], 1)
            self.assertEqual(record["relevant_before"], 0)
            self.assertEqual(record["relevant_at_reply"], 0)
            self.assertEqual(record["relevant_observed"], 1)
            self.assertEqual("late_push_ms" in record, push)
            self.assertNotIn("Door", str(record))

    def test_transient_opening_during_request(self):
        data = sample("Dis")
        data.zones[0].opened = False
        coord, (panel,) = setup(data, 10)
        coord.profiles = self.profiles
        async def reject(*args):
            for opened in (True, False):
                data.zones[0].opened = opened
                panel._handle_coordinator_update()
            raise api.ByAlarmError(23, "doaction")
        coord.async_arm = reject
        with self.assertRaises(HomeAssistantError) as caught:
            asyncio.run(panel.async_alarm_arm_night())
        self.assertEqual(caught.exception.translation_placeholders, {"zones": "Door"})
        self.assertFalse(coord.arming_attempts[0]["late_activity"])

    def test_pir_only_sends_one_normal_partial_request(self):
        data = sample("Dis")
        data.zones[0].opened = False
        coord, (panel,) = setup(data, 10)
        coord.profiles = self.profiles
        self.assertEqual(panel.extra_state_attributes["zone_aperte"], ["PIR"])
        self.assertEqual(panel.extra_state_attributes["zone_aperte_per_parziale"], {"ParA": []})
        asyncio.run(panel.async_alarm_arm_night())
        self.assertEqual(coord.calls, [("arm", "ParA", 10)])
        self.assertFalse(any(z.excluded for z in data.zones))
        record, = coord.arming_attempts
        self.assertTrue(record["profile_known"])
        self.assertEqual(record["outcome"], "awaiting_confirmation")
        coord.data = sample("ParA")
        coord.data.areas[0].exit_time = True
        panel._handle_coordinator_update()
        self.assertEqual(record["outcome"], "exit_delay")
        coord.data.areas[0].exit_time = False
        panel._handle_coordinator_update()
        self.assertEqual(record["outcome"], "confirmed")


if __name__ == "__main__":
    unittest.main()
