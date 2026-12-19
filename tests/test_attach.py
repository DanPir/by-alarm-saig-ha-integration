"""Session/attach handshake: attach port from the session reply and client profiles.

Runs offline with in-memory streams and the same Home Assistant stand-ins as
the other tests: no gateway is contacted.
"""
import asyncio
import json
import struct
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_panels import _load, api, const
from test_options import load_flow_module

ATTACH_OK = {"error": 0, "function": "attach",
             "result": [{"token": "session-token", "secureinfo": {"publickey": "key"}}]}


def server_frame(text):
    """Unmasked text frame, as the gateway sends it."""
    payload = text.encode()
    if len(payload) < 126:
        return bytes((0x81, len(payload))) + payload
    return struct.pack("!BBH", 0x81, 126, len(payload)) + payload


def session_reply(ipport=None, error=0):
    communication = {"ipaddress": "192.0.2.10"}
    if ipport is not None:
        communication["ipport"] = ipport
    return json.dumps({"type": "response", "function": "session", "msgid": "1",
                       "error": error, "result": [{"communication": communication}]})


class HandshakeHarness(unittest.IsolatedAsyncioTestCase):
    """Fake sockets: every session socket answers with ``self.session_text``."""

    def make_client(self, profile=api.CLIENT_PROFILE_AUTO, username="someone@example.com"):
        client = api.ByAlarmClient("192.0.2.10", username, "uid", "gateway", "device-pw",
                                   "client", "1234", client_profile=profile)
        self.opened_ports = []
        self.session_text = session_reply()

        async def open_ws(port=None):
            self.opened_ports.append(port)
            writer = Mock(drain=AsyncMock())
            reader = asyncio.StreamReader()
            if len(self.opened_ports) % 2 == 1:  # session socket: one reply, then EOF
                if self.session_text is not None:
                    reader.feed_data(server_frame(self.session_text))
                reader.feed_eof()
            return reader, writer

        client._open_ws = open_ws
        client._local_ip = Mock(return_value="192.0.2.20")
        client._keepalive_loop = AsyncMock()
        self.attach_args = []
        self.client = client
        return client

    def reply_to_attach(self, *replies):
        replies = list(replies)

        async def send_and_wait(function, args=None, params=None, timeout=None):
            self.assertEqual(function, "attach")
            self.attach_args.append(args[0])
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.client._send_and_wait = send_and_wait

    def clientinfo(self):
        return [(a["clientinfo"]["clienttag"], a["clientinfo"]["protocolversion"]) for a in self.attach_args]

    async def asyncTearDown(self):
        if hasattr(self, "client"):
            await self.client.disconnect()


class SessionPortTests(HandshakeHarness):
    async def test_attach_uses_port_from_session_reply(self):
        self.make_client()
        self.session_text = session_reply(ipport=20616)
        self.reply_to_attach(ATTACH_OK)
        await self.client.connect()
        # first socket: session on the configured port; second: attach on the returned one
        self.assertEqual(self.opened_ports, [None, 20616])
        self.assertTrue(self.client.connected)

    async def test_attach_falls_back_to_configured_port_without_ipport(self):
        self.make_client()
        self.session_text = session_reply()
        self.reply_to_attach(ATTACH_OK)
        await self.client.connect()
        self.assertEqual(self.opened_ports, [None, const.DEFAULT_PORT])

    async def test_attach_falls_back_to_configured_port_without_session_reply(self):
        self.make_client()
        self.session_text = None
        self.reply_to_attach(ATTACH_OK)
        await self.client.connect()
        self.assertEqual(self.opened_ports, [None, const.DEFAULT_PORT])

    def test_session_port_parsing(self):
        default = 20615
        cases = {
            session_reply(ipport=20616): 20616,
            session_reply(ipport="20617"): 20617,
            session_reply(ipport=20616).encode(): 20616,
            session_reply(): default,
            session_reply(ipport=20616, error=16): default,
            session_reply(ipport=0): default,
            session_reply(ipport=70000): default,
            session_reply(ipport="x"): default,
            '{"result": []}': default,
            "[]": default,
            "not json": default,
            b"\xff": default,
            "": default,
            None: default,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(api._session_attach_port(raw, default), expected)

class ClientProfileTests(HandshakeHarness):
    async def test_auto_tries_installer_first(self):
        self.make_client()
        self.reply_to_attach(ATTACH_OK)
        await self.client.connect()
        self.assertEqual(self.clientinfo(), [("instapp", "2.2")])
        self.assertEqual(self.client.client_profile_used, api.CLIENT_PROFILE_INSTALLER)

    async def test_auto_falls_back_to_user_after_rejected_attach(self):
        self.make_client()
        self.session_text = session_reply(ipport=20616)
        self.reply_to_attach(api.ByAlarmError(2, "attach"), ATTACH_OK)
        await self.client.connect()
        self.assertEqual(self.clientinfo(), [("instapp", "2.2"), ("userapp", "2.4")])
        self.assertEqual(self.client.client_profile_used, api.CLIENT_PROFILE_USER)
        self.assertTrue(self.client.connected)
        # the fallback opens a new session too, and attaches on its port again
        self.assertEqual(self.opened_ports, [None, 20616, None, 20616])

    async def test_auto_does_not_fall_back_when_another_profile_cannot_help(self):
        for code in api.NO_PROFILE_FALLBACK_ERRORS:
            with self.subTest(code=code):
                self.make_client()
                self.reply_to_attach(api.ByAlarmError(code, "attach"))
                with self.assertRaises(api.ByAlarmAuthError) as caught:
                    await self.client.connect()
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(self.clientinfo(), [("instapp", "2.2")])
                self.assertFalse(self.client.connected)

    async def test_auto_reports_last_rejection_when_both_profiles_fail(self):
        self.make_client()
        self.reply_to_attach(api.ByAlarmError(2, "attach"), api.ByAlarmError(13, "attach"))
        with self.assertRaises(api.ByAlarmAuthError) as caught:
            await self.client.connect()
        self.assertEqual(caught.exception.code, 13)
        self.assertEqual(len(self.attach_args), 2)
        self.assertIsNone(self.client.client_profile_used)

    async def test_explicit_user_profile_skips_installer(self):
        self.make_client(api.CLIENT_PROFILE_USER)
        self.reply_to_attach(ATTACH_OK)
        await self.client.connect()
        self.assertEqual(self.clientinfo(), [("userapp", "2.4")])

    async def test_explicit_installer_profile_has_no_fallback(self):
        self.make_client(api.CLIENT_PROFILE_INSTALLER)
        self.reply_to_attach(api.ByAlarmError(2, "attach"), ATTACH_OK)
        with self.assertRaises(api.ByAlarmAuthError) as caught:
            await self.client.connect()
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.clientinfo(), [("instapp", "2.2")])

    async def test_profile_is_not_guessed_from_username(self):
        # installer accounts log in with an email too: the email must not pick "user"
        for username in ("installer@example.com", "not-an-email"):
            with self.subTest(username=username):
                self.make_client(username=username)
                self.reply_to_attach(ATTACH_OK)
                await self.client.connect()
                self.assertEqual(self.clientinfo(), [("instapp", "2.2")])
                await self.client.disconnect()

    def test_unknown_profile_is_rejected(self):
        with self.assertRaises(ValueError):
            api.ByAlarmClient("h", "u", "uid", "d", "p", "s", "1", client_profile="userapp")


class FakeClient:
    """Stand-in for ByAlarmClient in the config flow: records how it was built."""

    instances = []
    resolved = api.CLIENT_PROFILE_USER

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.client_profile_used = None
        FakeClient.instances.append(self)

    async def connect(self):
        profile = self.kwargs["client_profile"]
        self.client_profile_used = FakeClient.resolved if profile == api.CLIENT_PROFILE_AUTO else profile

    async def async_get_status(self):
        return SimpleNamespace(areas=[SimpleNamespace(idsf=21001, name="Casa")])

    async def disconnect(self):
        pass


USER_INPUT = {"host": "192.0.2.10", "username": "someone@example.com", "useruid": "uid",
              "duid": "gateway", "device_password": "device-pw", "pin": "1234"}


class ConfigFlowProfileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow_mod = load_flow_module()
        FakeClient.instances = []
        patcher = patch.object(self.flow_mod, "ByAlarmClient", FakeClient)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_user_step_defaults_to_auto(self):
        self.assertIn((const.CONF_CLIENT_PROFILE, api.CLIENT_PROFILE_AUTO), self.flow_mod.STEP_USER_SCHEMA)

    async def test_user_step_saves_the_profile_that_attached(self):
        flow = self.flow_mod.ConfigFlow()
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = Mock()
        result = await flow.async_step_user({**USER_INPUT, const.CONF_CLIENT_PROFILE: api.CLIENT_PROFILE_AUTO})
        self.assertEqual(FakeClient.instances[0].kwargs["client_profile"], api.CLIENT_PROFILE_AUTO)
        # "auto" resolved to "user": runtime reconnections go straight to it
        self.assertEqual(result["data"][const.CONF_CLIENT_PROFILE], api.CLIENT_PROFILE_USER)

    async def test_user_step_keeps_explicit_profile(self):
        flow = self.flow_mod.ConfigFlow()
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = Mock()
        result = await flow.async_step_user({**USER_INPUT, const.CONF_CLIENT_PROFILE: api.CLIENT_PROFILE_INSTALLER})
        self.assertEqual(FakeClient.instances[0].kwargs["client_profile"], api.CLIENT_PROFILE_INSTALLER)
        self.assertEqual(result["data"][const.CONF_CLIENT_PROFILE], api.CLIENT_PROFILE_INSTALLER)

    async def test_reauth_updates_the_saved_profile(self):
        entry = SimpleNamespace(data={**USER_INPUT, "source_uid": "client", "area_idsf": 21001})
        flow = self.flow_mod.ConfigFlow()
        flow.hass = SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=lambda entry_id: entry))
        flow.context = {"entry_id": "entry"}
        flow.async_update_reload_and_abort = lambda entry, data, reason: {"data": data, "reason": reason}
        result = await flow.async_step_reauth_confirm({
            "username": USER_INPUT["username"], "useruid": "uid", "device_password": "new-pw",
            "pin": "1234", const.CONF_CLIENT_PROFILE: api.CLIENT_PROFILE_AUTO,
        })
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(result["data"][const.CONF_CLIENT_PROFILE], api.CLIENT_PROFILE_USER)
        self.assertEqual(result["data"]["source_uid"], "client")


LEGACY_ENTRY_DATA = {**USER_INPUT, "source_uid": "client", "area_idsf": 21001}  # no client_profile


def load_init_module():
    """The integration's __init__ with the few extra Home Assistant stand-ins it imports."""
    modules = {
        "voluptuous": SimpleNamespace(Required=str, In=tuple),
        "homeassistant.components.http": SimpleNamespace(StaticPathConfig=lambda *a: a),
        "homeassistant.const": SimpleNamespace(
            CONF_HOST="host", CONF_PIN="pin", CONF_USERNAME="username",
            EVENT_HOMEASSISTANT_STARTED="homeassistant_started",
            Platform=SimpleNamespace(ALARM_CONTROL_PANEL="alarm_control_panel", BINARY_SENSOR="binary_sensor",
                               BUTTON="button", SENSOR="sensor"),
        ),
        "homeassistant.loader": SimpleNamespace(async_get_integration=AsyncMock()),
        "homeassistant.helpers": SimpleNamespace(service=Mock()),
        "homeassistant.core": SimpleNamespace(Event=object, HomeAssistant=object, callback=lambda f: f),
    }
    with patch.dict(sys.modules, modules):
        return _load("__init__")


class LegacyEntryTests(unittest.IsolatedAsyncioTestCase):
    """Entries created before the "Account type" option have no client_profile."""

    async def test_memory_reset_action(self):
        init = load_init_module()
        hass = object()
        self.assertTrue(await init.async_setup(hass, {}))
        register = init.service.async_register_platform_entity_service
        self.assertEqual(register.call_count, 3)
        register.assert_any_call(
            hass, const.DOMAIN, "arm_with_exclusions", entity_domain="alarm_control_panel",
            schema={"mode": ("Tot", "ParA", "ParB", "ParC", "ParD"), "immediate": bool,
                    "confirmation": str}, func="async_arm_with_exclusions")
        register.assert_any_call(
            hass, const.DOMAIN, "reset_alarm_memory", entity_domain="alarm_control_panel",
            schema={}, func="async_reset_alarm_memory")
        register.assert_any_call(
            hass, const.DOMAIN, "arm_immediate", entity_domain="alarm_control_panel",
            schema={"mode": ("Tot", "ParA", "ParB", "ParC", "ParD")}, func="async_arm_immediate")

    async def setup_with(self, data):
        init = load_init_module()
        built = []

        class RecordingClient:
            def __init__(self, **kwargs):
                built.append(kwargs)

            async def connect(self):
                raise api.ByAlarmConnectionError("offline")  # stop the setup right after

        entry = SimpleNamespace(data=data, options={}, entry_id="entry")
        with patch.object(init, "ByAlarmClient", RecordingClient), \
                patch.object(init, "_async_register_card", AsyncMock()):
            with self.assertRaises(Exception):
                await init.async_setup_entry(SimpleNamespace(data={}), entry)
        return built[0]

    async def test_legacy_entry_connects_with_auto(self):
        kwargs = await self.setup_with(dict(LEGACY_ENTRY_DATA))
        self.assertEqual(kwargs["client_profile"], api.CLIENT_PROFILE_AUTO)

    async def test_saved_profile_is_used(self):
        kwargs = await self.setup_with({**LEGACY_ENTRY_DATA, const.CONF_CLIENT_PROFILE: api.CLIENT_PROFILE_USER})
        self.assertEqual(kwargs["client_profile"], api.CLIENT_PROFILE_USER)

    async def test_auto_on_a_legacy_entry_still_attaches_as_installer_first(self):
        # same behaviour as before the option existed: instapp / 2.2 on the first attempt
        client = api.ByAlarmClient("192.0.2.10", "someone@example.com", "uid", "gateway", "device-pw",
                                   "client", "1234", client_profile=api.CLIENT_PROFILE_AUTO)
        self.assertEqual(client.client_profile, api.CLIENT_PROFILE_AUTO)
        self.assertEqual(api.CLIENT_PROFILES[api.CLIENT_PROFILE_INSTALLER], ("instapp", "2.2"))

    def test_reauth_form_of_a_legacy_entry_defaults_to_auto(self):
        flow_mod = load_flow_module()
        flow = flow_mod.ConfigFlow()
        flow.hass = SimpleNamespace(config_entries=SimpleNamespace(
            async_get_entry=lambda entry_id: SimpleNamespace(data=dict(LEGACY_ENTRY_DATA))))
        flow.context = {"entry_id": "entry"}
        form = asyncio.run(flow.async_step_reauth_confirm())
        self.assertIn((const.CONF_CLIENT_PROFILE, api.CLIENT_PROFILE_AUTO), form["data_schema"])


if __name__ == "__main__":
    unittest.main()
