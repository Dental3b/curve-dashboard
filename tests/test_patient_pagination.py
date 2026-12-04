import unittest
from unittest.mock import patch

from curve_api import CurveAPI


def _page(start, count, more):
    objs = [{"id": i} for i in range(start, start + count)]
    nxt = f"cheetah/patient?pageToken=t{start + count}" if more else None
    return {"objects": objs, "meta": {"next": nxt}}


class PatientPaginationTest(unittest.TestCase):
    def test_loads_more_than_eleven_pages_of_patients(self):
        api = CurveAPI(client_id="x", client_secret="y", instance="demo")
        pages = [_page(i * 100, 100, True) for i in range(12)] + [_page(1200, 0, False)]
        with patch.object(api, "_get", side_effect=pages):
            self.assertEqual(len(api.get_patients()), 1200)

    def test_still_refuses_an_endless_next_link(self):
        api = CurveAPI(client_id="x", client_secret="y", instance="demo")
        with patch.object(api, "_get", side_effect=lambda *a, **k: _page(0, 1, True)):
            with self.assertRaises(RuntimeError):
                api.get_patients()


if __name__ == "__main__":
    unittest.main()
