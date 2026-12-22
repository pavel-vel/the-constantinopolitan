from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from collector import slack_review
from collector.review_export import PUBLIC, approved_records


class ReviewExportTest(TestCase):
    def test_only_approved_archive_matches_and_public_fields_leave_the_queue(self):
        item = {"id": "a" * 20, "url": "https://example.org/news", "notes": "private"}
        archive = {"items": [item]}
        date = dict(title="Lecture", location="Athens", start="2027-01-11", end="2027-01-11", label="Lecture")
        row = dict(state="approved", item=item, calendar=[dict(date, internal="private")],
                   thread="private", message="private", reference={"facts": "private"})
        queue = {"submission:123": row}
        self.assertEqual(approved_records(queue, archive), {
            item["id"]: {"state": "approved", "item": {"id": item["id"], "url": item["url"]}, "calendar": [date]}
        })
        for state in ("rejected", "pending", "duplicate", "removed", "conflict"):
            self.assertEqual(approved_records({"a": dict(row, state=state)}, archive), {})
        self.assertEqual(approved_records(queue, {"items": [dict(item, url="https://other.example")]}), {})
        self.assertEqual(approved_records(queue, {"items": []}), {})

    def test_missing_or_public_queue_fails_closed(self):
        with self.assertRaises(ValueError):
            approved_records({}, {"items": []})
        for path in (None, PUBLIC, Path("data/archive.json")):
            with patch.object(slack_review, "QUEUE", path), self.assertRaises(ValueError):
                slack_review.load_queue()
