from datetime import datetime
import json
import unittest
from unittest.mock import patch, MagicMock

from collector.clock import window as phase


class EditionTests(unittest.TestCase):
    def test_schedule_in_winter_and_summer(self):
        for day, offset in (("2026-12-23", 2), ("2027-07-12", 3)):
            for hour, minute, action in [(9, 30, "collect"), (10, 0, "publish"),
                                         (18, 0, "collect"), (18, 30, "publish")]:
                created = datetime.fromisoformat(f"{day}T{hour-offset:02}:{minute+1:02}:00+00:00")
                self.assertEqual(phase(created), (action, f"{day}T{hour:02}:{minute:02}"))
        with self.assertRaises(ValueError):
            phase(datetime.fromisoformat("2026-12-23T12:15:00+02:00"))

    @patch("collector.edition.write_json")
    @patch("collector.edition.visits", return_value=None)
    def test_publication_slot_without_browser_alerts(self, visits, save):
        from collector.edition import main, WINDOW
        for slot in ("2026-12-31T10:00", "2026-12-31T18:30"):
            with patch.dict("os.environ", {"NEWS_SLOT": slot}), patch("sys.argv", ["edition", "record"]):
                main()
            save.assert_called_once_with(WINDOW, {"slot": slot, "visits": None})
            save.reset_mock()


@patch.dict("os.environ", {"CLOUDFLARE_ANALYTICS_API_TOKEN": "test",
                           "CLOUDFLARE_ANALYTICS_ACCOUNT_ID": "account",
                           "CLOUDFLARE_ANALYTICS_SITE_TAG": "site"})
@patch("collector.edition.urlopen")
class AnalyticsTests(unittest.TestCase):
    @staticmethod
    def response(value):
        row = [] if value is None else [{"sum": {"visits": value}}]
        days = {f"day{i}": row for i in range(5)}
        result = MagicMock()
        result.__enter__.return_value.read.return_value = json.dumps({"data": {"viewer": {"accounts": [days]}}})
        return result

    def test_disjoint_intervals(self, fetch):
        import re
        from collector.edition import visits
        fetch.side_effect = [self.response(v) for v in [2, 1, None, 1, 0, 2]]
        self.assertEqual(visits(), 30)
        windows = [pair for call in fetch.call_args_list for pair in re.findall(
            r'datetime_geq: "(.*?)", datetime_lt: "(.*?)"', json.loads(call.args[0].data)["query"])]
        self.assertEqual(len(windows), 30)
        self.assertTrue(all(a[0] == b[1] for a, b in zip(windows, windows[1:])))
        self.assertEqual((datetime.fromisoformat(windows[0][1].rstrip("Z")) -
                          datetime.fromisoformat(windows[-1][0].rstrip("Z"))).days, 30)

    def test_zero_is_distinct_from_no_measurement_or_partial_result(self, fetch):
        from collector.edition import visits
        fetch.return_value = self.response(None)
        self.assertIsNone(visits())
        fetch.return_value = self.response(0)
        self.assertEqual(visits(), 0)
        fetch.side_effect = [self.response(3), TimeoutError()]
        self.assertIsNone(visits())
