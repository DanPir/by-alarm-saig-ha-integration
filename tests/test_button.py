"""Offline checks for native device controls."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from test_panels import Entry, HomeAssistantError, _load, _mod, const, setup
from test_memory_reset import snapshot

_mod("homeassistant.components.button", ButtonEntity=object)
_mod("homeassistant.helpers.entity_registry", async_get=lambda hass: hass.registry)
button = _load("button")


class ButtonTests(unittest.TestCase):
    def buttons(self, data):
        coord, _ = setup(data, 10)
        hass = SimpleNamespace(
            data={const.DOMAIN: {"e1": coord}}, services=AsyncMock(), states=Mock(), registry=Mock()
        )
        out = []
        asyncio.run(button.async_setup_entry(hass, Entry(), out.extend))
        for entity in out:
            entity.hass = hass
            entity._context = object()
        return out

    def test_native_control_without_dialog(self):
        control, = self.buttons(snapshot(False))
        self.assertFalse(control.available)
        control.coordinator.data = snapshot()
        self.assertTrue(control.available)
        panel = "alarm_control_panel.renamed"
        control.hass.registry.async_get_entity_id.return_value = panel
        asyncio.run(control.async_press())
        control.hass.registry.async_get_entity_id.assert_called_once_with(
            "alarm_control_panel", const.DOMAIN, "TESTDUID000001_area_10"
        )
        control.hass.services.async_call.assert_awaited_once_with(
            const.DOMAIN, "reset_alarm_memory", {"entity_id": panel}, blocking=True, context=control._context
        )

    def test_unavailable(self):
        control, = self.buttons(snapshot(enabled=False))
        self.assertFalse(control.available)
        with self.assertRaises(HomeAssistantError):
            asyncio.run(control.async_press())
        control.coordinator.data = snapshot()
        control.hass.registry.async_get_entity_id.return_value = None
        with self.assertRaises(HomeAssistantError):
            asyncio.run(control.async_press())
        control.hass.services.async_call.assert_not_awaited()

    def test_unsupported(self):
        data = snapshot()
        data.saig2 = False
        self.assertEqual(self.buttons(data), [])
        data = snapshot()
        data.areas.append(data.areas[0])
        self.assertEqual(self.buttons(data), [])


if __name__ == "__main__":
    unittest.main()
