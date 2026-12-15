import json
import unittest
from unittest.mock import patch

from collector.push import reserve, send


class PushTests(unittest.TestCase):
    def setUp(self):
        self.day = "2026-12-12"

    def item(self, id, published=None):
        return {"id": id, "first_seen": self.day, "published": published}

    def test_reserve_only_includes_new_visible_links(self):
        old = [self.item("existing")]
        self.assertEqual(reserve([], old, old, self.day, "1"), [])
        batch, = reserve(
            [], old, [
                *old, self.item("new"), self.item("before-archive", "2024"),
                {**self.item("hidden"), "url": "https://bsky.app/profile/example/post/example"},
            ], self.day, "1"
        )
        self.assertEqual(batch["items"], ["new"])

    def test_reserve_limits_batches_per_day_and_per_run(self):
        first = reserve([], [], [self.item("first")], self.day, "1")
        self.assertEqual(reserve(first, [], [self.item("second")], self.day, "1"), first)
        second = reserve(first, [], [self.item("second")], self.day, "2")
        self.assertEqual(len(second), 2)
        self.assertEqual(reserve(second, [], [self.item("third")], self.day, "3"), second)
        self.assertEqual(len(reserve(second, [], [self.item("third")], "2026-12-13", "3")), 3)

    def test_notification_points_to_its_batch_and_uses_a_stable_key(self):
        batch, = reserve([], [], [self.item("first"), self.item("second")], self.day, "1")
        with patch("collector.push.urlopen") as open_url, patch("builtins.print"):
            open_url.return_value.__enter__.return_value.read.return_value = '{"id":"sent"}'
            send(batch, "app-id", "test-key", "https://example.com/the-constantinopolitan/")
        payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual(payload["contents"]["en"], "2 new links in News")
        self.assertEqual(payload["url"], f"https://example.com/the-constantinopolitan/magazine/news/?update={batch['id']}")
        self.assertEqual(payload["idempotency_key"], batch["id"])

    def test_follower_count_reads_active_subscriptions(self):
        from collector.push import follower_count

        with patch("collector.push.urlopen") as open_url:
            response = open_url.return_value.__enter__.return_value
            response.read.return_value = '{"players":12,"messageable_players":0}'
            self.assertEqual(follower_count("app-id", "test-key"), 0)
