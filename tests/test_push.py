from datetime import datetime
import json
import unittest
from unittest.mock import patch, MagicMock

from collector.clock import window as phase
from collector.push import digest, send, window, SITE


class PushTests(unittest.TestCase):
    def test_schedule_in_winter_and_summer(self):
        for day, offset in (("2026-12-23", 2), ("2027-07-12", 3)):
            for hour, minute, action in [(9, 30, "collect"), (10, 0, "publish"),
                                         (18, 0, "collect"), (18, 30, "publish")]:
                created = datetime.fromisoformat(f"{day}T{hour-offset:02}:{minute+1:02}:00+00:00")
                self.assertEqual(phase(created), (action, f"{day}T{hour:02}:{minute:02}"))
        with self.assertRaises(ValueError):
            phase(datetime.fromisoformat("2026-12-23T12:15:00+02:00"))

    def test_one_daily_key_and_only_approved_visible_stories(self):
        early = window({}, "2026-12-23T10:00", ["old"], ["old","morning","hidden","withdrawn"])
        late = window(early, "2026-12-23T18:30", ["old","morning","hidden","withdrawn"], ["old","morning","hidden","evening"])
        self.assertEqual(early["id"], late["id"])
        self.assertEqual(late, window(late, late["slot"], late["items"], late["items"]))
        self.assertEqual(late["items"], ["evening","hidden","morning"])
        fetch = MagicMock()
        response = fetch.return_value.__enter__.return_value
        response.headers = {"X-News-Window": late["slot"]}
        response.read.return_value = json.dumps([
            {"id": "old"}, {"id": "morning", "title": "New book"}, {"id": "evening", "title": "Exhibition"}
        ])
        now = datetime.fromisoformat("2026-12-23T18:31")
        self.assertIsNone(digest(early, now.replace(hour=10), fetch))
        self.assertIsNone(digest(window({}, late["slot"], [], []), now, fetch))
        self.assertIsNone(digest(late, now.replace(day=24), fetch))
        fetch.assert_not_called()
        batch = digest(late, now, fetch)
        self.assertEqual(batch["items"], ["evening","morning"])
        self.assertEqual(window(late, "2026-12-24T10:00", [], [])["items"], [])
        response.headers = {}
        with self.assertRaises(SystemExit):
            digest(late, now, fetch, lambda _: None)

    def test_digest_excludes_board_items_even_if_they_are_the_only_approvals(self):
        batch = window({}, "2026-12-23T18:30", [], ["job", "paper", "story"])
        now = datetime.fromisoformat("2026-12-23T18:31")
        fetch = MagicMock()
        response = fetch.return_value.__enter__.return_value
        response.headers = {"X-News-Window": batch["slot"]}
        offers = [
            {"id": "job", "title": "Assistant Professor in Byzantine History", "summary": "Applications are open."},
            {"id": "paper", "title": "Call for papers", "category": "call"},
        ]
        response.read.return_value = json.dumps(offers)
        self.assertIsNone(digest(batch, now, fetch))
        response.read.return_value = json.dumps(offers + [{"id": "story", "title": "A new mosaic in Istanbul"}])
        self.assertEqual(digest(batch, now, fetch), {**batch, "items": ["story"]})
        with patch("collector.push.classify_stories", return_value=None), self.assertRaises(SystemExit):
            digest(batch, now, fetch)

    def test_only_opted_in_live_browsers(self):
        batch = window({}, "2026-12-23T18:30", [], ["first","second"])
        with patch("collector.push.urlopen") as open_url, patch("builtins.print"):
            open_url.return_value.__enter__.return_value.read.return_value = '{"id":"sent"}'
            send(batch, "app-id", "test-key", SITE)
        payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual(payload["contents"]["en"], "2 new stories in News")
        self.assertEqual(payload["url"], "https://theconstantinopolitan.com/news/")
        self.assertEqual(payload["idempotency_key"], batch["id"])
        self.assertEqual(payload["filters"][0]["key"], "production_news")
        self.assertNotIn("included_segments", payload)

    def test_follower_count_reads_active_subscriptions(self):
        from collector.push import follower_count
        with patch("collector.push.urlopen") as open_url:
            response = open_url.return_value.__enter__.return_value
            response.read.return_value = '{"players":12,"messageable_players":0}'
            self.assertEqual(follower_count("app-id", "test-key"), 0)


@patch.dict("os.environ", {"CLOUDFLARE_ANALYTICS_API_TOKEN": "test",
                           "CLOUDFLARE_ANALYTICS_ACCOUNT_ID": "account",
                           "CLOUDFLARE_ANALYTICS_SITE_TAG": "site"})
@patch("collector.push.urlopen")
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
        from collector.push import visits
        fetch.side_effect = [self.response(v) for v in [2, 1, None, 1, 0, 2]]
        self.assertEqual(visits(), 30)
        windows = [pair for call in fetch.call_args_list for pair in re.findall(
            r'datetime_geq: "(.*?)", datetime_lt: "(.*?)"', json.loads(call.args[0].data)["query"])]
        self.assertEqual(len(windows), 30)
        self.assertTrue(all(a[0] == b[1] for a, b in zip(windows, windows[1:])))
        self.assertEqual((datetime.fromisoformat(windows[0][1].rstrip("Z")) -
                          datetime.fromisoformat(windows[-1][0].rstrip("Z"))).days, 30)

    def test_zero_is_distinct_from_no_measurement_or_partial_result(self, fetch):
        from collector.push import visits
        fetch.return_value = self.response(None)
        self.assertIsNone(visits())
        fetch.return_value = self.response(0)
        self.assertEqual(visits(), 0)
        fetch.side_effect = [self.response(3), TimeoutError()]
        self.assertIsNone(visits())
