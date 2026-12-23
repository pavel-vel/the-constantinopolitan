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
        response.read.return_value = '[{"id":"old"},{"id":"morning"},{"id":"evening"}]'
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

    def test_only_opted_in_live_browsers(self):
        batch = window({}, "2026-12-23T18:30", [], ["first","second"])
        with patch("collector.push.urlopen") as open_url, patch("builtins.print"):
            open_url.return_value.__enter__.return_value.read.return_value = '{"id":"sent"}'
            send(batch, "app-id", "test-key", SITE)
        payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual(payload["contents"]["en"], "2 new stories in News")
        self.assertEqual(payload["url"], "https://theconstantinopolitan.com/magazine/news/")
        self.assertEqual(payload["idempotency_key"], batch["id"])
        self.assertEqual(payload["filters"][0]["key"], "production_news")
        self.assertNotIn("included_segments", payload)

    def test_follower_count_reads_active_subscriptions(self):
        from collector.push import follower_count
        with patch("collector.push.urlopen") as open_url:
            response = open_url.return_value.__enter__.return_value
            response.read.return_value = '{"players":12,"messageable_players":0}'
            self.assertEqual(follower_count("app-id", "test-key"), 0)
