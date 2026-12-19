"""Run with python tests/test_sanitize_capture.py."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "sanitize_capture.py"
sys.path.insert(0, str(SCRIPT.parent))
from sanitize_capture import sanitize


class CaptureTests(unittest.TestCase):
    def test_insert_flags_are_opt_in_and_restricted(self):
        frame = {"function": "doaction", "type": "request", "args": [
            {"sfetype": "SFE_Cmd_Insert", "value": json.dumps(
                {"mode": "Tot", "special": True, "forced": False, "pin": "PRIVATE"})},
            {"sfetype": "SFE_Cmd_Insert", "value":
                {"mode": "PRIVATE", "special": 1, "forced": "PRIVATE", "inhibitZones": False}}]}
        raw = json.dumps(frame)
        self.assertNotIn("insert_options", json.dumps(sanitize(raw)))
        report = sanitize(raw, insert_flags=True)
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertEqual([e["insert_options"] for e in report["frames"][0]["elements"]],
                         [{"mode": "Tot", "special": True, "forced": False}, {"inhibitZones": False}])
        frame["type"] = "response"
        self.assertNotIn("insert_options", json.dumps(sanitize(json.dumps(frame), True)))

    def test_secrets_and_unknown_fields_never_pass_through(self):
        frames = [
            {"function": "attach", "token": "PRIVATE", "result": [{"password": "PRIVATE"}]},
            {"function": "doaction", "type": "request", "source": "PRIVATE",
             "params": [{"accesscode": "PRIVATE"}], "args": [
                 {"sfetype": "SFE_Cmd_Insert", "idsf": 987654,
                  "value": json.dumps({"mode": "PRIVATE", "PRIVATE": "PRIVATE"})},
                 {"sfetype": "SFE_Cmd_MemResetAll", "value": "[987654]"}]},
            {"function": "sfdiscovery", "result": [{"name": "PRIVATE", "elements": [
                {"sfetype": "SFE_Cmd_PRIVATE", "value": "PRIVATE"},
                {"sfetype": "SFE_Cmd_Inclusion", "enable": True, "value": "PRIVATE"}]}]},
            {"function": "PRIVATE", "type": "PRIVATE", "error": 987654},
        ]
        result = sanitize(json.dumps(frames))
        for secret in ("PRIVATE", "987654", "token", "accesscode", "password"):
            self.assertNotIn(secret, json.dumps(result))
        actions = result["frames"][1]["elements"]
        self.assertEqual(actions[0]["value_shape"]["fields"], {"mode": "str"})
        self.assertEqual(actions[1]["value_shape"], {"type": "str", "encoded": "list", "items": ["int"]})

    def test_zone_events_are_opt_in_and_capture_local(self):
        frames = [
            {"function": "sfdiscovery", "result": [{"sstype": "SS_Zone", "idsf": 987654,
             "name": "PRIVATE", "elements": [{"sfetype": "SFE_State_Excluded", "value": "False"}]}]},
            {"function": "doaction", "type": "request", "args": [
                {"idsf": 987654, "sfetype": "SFE_Cmd_Inclusion", "value": False}]},
            {"function": "changestatus", "args": [{"idsf": 987654, "elements": [
                {"sfetype": "SFE_State_Excluded", "value": "True"},
                {"sfetype": "SFE_State_Excluded", "value": "PRIVATE"}]},
                {"idsf": 876543, "sfetype": "SFE_State_Opened", "value": 1}]},
        ]
        raw = json.dumps(frames)
        self.assertNotIn("zone_events", json.dumps(sanitize(raw, insert_flags=True)))
        report = sanitize(raw, zone_events=True)
        for secret in ("PRIVATE", "987654", "876543"):
            self.assertNotIn(secret, json.dumps(report))
        events = [e for frame in report["frames"] for e in frame["zone_events"]]
        self.assertEqual([e["zone"] for e in events], ["Z1", "Z1", "Z1", "Z1", "Z2"])
        self.assertEqual([e.get("flag") for e in events], [False, False, True, None, None])

    def test_text_export(self):
        result = sanitize('PRIVATE\n```json\n{"function":"doaction","error":11}\n```')
        self.assertEqual(result["skipped"], 3)
        self.assertEqual(result["frames"][0]["error"], 11)

    def test_cli_preserves_files_and_rejects_bad_input(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "test capture.md"
            out = src.with_suffix(".sanitized.json")
            def run():
                return subprocess.run([sys.executable, str(SCRIPT), str(src)], capture_output=True)
            src.write_bytes(b"PRIVATE")
            self.assertNotEqual(run().returncode, 0)
            self.assertFalse(out.exists())
            raw = '{"function":"attach","password":"PRIVATE"}'.encode("utf-16")
            src.write_bytes(raw)
            self.assertEqual(run().returncode, 0)
            self.assertNotIn(b"PRIVATE", out.read_bytes())
            out.write_bytes(b"existing")
            self.assertNotEqual(run().returncode, 0)
            self.assertEqual(out.read_bytes(), b"existing")
            self.assertEqual(src.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
