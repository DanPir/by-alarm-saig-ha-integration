"""Exercise the actual frame reader with in-memory streams, without a gateway."""
import asyncio
import json
import struct
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_panels import api, coord_mod


def frame(first, payload=b""):
    size = len(payload)
    if size < 126:
        return bytes((first, size)) + payload
    if size < 65536:
        return struct.pack("!BBH", first, 126, size) + payload
    return struct.pack("!BBQ", first, 127, size) + payload


class TransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = api.ByAlarmClient(*(["synthetic"] * 7))
        self.observer = coord_mod.WebSocketObserver(self.client)
        self.client.on_event = self.observer.observe
        self.client.connected = True
        self.reader = self.client._reader = asyncio.StreamReader()
        self.writer = self.client._writer = Mock(drain=AsyncMock())

    def pending(self):
        future = asyncio.get_running_loop().create_future()
        self.client._pending["1"] = future
        return future

    async def receive(self, *frames):
        self.reader.feed_data(b"".join(frames))
        self.reader.feed_eof()
        await self.client._reader_loop()

    def assert_control(self, opcode, payload):
        self.writer.write.assert_called_once()
        data = self.writer.write.call_args.args[0]
        self.assertEqual(data[:2], bytes([0x80 | opcode, 0x80 | len(payload)]))
        self.assertEqual(bytes(b ^ data[2 + i % 4] for i, b in enumerate(data[6:])), payload)

    async def insert_reply(self, mode, code, **fields):
        self.client.ensure_connected = AsyncMock()
        self.client._sai_accesscode = Mock(return_value="private-code")
        task = asyncio.create_task(self.client.async_insert_saig2(987654, mode))
        await asyncio.sleep(0)
        msgid = next(iter(self.client._pending))
        self.client._pending[msgid].set_result({"error": code, "function": "doaction", **fields})
        try:
            await task
        finally:
            self.client._pending.pop(msgid, None)

    async def test_arm_rejection_redacts_nested_values(self):
        with self.assertRaises(api.ByAlarmError) as caught:
            await self.insert_reply("ParA", 23, token="private-token", result=[{
                "idsf": 987654, "private-key": "private-value", "value": json.dumps({
                    "openZones": [987654, 987655], "message": "private-zone"
                })
            }])
        self.assertEqual(caught.exception.code, 23)
        diag = self.observer.report()["last_arm_rejection"]
        self.assertEqual(diag["error_code"], 23)
        item = diag["response_shape"]["result"]["sample_types"][0]
        self.assertEqual(item["value"]["encoded_json"]["openzones"]["count"], 2)
        self.assertNotIn("private", json.dumps(diag))
        self.assertNotIn("98765", json.dumps(diag))

    async def test_last_rejection_survives_success_and_disarm(self):
        self.assertIsNone(self.observer.report()["last_arm_rejection"])
        with self.assertRaises(api.ByAlarmError):
            await self.insert_reply("Tot", 23)
        diag = self.observer.report()["last_arm_rejection"]
        self.assertEqual(diag["response_shape"], {})
        await self.insert_reply("Tot", 0)
        with self.assertRaises(api.ByAlarmError):
            await self.insert_reply("Dis", 2)
        self.assertEqual(self.observer.report()["last_arm_rejection"], diag)

    def test_rejection_shape_bounded(self):
        shape = api._rejection_shape({"args": [1] * 1000, "details": "[" * 2000,
                                      "result": [[[[[[["private"]]]]]]]})
        self.assertEqual(len(shape["args"]["sample_types"]), 3)
        self.assertIn("truncated", json.dumps(shape))
        self.assertNotIn("private", json.dumps(shape))

    async def test_fragmented_utf8_with_interleaved_ping_and_pong(self):
        future = self.pending()
        await self.receive(
            frame(0x01, b'{"type":"response","msgid":"1","value":"\xc3'),
            frame(0x89, b"\x00\xff"), frame(0x00), frame(0x8A, b"pong"),
            frame(0x80, b'\xa8"}'),
        )
        self.assertEqual(future.result()["value"], "\u00e8")
        self.assert_control(10, b"\x00\xff")
        counts = self.observer.report()["transport"]
        self.assertEqual([counts[k] for k in ("frames", "messages", "fragmented_messages", "ping", "pong")],
                         [5, 1, 1, 1, 1])

    async def test_collision_does_not_consume_pending_request(self):
        future = self.pending()
        notifications = [frame(0x81, json.dumps({"type": kind, "msgid": "1"}).encode())
                         for kind in ("request", "event", "notification", "unknown")]
        await self.receive(*notifications, frame(0x81, b'{"msgid":1,"type":"response","result":[]}'))
        self.assertEqual(future.result()["result"], [])
        report = self.observer.report()
        self.assertEqual(report["transport"]["id_collisions"], 4)
        self.assertEqual(report["unmatched_total"], 4)
        self.assertEqual(report["matched_responses"], 1)

    async def test_invalid_messages_do_not_hide_next_legacy_reply(self):
        future = self.pending()
        await self.receive(frame(0x81, b"{"), frame(0x82, b"\xff"), frame(0x81, b"[]"),
                           frame(0x81, b'{"msgid":"1","result":[]}'))
        self.assertEqual(future.result()["result"], [])
        counts = self.observer.report()["transport"]
        self.assertEqual(counts["json_errors"], 2)
        self.assertEqual(counts["non_object"], 1)
        self.assertEqual(counts["unclassified"], 1)

    async def test_close_releases_pending_and_does_not_log_reason(self):
        future = self.pending()
        payload = b"\x03\xe8private-canary"
        with self.assertLogs(api.__name__, level="DEBUG") as logs:
            await self.receive(frame(0x88, payload))
        self.assert_control(8, payload)
        self.assertNotIn("private-canary", str(logs.output))
        self.assertFalse(self.client.connected)
        self.assertFalse(self.client._pending)
        self.writer.close.assert_called_once()
        with self.assertRaises(api.ByAlarmConnectionError):
            await future

    async def test_invalid_sequences_and_control_frames(self):
        for data in (frame(0x80), frame(0x01) + frame(0x81), frame(0x09),
                     frame(0x89, b"x" * 126), frame(0x88, b"x"), frame(0x83)):
            with self.subTest(data=data):
                reader = asyncio.StreamReader()
                reader.feed_data(data)
                reader.feed_eof()
                with self.assertRaises(api.ByAlarmConnectionError):
                    await self.client._ws_recv(reader, self.writer)

    async def test_message_limit_is_cumulative(self):
        with patch.object(api, "MAX_WS_MESSAGE_BYTES", 5):
            await self.receive(frame(0x01, b"123"), frame(0x80, b"456"))
        self.assertEqual(self.observer.report()["transport"]["frame_errors"], 1)
        self.assertFalse(self.client.connected)

    async def test_extended_lengths_and_masked_compatibility(self):
        for size in (125, 126, 65535, 65536):
            data = b"x" * size
            for encoded in (frame(0x82, data), api._build_ws_frame(data.decode())):
                self.reader.feed_data(encoded)
                self.assertEqual(await self.client._ws_recv(self.reader, self.writer), data)


if __name__ == "__main__":
    unittest.main()
