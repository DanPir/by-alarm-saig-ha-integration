"""Read-only, per-area arming history."""
import asyncio
import unittest
from unittest.mock import Mock

from test_panels import api, area, coord_mod, setup, status, zone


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
    def setUp(self):
        self.store = Mock()
        self.profiles = coord_mod.ZoneProfiles(self.store, None)
        self.profiles.observe(sample())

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
        profiles.invalidate(sample().areas[0])
        self.assertEqual(select("ParA", {20, 21}), {20, 21})

    def test_incomplete_or_ambiguous_never_filters(self):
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
                self.assertFalse(self.profiles.data.get("10", {}).get("modes"))

    def test_partial_warnings_preserve_general_badges(self):
        coord, (panel,) = setup(sample("Dis"), 10)
        coord.profiles = self.profiles
        self.assertEqual(panel.extra_state_attributes["zone_aperte"], ["Door", "PIR"])
        self.assertEqual(panel.extra_state_attributes["zone_aperte_per_parziale"], {"ParA": ["Door"]})
        error = asyncio.run(panel._arm_rejection({20, 21}, "ParA"))
        self.assertEqual(error.translation_placeholders, {"zones": "Door"})
        self.assertEqual(coord.calls, [])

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


if __name__ == "__main__":
    unittest.main()
