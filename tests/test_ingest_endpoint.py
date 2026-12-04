"""Auth, validation, dedupe, and storage parity for WhatsApp Web ingest."""
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "whatsapp_webhook"))
from test_funnel_endpoint import webhook
from ingest import EVENT_ID_PREFIX, IngestRejected, MAX_EVENTS, parse_events
from live_capture import normalize_phone
from logic import contact_key

CAPTURE = "2026-10-27T23:19:00+00:00"
PHONE = "+14045550123"
NORMALIZED = "14045550123"
SECRET = "hash-test"
TOKEN = "ingest-test"
NOW = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


def record(phone=PHONE, timestamp="2026-11-15T18:42:11Z", event_id="msg-a1b2c3d4", **extra):
    item = {"phone": phone, "timestamp": timestamp, "id": event_id}
    item.update(extra)
    return item


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


class ParseTest(unittest.TestCase):
    def test_future_skew_and_naive_timestamps(self):
        allowed = (NOW + timedelta(minutes=15)).isoformat()
        late = (NOW + timedelta(minutes=15, seconds=1)).isoformat()
        parsed = parse_events({"events": [record(timestamp=allowed)]}, now=NOW)
        self.assertEqual(parsed[0].stamp, NOW + timedelta(minutes=15))
        with self.assertRaises(IngestRejected):
            parse_events({"events": [record(timestamp=late)]}, now=NOW)
        with self.assertRaises(IngestRejected):
            parse_events({"events": [record(timestamp="2026-11-15T18:42:11")]}, now=NOW)
        with self.assertRaises(IngestRejected):
            parse_events({"events": [record(timestamp="2019-12-31T00:00:00Z")]}, now=NOW)

    def test_ten_digit_us_number_matches_webhook_sender(self):
        parsed = parse_events({"events": [record(phone="(404) 555-0123")]}, now=NOW)
        self.assertEqual(parsed[0].phone, NORMALIZED)
        self.assertEqual(normalize_phone(PHONE), NORMALIZED)
        self.assertEqual(contact_key(parsed[0].phone, SECRET), contact_key(NORMALIZED, SECRET))
        self.assertEqual(parsed[0].event_id, EVENT_ID_PREFIX + "msg-a1b2c3d4")
        self.assertNotIn(PHONE, repr(parsed[0]))

    def test_unix_seconds_and_offset_are_utc(self):
        stamp = datetime(2026, 11, 15, 18, 42, 11, tzinfo=timezone.utc)
        from_unix = parse_events({"events": [record(timestamp=int(stamp.timestamp()))]}, now=NOW)
        from_offset = parse_events({"events": [record(timestamp="2026-11-15T13:42:11-05:00")]}, now=NOW)
        self.assertEqual(from_unix[0].stamp, stamp)
        self.assertEqual(from_offset[0].stamp, stamp)


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "INGEST_API_TOKEN": TOKEN,
            "CONTACT_HASH_KEY": SECRET,
            "LIVE_CAPTURE_SINCE": CAPTURE,
            "REPORT_API_TOKEN": "report-test",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = webhook.app.test_client()
        self.auth = {"Authorization": "Bearer " + TOKEN}
        logger = webhook.app.logger
        self.logs = ListHandler()
        previous_level = logger.level
        previous_propagate = logger.propagate
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.addHandler(self.logs)
        self.addCleanup(logger.removeHandler, self.logs)
        self.addCleanup(logger.setLevel, previous_level)
        self.addCleanup(setattr, logger, "propagate", previous_propagate)

    def post(self, payload=None, headers=None, raw=None):
        headers = dict(self.auth if headers is None else headers)
        if raw is not None:
            return self.client.post("/api/ingest-events", data=raw, headers=headers, content_type="application/json")
        return self.client.post("/api/ingest-events", json=payload, headers=headers)

    def test_auth_precedes_parsing_and_rejects_the_report_token(self):
        with patch.object(webhook, "_firestore_client") as db:
            self.assertEqual(self.client.post("/api/ingest-events", data=b"not-json").status_code, 401)
            self.assertEqual(self.post(record(), headers={"Authorization": "Bearer report-test"}).status_code, 401)
            self.assertEqual(self.post({"events": []}, headers={"Authorization": "Bearer wrong"}).status_code, 401)
            db.assert_not_called()
        self.assertTrue(all(PHONE not in message and "report-test" not in message for message in self.logs.messages))

    def test_missing_ingest_token_fails_closed(self):
        with patch.dict(os.environ, {"INGEST_API_TOKEN": ""}), patch.object(webhook, "_firestore_client") as db:
            self.assertEqual(self.post({"events": []}).status_code, 401)
            db.assert_not_called()

    def test_invalid_input_is_not_stored_or_echoed(self):
        cases = [
            b"not-json",
            {"events": [record(text="molar pain private")]},
            {"events": [record(phone="123")]},
            {"events": [record(event_id="short")]},
            {"events": [record(event_id="hello private")]},
            {"events": [record(timestamp="2099-01-01T00:00:00Z")]},
            {"note": "private", "events": []},
            {"events": [record(event_id=f"msg-{index:08d}") for index in range(MAX_EVENTS + 1)]},
        ]
        with patch.object(webhook, "_firestore_client") as db:
            for payload in cases:
                if isinstance(payload, bytes):
                    response = self.post(raw=payload)
                else:
                    response = self.post(payload)
                self.assertEqual(response.status_code, 400, payload if isinstance(payload, bytes) else set(payload))
                body = response.get_data(as_text=True)
                self.assertNotIn("molar", body)
                self.assertNotIn("private", body)
                self.assertNotIn("4045550123", body)
                self.assertNotIn(NORMALIZED, body)
            db.assert_not_called()
        self.assertTrue(all("4045550123" not in message and "molar" not in message for message in self.logs.messages))

    def test_invalid_record_reports_index_only(self):
        response = self.post({"events": [record(), record(phone="nope")]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json, {"error": "invalid request", "index": 1})

    def test_capture_boundary_must_be_configured_before_writes(self):
        with patch.dict(os.environ, {"LIVE_CAPTURE_SINCE": ""}), patch.object(webhook, "_firestore_client") as db:
            response = self.post({"events": [record()]})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json["error"], "live capture not configured")
        db.assert_not_called()

    def test_missing_hash_key_does_not_open_the_database(self):
        with patch.dict(os.environ, {"CONTACT_HASH_KEY": ""}), patch.object(webhook, "_firestore_client") as db:
            response = self.post({"events": [record()]})
        self.assertEqual(response.status_code, 503)
        db.assert_not_called()

    def test_stores_through_the_webhook_helpers_and_normalizes_us_digits(self):
        stamp = datetime(2026, 11, 15, 18, 42, 11, tzinfo=timezone.utc)
        with patch.object(webhook, "remember_event", return_value=True) as remember, \
                patch.object(webhook, "_remember_earliest_contact") as earliest, \
                patch.object(webhook, "_firestore_client", return_value="db") as db:
            response = self.post({"events": [record(phone="4045550123", timestamp="2026-11-15T13:42:11-05:00")]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {
            "ok": True, "received": 1, "accepted": 1, "duplicate": 0, "skipped_before_capture": 0,
        })
        db.assert_called_once_with()
        earliest.assert_called_once_with("db", NORMALIZED, stamp, SECRET)
        remember.assert_called_once_with("db", NORMALIZED, EVENT_ID_PREFIX + "msg-a1b2c3d4", stamp, SECRET)
        self.assertEqual(contact_key(remember.call_args.args[1], SECRET), contact_key(NORMALIZED, SECRET))
        body = response.get_data(as_text=True)
        self.assertNotIn("4045550123", body)
        self.assertNotIn(NORMALIZED, body)
        self.assertNotIn("msg-a1b2c3d4", body)
        self.assertTrue(any("accepted=1" in message for message in self.logs.messages))
        self.assertTrue(all("4045550123" not in message and NORMALIZED not in message for message in self.logs.messages))

    def test_boundary_instant_is_accepted_and_earlier_events_are_not_stored(self):
        with patch.object(webhook, "remember_event", return_value=True) as remember, \
                patch.object(webhook, "_remember_earliest_contact") as earliest, \
                patch.object(webhook, "_firestore_client", return_value="db") as db:
            skipped = self.post({"events": [record(timestamp="2026-10-27T23:18:59Z")]})
            accepted = self.post({"events": [record(timestamp="2026-10-27T23:19:00Z", event_id="msg-boundary1")]})
        self.assertEqual(skipped.status_code, 200)
        self.assertEqual(skipped.json["accepted"], 0)
        self.assertEqual(skipped.json["skipped_before_capture"], 1)
        self.assertEqual(accepted.json["accepted"], 1)
        self.assertEqual(accepted.json["skipped_before_capture"], 0)
        self.assertEqual(remember.call_count, 1)
        self.assertEqual(earliest.call_count, 1)
        self.assertEqual(db.call_count, 1)

    def test_duplicate_id_does_not_increment_and_still_updates_first_seen(self):
        with patch.object(webhook, "remember_event", side_effect=[True, False]) as remember, \
                patch.object(webhook, "_remember_earliest_contact") as earliest, \
                patch.object(webhook, "_firestore_client", return_value="db"):
            first = self.post({"events": [record()]})
            second = self.post({"events": [record()]})
        self.assertEqual(first.json["accepted"], 1)
        self.assertEqual(second.json["duplicate"], 1)
        self.assertEqual(second.json["accepted"], 0)
        self.assertEqual(remember.call_count, 2)
        self.assertEqual(earliest.call_count, 2)
        self.assertEqual(remember.call_args_list[0].args[2], remember.call_args_list[1].args[2])

    def test_mixed_batch_skips_only_the_early_event(self):
        with patch.object(webhook, "remember_event", return_value=True) as remember, \
                patch.object(webhook, "_remember_earliest_contact"), \
                patch.object(webhook, "_firestore_client", return_value="db"):
            response = self.post({"events": [
                record(timestamp="2026-10-01T12:00:00Z", event_id="msg-too-early"),
                record(),
            ]})
        self.assertEqual(response.json["received"], 2)
        self.assertEqual(response.json["accepted"], 1)
        self.assertEqual(response.json["skipped_before_capture"], 1)
        remember.assert_called_once()
        self.assertEqual(remember.call_args.args[1], NORMALIZED)

    def test_empty_batch_writes_nothing(self):
        with patch.object(webhook, "_firestore_client") as db:
            response = self.post({"events": []})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["received"], 0)
        self.assertEqual(response.json["accepted"], 0)
        db.assert_not_called()

    def test_storage_errors_do_not_echo_the_failure_detail(self):
        with patch.object(webhook, "remember_event", side_effect=RuntimeError(NORMALIZED)), \
                patch.object(webhook, "_remember_earliest_contact"), \
                patch.object(webhook, "_firestore_client", return_value="db"):
            response = self.post({"events": [record()]})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json, {"error": "ingest unavailable"})
        self.assertNotIn(NORMALIZED, response.get_data(as_text=True))
        self.assertTrue(any("RuntimeError" in message for message in self.logs.messages))
        self.assertTrue(all(NORMALIZED not in message for message in self.logs.messages))

    def test_meta_webhook_still_requires_a_signature(self):
        with patch.dict(os.environ, {"META_APP_SECRET": "test-secret"}):
            response = self.client.post("/webhook", data=b"{}", content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(NORMALIZED, response.get_data(as_text=True))

    def test_ingest_token_cannot_read_live_contacts(self):
        with patch.object(webhook, "_firestore_client") as db:
            response = self.client.post("/api/live-contacts", json={"start": "2026-11-01", "end": "2026-11-02", "patients": []}, headers=self.auth)
        self.assertEqual(response.status_code, 401)
        db.assert_not_called()

    def test_full_batch_is_accepted_and_one_extra_is_refused(self):
        full = [record(event_id=f"msg-{index:08d}") for index in range(MAX_EVENTS)]
        with patch.object(webhook, "remember_event", return_value=True) as remember, \
                patch.object(webhook, "_remember_earliest_contact"), \
                patch.object(webhook, "_firestore_client", return_value="db"):
            response = self.post({"events": full})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["accepted"], MAX_EVENTS)
        self.assertEqual(remember.call_count, MAX_EVENTS)
        self.assertEqual(self.post({"events": full + [record(event_id="msg-overflow")]}).status_code, 400)


class DeployScriptTest(unittest.TestCase):
    def test_deploy_mounts_a_dedicated_ingest_secret(self):
        script = (ROOT / "scripts" / "deploy_live_whatsapp.sh").read_text(encoding="utf-8")
        self.assertIn('D3B_INGEST_SECRET="d3b-wa-ingest-api-token"', script)
        self.assertIn('INGEST_API_TOKEN=${D3B_INGEST_SECRET}:latest', script)
        self.assertIn('LIVE_CAPTURE_SINCE=$D3B_CAPTURE_SINCE', script)
        self.assertIn("d3b-wa-report-api-token", script)
        self.assertIn("roles/secretmanager.secretAccessor", script)
        self.assertNotIn("Bearer ingest", script)
        self.assertIn("The value was not printed.", script)


if __name__ == "__main__":
    unittest.main()
