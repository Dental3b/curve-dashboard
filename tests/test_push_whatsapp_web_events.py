"""The WhatsApp Web push script prints counts and does not echo phones."""
import io
import json
import os
from pathlib import Path
import sys
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import push_whatsapp_web_events as client

PHONE = "+14045550123"
DIGITS = "14045550123"
PRIVATE = "molar pain private"
URL = "https://receiver.example.run.app"


class FakeResponse:
    def __init__(self, raw, status=200):
        self._raw = raw
        self.status = status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def ok_body(**overrides):
    payload = {"ok": True, "received": 1, "accepted": 1, "duplicate": 0, "skipped_before_capture": 0}
    payload.update(overrides)
    return json.dumps(payload).encode()


class PushClientTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "events.json"
        self.calls = []

    def write(self, payload):
        self.path.write_text(json.dumps(payload), encoding="utf-8")

    def invoke(self, opener, env=None, payload=None):
        self.write({"events": [self.record()]} if payload is None else payload)
        stdout, stderr = io.StringIO(), io.StringIO()
        values = {"WHATSAPP_INGEST_URL": URL, "INGEST_API_TOKEN": "ingest-test"}
        if env is not None:
            values.update(env)
        with patch.dict(os.environ, values, clear=False), \
                patch.object(client, "_default_opener", return_value=opener), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = client.main([str(self.path)])
        return code, stdout.getvalue(), stderr.getvalue()

    def record(self, event_id="msg-a1b2c3d4", **extra):
        item = {"phone": PHONE, "timestamp": "2026-11-15T18:42:11Z", "id": event_id}
        item.update(extra)
        return item

    def assert_silent(self, output):
        for secret in (PHONE, DIGITS, "4045550123", PRIVATE, "ingest-test", "msg-a1b2c3d4"):
            self.assertNotIn(secret, output)

    def test_prints_counts_and_posts_bearer_token(self):
        def opener(request, timeout=None):
            self.calls.append(request)
            return FakeResponse(ok_body())

        code, stdout, stderr = self.invoke(opener)
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(stdout, "received=1\naccepted=1\nduplicate=0\nskipped_before_capture=0\n")
        self.assert_silent(stdout)
        request = self.calls[0]
        self.assertEqual(request.full_url, URL + "/api/ingest-events")
        self.assertEqual(request.get_header("Authorization"), "Bearer ingest-test")
        self.assertEqual(json.loads(request.data), {"events": [self.record()]})

    def test_rerun_posts_the_same_body(self):
        def opener(request, timeout=None):
            self.calls.append(request.data)
            accepted = 1 if len(self.calls) == 1 else 0
            duplicate = 0 if accepted else 1
            return FakeResponse(ok_body(received=1, accepted=accepted, duplicate=duplicate))

        first, out1, err1 = self.invoke(opener)
        second, out2, err2 = self.invoke(opener)
        self.assertEqual(first, 0)
        self.assertEqual(second, 0)
        self.assertEqual(self.calls[0], self.calls[1])
        self.assertIn("duplicate=1", out2)
        self.assert_silent(out1 + out2 + err1 + err2)

    def test_extra_fields_are_not_uploaded(self):
        def opener(request, timeout=None):
            raise AssertionError("event with extra fields was uploaded")

        code, stdout, stderr = self.invoke(opener, payload={"events": [self.record(text=PRIVATE)]})
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn("invalid request", stderr)
        self.assertIn("index=0", stderr)
        self.assert_silent(stdout + stderr)

    def test_chunks_and_keeps_going_only_after_success(self):
        events = [self.record(event_id=f"msg-{index:08d}") for index in range(client.MAX_BATCH + 1)]

        def opener(request, timeout=None):
            self.calls.append(json.loads(request.data)["events"])
            if len(self.calls) == 1:
                return FakeResponse(ok_body(received=client.MAX_BATCH, accepted=client.MAX_BATCH))
            body = json.dumps({"error": "invalid request", "index": 0, "phone": PHONE, "text": PRIVATE}).encode()
            raise urllib.error.HTTPError(request.full_url, 400, "bad", hdrs=None, fp=io.BytesIO(body))

        code, stdout, stderr = self.invoke(opener, payload={"events": events})
        self.assertEqual(code, 2)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.calls[0]), client.MAX_BATCH)
        self.assertEqual(len(self.calls[1]), 1)
        self.assertIn("accepted=500", stdout)
        self.assertIn("index=500", stderr)
        self.assert_silent(stdout + stderr)

    def test_http_url_and_missing_token_do_not_call_the_network(self):
        def opener(request, timeout=None):
            raise AssertionError("network call")

        code, stdout, stderr = self.invoke(opener, env={"WHATSAPP_INGEST_URL": "http://receiver.example.run.app"})
        self.assertEqual(code, 2)
        self.assertIn("invalid ingest url", stderr)
        self.assertEqual(stdout, "")
        missing, out2, err2 = self.invoke(opener, env={"INGEST_API_TOKEN": ""})
        self.assertEqual(missing, 2)
        self.assertIn("unauthorized", err2)
        self.assert_silent(stdout + stderr + out2 + err2)

    def test_error_body_phone_is_not_printed(self):
        def opener(request, timeout=None):
            body = json.dumps({"error": "unauthorized", "phone": PHONE, "detail": PRIVATE}).encode()
            raise urllib.error.HTTPError(request.full_url, 401, "no", hdrs=None, fp=io.BytesIO(body))

        code, stdout, stderr = self.invoke(opener)
        self.assertEqual(code, 2)
        self.assertIn("status=401", stderr)
        self.assertIn("unauthorized", stderr)
        self.assert_silent(stdout + stderr)

    def test_redirects_are_not_followed(self):
        self.assertIsNone(client._RejectRedirect().redirect_request(None, None, 302, "found", {}, "https://other.example/"))

    def test_list_file_is_accepted(self):
        def opener(request, timeout=None):
            self.calls.append(json.loads(request.data))
            return FakeResponse(ok_body())

        code, stdout, stderr = self.invoke(opener, payload=[self.record()])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[0]["events"], [self.record()])
        self.assertIn("accepted=1", stdout)
        self.assert_silent(stdout + stderr)


if __name__ == "__main__":
    unittest.main()
