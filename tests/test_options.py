"""Exercise the options flow offline using the same stubs as the panel tests."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_panels import PKG, _load, const, partials


class Flow:
    def __init_subclass__(cls, **kwargs):
        pass

    def async_show_form(self, **kwargs):
        return kwargs

    def async_create_entry(self, **kwargs):
        return kwargs

    def async_abort(self, **kwargs):
        return kwargs


def load_flow_module():
    entries = SimpleNamespace(ConfigFlow=Flow, OptionsFlowWithReload=Flow)
    modules = {
        "voluptuous": SimpleNamespace(Schema=dict, Required=lambda key, default=None: (key, default), In=dict),
        "homeassistant": SimpleNamespace(config_entries=entries),
        "homeassistant.core": SimpleNamespace(callback=lambda func: func),
        "homeassistant.const": SimpleNamespace(CONF_HOST="host", CONF_PIN="pin", CONF_USERNAME="username"),
        "homeassistant.data_entry_flow": SimpleNamespace(FlowResult=dict),
        "homeassistant.helpers.selector": SimpleNamespace(
            SelectSelector=lambda config: ("select", config),
            SelectSelectorConfig=lambda **kwargs: kwargs,
            SelectSelectorMode=SimpleNamespace(DROPDOWN="dropdown"),
        ),
    }
    with patch.dict(sys.modules, modules):
        return _load("config_flow")


def load_flow():
    return load_flow_module().ByAlarmOptionsFlow


class OptionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        flow = self.flow = load_flow()()
        flow.config_entry = SimpleNamespace(options={}, entry_id="test")
        self.status = SimpleNamespace(saig2=True, areas=[SimpleNamespace(insert_modes={"Tot": {}})])
        coordinator = SimpleNamespace(data=self.status, last_update_success=True)
        flow.hass = SimpleNamespace(data={const.DOMAIN: {"test": coordinator}})

    async def test_disabled_by_default_without_partials(self):
        form = await self.flow.async_step_init()
        self.assertEqual(form["data_schema"], {("live_push", False): bool, ("exit_delay_seconds", 0): int, ("extended_dialog", False): bool})

    async def test_opt_in_without_partials(self):
        result = await self.flow.async_step_init({"live_push": True})
        self.flow.config_entry.options = result["data"]
        form = await self.flow.async_step_init()
        self.assertEqual(form["data_schema"], {("live_push", True): bool, ("exit_delay_seconds", 0): int, ("extended_dialog", False): bool})

    async def test_save_preserves_mapping_and_explicit_choice(self):
        self.status.areas[0].insert_modes["ParA"] = {}
        self.flow.config_entry.options = {"live_push": True, "other": 1}
        form = await self.flow.async_step_init()
        self.assertIn(("live_push", True), form["data_schema"])
        self.assertEqual(len(form["data_schema"]), 4)
        result = await self.flow.async_step_init({"ParA": "armed_home", "live_push": False})
        saved = result["data"]
        self.assertFalse(saved["live_push"])
        self.assertEqual(saved["other"], 1)
        self.assertEqual(saved[partials.CONF_PARTIAL_MODES]["ParB"], "armed_night")

    async def test_extended_dialog_independent_from_push(self):
        for enabled in (True, False):
            result = await self.flow.async_step_init({"live_push": False, "extended_dialog": enabled})
            self.flow.config_entry.options = result["data"]
            form = await self.flow.async_step_init()
            self.assertIn(("extended_dialog", enabled), form["data_schema"])

    async def test_exit_seconds(self):
        for value in (-1, True, 1.5):
            result = await self.flow.async_step_init({"live_push": False, "exit_delay_seconds": value})
            self.assertEqual(result["errors"]["exit_delay_seconds"], "invalid_seconds")
        result = await self.flow.async_step_init({"live_push": False, "exit_delay_seconds": 75})
        self.assertEqual(result["data"]["exit_delay_seconds"], 75)

    async def test_original_saig_offers_only_push_option(self):
        self.status.saig2 = False
        form = await self.flow.async_step_init()
        self.assertEqual(form["data_schema"], {("live_push", False): bool})
        result = await self.flow.async_step_init({"live_push": True})
        self.assertTrue(result["data"]["live_push"])

    async def test_invalid_mapping_keeps_disabled_toggle(self):
        self.status.areas[0].insert_modes = {"ParA": {}, "ParB": {}}
        form = await self.flow.async_step_init({"ParA": "armed_home", "ParB": "armed_home", "live_push": False})
        self.assertEqual(form["errors"]["base"], "invalid_modes")
        self.assertIn(("live_push", False), form["data_schema"])

    def test_translations(self):
        for path in ("strings.json", "translations/it.json", "translations/en.json"):
            options = json.loads((Path(PKG) / path).read_bytes())["options"]
            self.assertEqual(set(options["step"]["init"]["data"]), {*partials.DEFAULT_MODES, "live_push", "exit_delay_seconds", "extended_dialog"})
            self.assertNotIn("not_saig2", options["abort"])


if __name__ == "__main__":
    unittest.main()
