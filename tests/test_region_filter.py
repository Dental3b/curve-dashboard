"""Funnel, storage, and dashboard notes for the December 2026 area-code window."""
import logging
from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "whatsapp_webhook"))

from live_capture import aggregate_contacts
from logic import contact_key
from test_funnel_endpoint import webhook
from whatsapp_funnel import exclusion_captions
from whatsapp_live import build_live_report
import whatsapp_funnel as ui

JAN_NOW = datetime.fromisoformat("2027-01-10T15:00:00-05:00")
DEC_NOW = datetime.fromisoformat("2026-12-20T15:00:00-05:00")
PHONE = "+12125550199"
DIGITS = "12125550199"
SECRET = "hash-test"


def person(**overrides):
    row = {
        "key": "nyc",
        "patient_ids": [],
        "first_received_at": "2027-01-02T11:00:00-05:00",
        "last_received_at": "2027-01-02T11:00:00-05:00",
        "first_observed_at": "2027-01-02T11:00:00-05:00",
        "message_count": 1,
        "region_classified": True,
        "us_area_code": "212",
    }
    row.update(overrides)
    return row


def run(contacts, now, start, end, appointments=None):
    activity = {
        "start": start,
        "end": end,
        "capture_since": "2026-10-27T00:00:00-04:00",
        "as_of": now.isoformat(),
        "contacts": contacts,
    }
    return build_live_report(activity, appointments or [], [], [], now=now)


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


class FunnelWindowTest(unittest.TestCase):
    def test_january_2027_out_of_state_contact_is_still_counted(self):
        report = run([person(us_area_code="917")], JAN_NOW, "2027-01-01", "2027-01-10")
        self.assertEqual(report["counts"]["contacts"], 1)
        self.assertEqual(report["counts"]["initial_no_response"], 1)
        self.assertEqual(report["excluded_nonlocal"], 0)
        self.assertEqual(report["unclassified_december"], 0)

    def test_january_1_midnight_eastern_is_counted(self):
        report = run(
            [person(first_received_at="2027-01-01T05:00:00+00:00",
                    last_received_at="2027-01-01T05:00:00+00:00",
                    first_observed_at="2027-01-01T05:00:00+00:00")],
            JAN_NOW, "2027-01-01", "2027-01-10",
        )
        self.assertEqual(report["counts"]["contacts"], 1)
        self.assertEqual(report["excluded_nonlocal"], 0)

    def test_december_31_late_evening_eastern_is_excluded(self):
        report = run(
            [person(first_received_at="2027-01-01T04:59:00+00:00",
                    last_received_at="2027-01-01T04:59:00+00:00",
                    first_observed_at="2027-01-01T04:59:00+00:00",
                    us_area_code="305")],
            JAN_NOW, "2026-12-01", "2027-01-10",
        )
        self.assertEqual(report["counts"]["contacts"], 0)
        self.assertEqual(report["excluded_nonlocal"], 1)
        self.assertEqual(report["counts"]["initial_no_response"], 0)

    def test_december_first_message_stays_excluded_in_january(self):
        january_lead = person(key="jan", us_area_code="646")
        campaign = person(
            key="dec",
            us_area_code="305",
            first_received_at="2027-01-04T11:00:00-05:00",
            last_received_at="2027-01-04T11:00:00-05:00",
            first_observed_at="2026-12-15T11:00:00-05:00",
        )
        report = run([january_lead, campaign], JAN_NOW, "2027-01-01", "2027-01-10")
        self.assertEqual(report["counts"]["contacts"], 1)
        self.assertEqual(report["counts"]["initial_no_response"], 1)
        self.assertEqual(report["excluded_nonlocal"], 1)

    def test_december_keeps_atlanta_international_patients_and_unknowns(self):
        contacts = [
            person(key="atl", first_received_at="2026-12-02T11:00:00-05:00",
                   last_received_at="2026-12-02T11:00:00-05:00",
                   first_observed_at="2026-12-02T11:00:00-05:00", us_area_code="404"),
            person(key="mia", first_received_at="2026-12-03T11:00:00-05:00",
                   last_received_at="2026-12-03T11:00:00-05:00",
                   first_observed_at="2026-12-03T11:00:00-05:00", us_area_code="305"),
            person(key="mx", first_received_at="2026-12-04T11:00:00-05:00",
                   last_received_at="2026-12-04T11:00:00-05:00",
                   first_observed_at="2026-12-04T11:00:00-05:00",
                   us_area_code=None, message_count=2),
            person(key="patient", patient_ids=["9"], us_area_code="212",
                   first_received_at="2026-12-02T11:00:00-05:00",
                   last_received_at="2026-12-02T11:00:00-05:00",
                   first_observed_at="2026-12-02T11:00:00-05:00"),
            person(key="unknown", region_classified=False, us_area_code=None,
                   first_received_at="2026-12-04T11:00:00-05:00",
                   last_received_at="2026-12-04T11:00:00-05:00",
                   first_observed_at="2026-12-04T11:00:00-05:00"),
            person(key="nov", us_area_code="917",
                   first_received_at="2026-12-05T11:00:00-05:00",
                   last_received_at="2026-12-05T11:00:00-05:00",
                   first_observed_at="2026-11-20T11:00:00-05:00"),
        ]
        appointment = {
            "id": "10", "patientId": "9", "startTime": "2026-12-10T10:00:00",
            "appointmentStatus": "check out",
        }
        report = run(contacts, DEC_NOW, "2026-12-01", "2026-12-20", [appointment])
        self.assertEqual(report["excluded_nonlocal"], 1)
        self.assertEqual(report["unclassified_december"], 1)
        self.assertEqual(report["counts"]["contacts"], 5)
        self.assertEqual(report["counts"]["initial_no_response"], 2)
        self.assertEqual(report["counts"]["conversation_no_booking"], 2)
        self.assertEqual(report["counts"]["booked"], 1)
        self.assertEqual(report["counts"]["arrived"], 1)

    def test_aggregate_drops_a_full_phone_stuffed_into_the_area_code(self):
        leaked = "12125550199"
        rows = [{
            "contact_key": "abc",
            "first_received_at": DEC_NOW,
            "last_received_at": DEC_NOW,
            "message_count": 1,
            "region_classified": True,
            "us_area_code": leaked,
            "from": leaked,
        }]
        result = aggregate_contacts(rows, [], "test")
        self.assertTrue(result[0]["region_classified"])
        self.assertIsNone(result[0]["us_area_code"])
        self.assertNotIn("from", result[0])
        self.assertNotIn(leaked, str(result))


class CaptionTest(unittest.TestCase):
    def test_december_view_uses_the_owner_note(self):
        start = datetime(2026, 12, 1).date()
        end = datetime(2026, 12, 9).date()
        self.assertEqual(
            exclusion_captions({"excluded_nonlocal": 0, "unclassified_december": 0}, start, end),
            ["0 contactos de fuera de Atlanta excluidos este mes"],
        )
        self.assertEqual(
            exclusion_captions({"excluded_nonlocal": 3, "unclassified_december": 2}, start, end),
            [
                "3 contactos de fuera de Atlanta excluidos este mes",
                "2 contactos de diciembre 2026 siguen sin código de área y todavía se cuentan.",
            ],
        )
        self.assertEqual(
            exclusion_captions({"excluded_nonlocal": 1, "unclassified_december": 1}, start, end)[0],
            "1 contacto de fuera de Atlanta excluido este mes",
        )

    def test_january_view_does_not_claim_this_month_when_nobody_was_excluded(self):
        start = datetime(2027, 1, 1).date()
        end = datetime(2027, 1, 15).date()
        self.assertEqual(exclusion_captions({"excluded_nonlocal": 0, "unclassified_december": 0}, start, end), [])
        note = exclusion_captions({"excluded_nonlocal": 2, "unclassified_december": 0}, start, end)[0]
        self.assertIn("diciembre 2026", note)
        self.assertNotIn("este mes", note)


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        self.logs = ListHandler()
        webhook.app.logger.addHandler(self.logs)
        self.addCleanup(webhook.app.logger.removeHandler, self.logs)
        self.client = webhook.app.test_client()
        self.env = {
            "INGEST_API_TOKEN": "ingest-test",
            "REPORT_API_TOKEN": "report-test",
            "CONTACT_HASH_KEY": SECRET,
        }

    def test_image_copies_the_region_module(self):
        docker = (ROOT / "whatsapp_webhook" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("region.py", docker)

    def test_privacy_notice_allows_area_code_and_not_the_full_number(self):
        text = self.client.get("/privacy").get_data(as_text=True).lower()
        self.assertIn("area code", text)
        self.assertIn("full phone", text)

    def test_classify_requires_the_ingest_token(self):
        with patch.dict("os.environ", self.env), patch.object(webhook, "_firestore_client") as db:
            bare = self.client.post("/api/classify-regions", json={"phones": []})
            report = self.client.post(
                "/api/classify-regions",
                json={"phones": [PHONE]},
                headers={"Authorization": "Bearer report-test"},
            )
        self.assertEqual(bare.status_code, 401)
        self.assertEqual(report.status_code, 401)
        self.assertNotIn(DIGITS, report.get_data(as_text=True))
        db.assert_not_called()

    def test_classify_counts_existing_contacts_without_echoing_numbers(self):
        snaps = []
        for digits in (DIGITS, "525512345678"):
            snap = Mock()
            snap.id = contact_key(digits, SECRET)
            snap.exists = True
            snaps.append(snap)
        db = Mock()
        db.get_all.return_value = snaps
        with patch.dict("os.environ", self.env), patch.object(webhook, "_firestore_client", return_value=db):
            response = self.client.post(
                "/api/classify-regions",
                json={"phones": [PHONE, "2125550199", "+525512345678", "nope"], "dry_run": True},
                headers={"Authorization": "Bearer ingest-test"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["duplicate"], 1)
        self.assertEqual(response.json["invalid"], 1)
        self.assertEqual(response.json["us_other"], 1)
        self.assertEqual(response.json["international"], 1)
        self.assertEqual(response.json["not_found"], 0)
        self.assertEqual(response.json["classified"], 2)
        self.assertTrue(response.json["dry_run"])
        body = response.get_data(as_text=True)
        self.assertNotIn(DIGITS, body)
        self.assertNotIn("525512345678", body)
        self.assertNotIn("nope", body)
        db.batch.assert_not_called()
        self.assertTrue(all(DIGITS not in message and "525512345678" not in message for message in self.logs.messages))

    def test_classify_writes_area_code_and_not_the_phone(self):
        miami = "13055550100"
        key = contact_key(miami, SECRET)
        snap = Mock()
        snap.id = key
        snap.exists = True
        db = Mock()
        db.get_all.return_value = [snap]
        with patch.dict("os.environ", self.env), patch.object(webhook, "_firestore_client", return_value=db):
            response = self.client.post(
                "/api/classify-regions",
                json={"phones": ["+1 (305) 555-0100"], "dry_run": False},
                headers={"Authorization": "Bearer ingest-test"},
            )
        self.assertEqual(response.json["us_other"], 1)
        self.assertFalse(response.json["dry_run"])
        fields = db.batch.return_value.update.call_args.args[1]
        self.assertEqual(fields, {"region_classified": True, "us_area_code": "305"})
        self.assertNotIn(miami, fields.values())
        db.batch.return_value.commit.assert_called_once()
        db.collection.return_value.document.return_value.set.assert_not_called()
        self.assertNotIn(miami, response.get_data(as_text=True))

    def test_dry_run_does_not_write(self):
        key = contact_key("14045550123", SECRET)
        snap = Mock()
        snap.id = key
        snap.exists = True
        db = Mock()
        db.get_all.return_value = [snap]
        with patch.dict("os.environ", self.env), patch.object(webhook, "_firestore_client", return_value=db):
            response = self.client.post(
                "/api/classify-regions",
                json={"phones": ["+14045550123"], "dry_run": True},
                headers={"Authorization": "Bearer ingest-test"},
            )
        self.assertEqual(response.json["atlanta"], 1)
        self.assertTrue(response.json["dry_run"])
        db.batch.assert_not_called()

    def test_missing_contact_is_not_created(self):
        snap = Mock()
        snap.id = "absent"
        snap.exists = False
        db = Mock()
        db.get_all.return_value = [snap]
        with patch.dict("os.environ", self.env), patch.object(webhook, "_firestore_client", return_value=db):
            response = self.client.post(
                "/api/classify-regions",
                json={"phones": [PHONE]},
                headers={"Authorization": "Bearer ingest-test"},
            )
        self.assertEqual(response.json["not_found"], 1)
        self.assertEqual(response.json["classified"], 0)
        db.batch.assert_not_called()

    def test_extra_fields_are_rejected_without_echoing_them(self):
        secret = "private-campaign-note"
        with patch.dict("os.environ", self.env), patch.object(webhook, "_firestore_client") as db:
            response = self.client.post(
                "/api/classify-regions",
                json={"phones": [PHONE], "note": secret},
                headers={"Authorization": "Bearer ingest-test"},
            )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertNotIn(DIGITS, response.get_data(as_text=True))
        db.assert_not_called()

    def test_empty_batch_does_not_touch_firestore(self):
        with patch.dict("os.environ", self.env), patch.object(webhook, "_firestore_client") as db:
            response = self.client.post(
                "/api/classify-regions",
                json={"phones": []},
                headers={"Authorization": "Bearer ingest-test"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["received"], 0)
        db.assert_not_called()

    def test_live_contacts_return_stored_area_code_not_the_phone(self):
        key = contact_key(DIGITS, SECRET)
        db = Mock()
        query = db.collection.return_value.where.return_value.where.return_value.limit.return_value
        row = Mock()
        row.to_dict.return_value = {
            "contact_key": key,
            "first_received_at": DEC_NOW,
            "last_received_at": DEC_NOW,
            "message_count": 1,
            "from": DIGITS,
            "region_classified": True,
            "us_area_code": DIGITS,
        }
        query.stream.return_value = [row]
        earliest = Mock()
        earliest.id = key
        earliest.to_dict.return_value = {
            "first_seen": DEC_NOW,
            "region_classified": True,
            "us_area_code": "212",
        }
        db.get_all.return_value = [earliest]
        env = dict(self.env)
        env["LIVE_CAPTURE_SINCE"] = "2026-10-27T00:00:00-04:00"
        with patch.dict("os.environ", env), patch.object(webhook, "_firestore_client", return_value=db):
            response = self.client.post(
                "/api/live-contacts",
                headers={"Authorization": "Bearer report-test"},
                json={"start": "2026-12-01", "end": "2026-12-20", "patients": []},
            )
        self.assertEqual(response.status_code, 200)
        contact = response.json["contacts"][0]
        self.assertEqual(contact["us_area_code"], "212")
        self.assertIs(contact["region_classified"], True)
        self.assertNotIn(DIGITS, response.get_data(as_text=True))

    def test_daily_area_code_is_used_when_the_first_contact_has_none(self):
        key = contact_key("13055550100", SECRET)
        db = Mock()
        query = db.collection.return_value.where.return_value.where.return_value.limit.return_value
        row = Mock()
        row.to_dict.return_value = {
            "contact_key": key,
            "first_received_at": DEC_NOW,
            "last_received_at": DEC_NOW,
            "message_count": 1,
            "region_classified": True,
            "us_area_code": "305",
        }
        query.stream.return_value = [row]
        earliest = Mock()
        earliest.id = key
        earliest.to_dict.return_value = {"first_seen": DEC_NOW}
        db.get_all.return_value = [earliest]
        env = dict(self.env)
        env["LIVE_CAPTURE_SINCE"] = "2026-10-27T00:00:00-04:00"
        with patch.dict("os.environ", env), patch.object(webhook, "_firestore_client", return_value=db):
            response = self.client.post(
                "/api/live-contacts",
                headers={"Authorization": "Bearer report-test"},
                json={"start": "2026-12-01", "end": "2026-12-20", "patients": []},
            )
        self.assertEqual(response.json["contacts"][0]["us_area_code"], "305")
        self.assertNotIn("13055550100", response.get_data(as_text=True))

    def test_later_message_fills_area_code_without_moving_first_seen_forward(self):
        phone = "13055550100"
        first = datetime.fromisoformat("2026-12-02T15:00:00-05:00")
        later = datetime.fromisoformat("2027-01-05T15:00:00-05:00")
        db = Mock()
        ref = db.collection.return_value.document.return_value
        snapshot = Mock()
        snapshot.exists = True
        snapshot.to_dict.return_value = {"first_seen": first}
        ref.get.return_value = snapshot
        with patch.object(webhook.firestore, "transactional", side_effect=lambda fn: fn):
            webhook._remember_earliest_contact(db, phone, later, SECRET)
        db.collection.return_value.document.assert_called_with(contact_key(phone, SECRET))
        updates = db.transaction.return_value.update.call_args.args[1]
        self.assertEqual(updates, {"region_classified": True, "us_area_code": "305"})
        self.assertNotIn(phone, updates.values())

    def test_new_contact_record_stores_area_code_not_the_phone(self):
        phone = "14045550123"
        stamp = datetime.fromisoformat("2026-12-02T15:00:00-05:00")
        db = Mock()
        ref = db.collection.return_value.document.return_value
        snapshot = Mock()
        snapshot.exists = False
        ref.get.return_value = snapshot
        with patch.object(webhook.firestore, "transactional", side_effect=lambda fn: fn):
            webhook._remember_earliest_contact(db, phone, stamp, SECRET)
        written = db.transaction.return_value.set.call_args.args[1]
        self.assertEqual(set(written), {"first_seen", "region_classified", "us_area_code"})
        self.assertEqual(written["us_area_code"], "404")
        self.assertEqual(written["first_seen"], stamp)
        self.assertNotIn(phone, written.values())


class RenderNoteTest(unittest.TestCase):
    def render(self, start, end, now_iso, contact):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                current = cls.fromisoformat(now_iso)
                return current if tz is None else current.astimezone(tz)

        st = Mock()
        st.cache_data.side_effect = lambda *args, **kwargs: (lambda fn: fn)
        api = Mock()
        api.get_patients.return_value = []
        api.get_appointments.return_value = []
        api.get_ledger_entries.return_value = []
        api.get_appointment_items.return_value = []
        api.instance = "clinic"

        def fetch(base_url, token, start_day, end_day, patients, session=None):
            return {
                "start": start_day,
                "end": end_day,
                "capture_since": "2026-10-27T23:19:00+00:00",
                "as_of": now_iso,
                "contacts": [contact],
            }

        with patch.object(ui, "datetime", Frozen), patch.object(ui, "fetch_live_contacts", side_effect=fetch):
            ui.render_whatsapp_funnel(
                st,
                lambda key: "https://example.com" if key.endswith("URL") else "test",
                start,
                end,
                api=api,
            )
        return st

    def captions(self, st):
        return [call.args[0] for call in st.caption.call_args_list if call.args]

    def test_december_screen_shows_the_exclusion_note(self):
        contact = person(
            first_received_at="2026-12-02T15:00:00-05:00",
            last_received_at="2026-12-02T15:00:00-05:00",
            first_observed_at="2026-12-02T15:00:00-05:00",
            us_area_code="212",
        )
        st = self.render(datetime(2026, 12, 1).date(), datetime(2026, 12, 9).date(), "2026-12-09T15:00:00-05:00", contact)
        notes = self.captions(st)
        self.assertIn("1 contacto de fuera de Atlanta excluido este mes", notes)
        self.assertFalse(any("could not be refreshed" in str(call.args[0]) for call in st.warning.call_args_list if call.args))
        people = st.dataframe.call_args.args[0]
        self.assertEqual(people[0]["People"], 0)

    def test_january_screen_counts_an_out_of_state_contact(self):
        contact = person(us_area_code="305")
        st = self.render(datetime(2027, 1, 1).date(), datetime(2027, 1, 10).date(), "2027-01-10T15:00:00-05:00", contact)
        notes = self.captions(st)
        self.assertFalse(any("fuera de Atlanta" in note for note in notes))
        self.assertFalse(any("could not be refreshed" in str(call.args[0]) for call in st.warning.call_args_list if call.args))
        people = st.dataframe.call_args.args[0]
        self.assertEqual(people[0]["People"], 1)


if __name__ == "__main__":
    unittest.main()
