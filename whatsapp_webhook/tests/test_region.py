"""December 2026 area-code window. January 2027 is not filtered."""
from datetime import datetime
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_capture import normalize_phone
from region import (
    ATLANTA_AREA_CODES,
    ClassifyRejected,
    clean_area_code,
    funnel_region_decision,
    normalized_digits,
    parse_classify_payload,
    region_fields,
    us_area_code,
)


def contact(**overrides):
    row = {
        "patient_ids": [],
        "first_observed_at": "2026-12-15T15:00:00-05:00",
        "region_classified": True,
        "us_area_code": "212",
    }
    row.update(overrides)
    return row


class AreaCodeTest(unittest.TestCase):
    def test_digit_normalization_matches_live_capture(self):
        samples = ("+1 (404) 555-0100", "4045550100", "525512345678", "12", "+44 20 7946 0958", "")
        for value in samples:
            self.assertEqual(normalized_digits(value), normalize_phone(value), value)

    def test_us_area_code_is_three_digits_not_the_phone(self):
        phone = "+1 (212) 555-0199"
        self.assertEqual(us_area_code(phone), "212")
        self.assertEqual(set(region_fields(phone)), {"region_classified", "us_area_code"})
        self.assertNotIn("5550199", "".join(str(v) for v in region_fields(phone).values()))
        self.assertIsNone(us_area_code("+525512345678"))
        self.assertIsNone(us_area_code("+442079460958"))
        self.assertIsNone(clean_area_code("12125550199"))
        self.assertEqual(ATLANTA_AREA_CODES, frozenset({"404", "470", "678", "770", "943"}))

    def test_atlanta_and_international_december_contacts_stay(self):
        for area in ATLANTA_AREA_CODES:
            self.assertEqual(funnel_region_decision(contact(us_area_code=area)), "keep", area)
        mexico = contact(us_area_code=None)
        self.assertEqual(funnel_region_decision(mexico), "keep")

    def test_december_out_of_state_without_a_patient_is_excluded(self):
        for area in ("212", "305", "917", "800"):
            self.assertEqual(funnel_region_decision(contact(us_area_code=area)), "exclude", area)

    def test_december_out_of_state_curve_patient_stays(self):
        self.assertEqual(funnel_region_decision(contact(patient_ids=["42"], us_area_code="305")), "keep")
        self.assertEqual(funnel_region_decision(contact(patient_ids=["1", "2"], us_area_code="305")), "keep")

    def test_december_without_an_area_code_stays_unclassified(self):
        self.assertEqual(funnel_region_decision(contact(region_classified=False, us_area_code=None)), "unclassified")
        bare = contact()
        del bare["region_classified"]
        del bare["us_area_code"]
        self.assertEqual(funnel_region_decision(bare), "unclassified")

    def test_window_is_december_2026_eastern_only(self):
        kept = (
            "2026-12-01T04:59:00Z",  # Nov 30, 11:59pm ET
            "2026-11-30T23:59:00-05:00",
            "2027-01-01T05:00:00Z",  # Jan 1, 12:00am ET
            "2027-01-01T00:00:00-05:00",
            "2027-01-15T16:00:00-05:00",
        )
        excluded = (
            "2026-12-01T05:00:00Z",  # Dec 1, 12:00am ET
            "2026-12-01T00:00:00-05:00",
            "2026-12-31T23:59:00-05:00",
            "2027-01-01T04:59:00Z",  # Dec 31, 11:59pm ET
        )
        for stamp in kept:
            decision = funnel_region_decision(contact(first_observed_at=stamp))
            self.assertEqual(decision, "keep", stamp)
        for stamp in excluded:
            decision = funnel_region_decision(contact(first_observed_at=stamp))
            self.assertEqual(decision, "exclude", stamp)

    def test_january_2027_out_of_state_contact_is_still_counted(self):
        january = contact(first_observed_at="2027-01-02T11:00:00-05:00", us_area_code="917")
        self.assertEqual(funnel_region_decision(january), "keep")
        new_years = contact(first_observed_at="2027-01-01T00:00:00-05:00", us_area_code="305")
        self.assertEqual(funnel_region_decision(new_years), "keep")

    def test_naive_timestamp_is_not_excluded(self):
        self.assertEqual(funnel_region_decision(contact(first_observed_at="2026-12-15T15:00:00")), "keep")

    def test_classify_payload_hides_values_and_dedupes(self):
        batch = parse_classify_payload({
            "phones": ["+1 (212) 555-0100", "2125550100", "nope", "+525512345678"],
            "dry_run": True,
        })
        self.assertEqual(batch.received, 4)
        self.assertEqual(batch.invalid, 1)
        self.assertEqual(batch.duplicate, 1)
        self.assertEqual(batch.phones, ("12125550100", "525512345678"))
        self.assertTrue(batch.dry_run)
        with self.assertRaises(ClassifyRejected) as caught:
            parse_classify_payload({"phones": ["+12125550199"], "text": "private body"})
        self.assertNotIn("private", str(caught.exception))
        self.assertNotIn("12125550199", str(caught.exception))
        self.assertEqual(len(parse_classify_payload({"phones": ["+14045550100"] * 200}).phones), 1)
        with self.assertRaises(ClassifyRejected):
            parse_classify_payload({"phones": ["+14045550100"] * 201})


class StoredRegionTest(unittest.TestCase):
    def test_daily_activity_stores_area_code_not_the_phone(self):
        from unittest.mock import Mock, patch
        from live_capture import remember_event

        phone = "525512345678"
        db = Mock()
        event = Mock()
        daily = Mock()
        db.collection.side_effect = lambda name: Mock(
            document=Mock(return_value=event if "received_events" in name else daily)
        )
        event.get.return_value.exists = False
        daily.get.return_value.exists = False
        stamp = datetime.fromisoformat("2026-12-15T18:00:00+00:00")
        with patch("live_capture.firestore.transactional", side_effect=lambda fn: fn):
            self.assertTrue(remember_event(db, phone, "message-id", stamp, "test"))
        written = db.transaction.return_value.set.call_args_list[-1].args[1]
        self.assertEqual(written["region_classified"], True)
        self.assertIsNone(written["us_area_code"])
        self.assertNotIn(phone, written.values())
        self.assertNotIn("from", written)


if __name__ == "__main__":
    unittest.main()
