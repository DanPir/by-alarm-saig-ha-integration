"""Offline tests for tools/byalarm_sai_client.py: session attach port and
client profile selection (same rules as the integration's api.py)."""
import importlib.util
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "byalarm_sai_client", ROOT / "tools" / "byalarm_sai_client.py"
)
tool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tool
spec.loader.exec_module(tool)


def make_client(profile="auto"):
    return tool.ByAlarmClient(
        host="192.0.2.10",
        username="user@example.com",
        useruid="00000000-0000-0000-0000-000000000001",
        duid="TESTDUID000001",
        device_password="secret",
        source_uid="source",
        pin="000000",
        client_profile=profile,
    )


class FakePhases:
    """Replaces the network phases with scripted outcomes."""

    def __init__(self, client, session_port, attach_results):
        self.calls = []
        self.attach_results = list(attach_results)
        client._session_phase = lambda: session_port
        client._attach_phase = self.attach
        client.disconnect = lambda: None

    def attach(self, port, profile):
        self.calls.append((port, profile))
        result = self.attach_results.pop(0)
        if isinstance(result, Exception):
            raise result


class SessionAttachPortTests(unittest.TestCase):
    def test_parsing(self):
        ok = json.dumps({"error": 0, "result": [{"communication": {"ipport": 20616}}]})
        cases = [
            (ok, 20616),
            (ok.encode(), 20616),
            (None, 20615),
            (b"", 20615),
            ("not json", 20615),
            (json.dumps({"error": 8, "result": []}), 20615),
            (json.dumps({"error": 0, "result": []}), 20615),
            (json.dumps({"error": 0, "result": [{"communication": {}}]}), 20615),
            (json.dumps({"error": 0, "result": [{"communication": {"ipport": "x"}}]}), 20615),
            (json.dumps({"error": 0, "result": [{"communication": {"ipport": 70000}}]}), 20615),
            (json.dumps([1, 2]), 20615),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(tool.session_attach_port(raw, 20615), expected)


class ClientProfileTests(unittest.TestCase):
    def test_auto_uses_installer_first(self):
        client = make_client()
        fake = FakePhases(client, 20616, [None])
        client.connect()
        self.assertEqual(fake.calls, [(20616, "installer")])
        self.assertEqual(client.client_profile_used, "installer")
        self.assertEqual(client.attach_port, 20616)

    def test_auto_falls_back_to_user_after_rejection(self):
        client = make_client()
        fake = FakePhases(client, 20616, [tool.ByAlarmError(2, "attach"), None])
        client.connect()
        self.assertEqual(fake.calls, [(20616, "installer"), (20616, "user")])
        self.assertEqual(client.client_profile_used, "user")

    def test_no_fallback_on_invalid_target_or_password(self):
        for code in (3, 21):
            with self.subTest(code=code):
                client = make_client()
                fake = FakePhases(client, 20615, [tool.ByAlarmError(code, "attach"), None])
                with self.assertRaises(tool.ByAlarmError):
                    client.connect()
                self.assertEqual(fake.calls, [(20615, "installer")])

    def test_both_profiles_rejected_raises_last_error(self):
        client = make_client()
        FakePhases(client, 20615, [tool.ByAlarmError(2, "attach"), tool.ByAlarmError(13, "attach")])
        with self.assertRaises(tool.ByAlarmError) as ctx:
            client.connect()
        self.assertEqual(ctx.exception.code, 13)

    def test_explicit_profiles_do_not_fall_back(self):
        for profile in ("installer", "user"):
            with self.subTest(profile=profile):
                client = make_client(profile)
                fake = FakePhases(client, 20615, [tool.ByAlarmError(2, "attach"), None])
                with self.assertRaises(tool.ByAlarmError):
                    client.connect()
                self.assertEqual(fake.calls, [(20615, profile)])

    def test_connection_errors_are_not_retried(self):
        client = make_client()
        fake = FakePhases(client, 20615, [ConnectionError("reset"), None])
        with self.assertRaises(ConnectionError):
            client.connect()
        self.assertEqual(len(fake.calls), 1)

    def test_unknown_profile_is_rejected(self):
        with self.assertRaises(ValueError):
            make_client("admin")


if __name__ == "__main__":
    unittest.main()
