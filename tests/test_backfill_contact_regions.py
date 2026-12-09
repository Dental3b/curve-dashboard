"""The area-code backfill prints counts and does not echo phone numbers."""
import io
import json
import os
from pathlib import Path
import sys
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backfill_contact_regions as client

PHONE = "+12125550199"
DIGITS = "12125550199"
PRIVATE = "private molar note"
TOKEN = "ingest-secret-value"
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


def server_body(**overrides):
    payload = {
        "ok": True,
        "dry_run": False,
        "received": 1,
        "invalid": 0,
        "duplicate": 0,
        "not_found": 0,
        "classified": 1,
        "atlanta": 0,
        "us_other": 1,
        "international": 0,
        "phones": [PHONE],
    }
    payload.update(overrides)
    return json.dumps(payload).encode()


class BackfillScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "phones.txt"
        self.calls = []

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")

    def invoke(self, args, opener=None, env=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        values = {"WHATSAPP_INGEST_URL": URL, "INGEST_API_TOKEN": TOKEN}
        if env is not None:
            values.update(env)
        with patch.dict(os.environ, values, clear=False), \
                patch.object(client, "_default_opener", return_value=opener or self.fail_open), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = client.main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def fail_open(self, request, timeout=None):
        raise AssertionError("dry run must not send numbers")

    def assert_silent(self, output):
        for secret in (PHONE, DIGITS, "2125550199", PRIVATE, TOKEN, "4045550100"):
            self.assertNotIn(secret, output)

    def test_dry_run_tallies_area_codes_and_sends_nothing(self):
        self.write("\n".join([
            "# december export",
            PHONE,
            "2125550199",
            "+1 (404) 555-0100",
            "+52 55 1234 5678",
            "nope",
            "",
        ]))
        code, stdout, stderr = self.invoke([str(self.path), "--dry-run"])
        self.assertEqual(code, 0, stderr)
        self.assertIn("window=2026-12-01..2026-12-31", stdout)
        self.assertIn("file_received=5", stdout)
        self.assertIn("file_invalid=1", stdout)
        self.assertIn("file_duplicate=1", stdout)
        self.assertIn("file_atlanta=1", stdout)
        self.assertIn("file_us_other=1", stdout)
        self.assertIn("file_international=1", stdout)
        self.assertIn("file_area_212=1", stdout)
        self.assertIn("file_area_404=1", stdout)
        self.assertIn("Dry run only. No numbers were sent.", stdout)
        self.assert_silent(stdout)
        self.assert_silent(stderr)

    def test_events_file_sends_phones_only(self):
        payload = {"events": [{
            "phone": PHONE,
            "timestamp": "2026-12-02T15:00:00Z",
            "id": "msg-a1b2c3d4",
            "text": PRIVATE,
        }]}
        self.write(json.dumps(payload))

        def opener(request, timeout=None):
            self.calls.append(request)
            return FakeResponse(server_body(dry_run=True))

        code, stdout, stderr = self.invoke([str(self.path), "--check"], opener=opener)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.calls), 1)
        body = json.loads(self.calls[0].data.decode())
        self.assertEqual(set(body), {"phones", "dry_run"})
        self.assertEqual(body["phones"], [DIGITS])
        self.assertTrue(body["dry_run"])
        self.assertNotIn(PRIVATE, self.calls[0].data.decode())
        self.assertIn("Check only. Nothing was written.", stdout)
        self.assert_silent(stdout)
        self.assert_silent(stderr)
        self.assertIn(TOKEN, self.calls[0].get_header("Authorization"))

    def test_apply_stores_and_does_not_print_an_echoed_phone(self):
        self.write(PHONE + "\n")

        def opener(request, timeout=None):
            self.calls.append(request)
            return FakeResponse(server_body())

        code, stdout, stderr = self.invoke([str(self.path)], opener=opener)
        self.assertEqual(code, 0, stderr)
        self.assertIn("server_classified=1", stdout)
        self.assertIn("server_us_other=1", stdout)
        self.assertIn("Full numbers were not saved.", stdout)
        self.assert_silent(stdout)
        self.assert_silent(stderr)
        self.assertFalse(json.loads(self.calls[0].data.decode())["dry_run"])

    def test_error_body_cannot_leak_a_phone_or_the_token(self):
        self.write(PHONE + "\n")

        def opener(request, timeout=None):
            raise urllib.error.HTTPError(
                URL, 401, "no", {}, io.BytesIO(json.dumps({"error": "unauthorized", "phone": PHONE}).encode()),
            )

        code, stdout, stderr = self.invoke([str(self.path)], opener=opener)
        self.assertEqual(code, 2)
        self.assertIn("status=401", stderr)
        self.assertIn("unauthorized", stderr)
        self.assert_silent(stdout)
        self.assert_silent(stderr)

    def test_bad_json_does_not_print_the_file(self):
        self.write('{"phone": "%s", "text": "%s"}' % (PHONE, PRIVATE))
        code, stdout, stderr = self.invoke([str(self.path), "--dry-run"])
        self.assertEqual(code, 2)
        self.assertIn("invalid request", stderr)
        self.assert_silent(stdout)
        self.assert_silent(stderr)

    def test_batches_follow_the_receiver_limit(self):
        phones = [f"+1212{index:07d}" for index in range(3)]
        self.write("\n".join(phones))

        def opener(request, timeout=None):
            self.calls.append(json.loads(request.data.decode())["phones"])
            count = len(self.calls[-1])
            return FakeResponse(server_body(received=count, classified=count, us_other=count, phones=[]))

        with patch.object(client, "MAX_CLASSIFY", 2):
            code, stdout, stderr = self.invoke([str(self.path)], opener=opener)
        self.assertEqual(code, 0, stderr)
        self.assertEqual([len(chunk) for chunk in self.calls], [2, 1])
        self.assertIn("server_classified=3", stdout)
        for phone in phones:
            self.assertNotIn(phone, stdout)
            self.assertNotIn(phone, stderr)


if __name__ == "__main__":
    unittest.main()
