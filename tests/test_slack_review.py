import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from collector import slack_review


class SlackReviewTests(unittest.TestCase):
    def test_one_thread_two_independent_decisions(self):
        items = [
            {"id": "one", "title": "First article", "url": "https://example.org/one", "first_seen": "2026-12-14"},
            {"id": "two", "title": "Second article", "url": "https://example.org/two", "first_seen": "2026-12-14"},
        ]
        slack = Mock()
        slack.editor_posts.return_value = []
        slack.post.side_effect = ["100.0", "100.1", "100.2", "100.3", "100.4", "100.5"]
        slack.decision.side_effect = ["approved", "rejected"]
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            archive = data / "archive.json"
            queue = data / "slack-review.json"
            queue.write_text("{}")
            archive.write_text(json.dumps({"items": items}))
            (data / "manual.json").write_text("[]")
            (data / "news-copy.json").write_text(json.dumps({"one": {
                "headline": "First article", "summary": "The existing editorial summary for this story."}}))
            (data / "sources.json").write_text("{}")
            with (
                patch.object(slack_review, "DATA", data),
                patch.object(slack_review, "ARCHIVE", archive),
                patch.object(slack_review, "QUEUE", queue),
                patch.object(slack_review.subprocess, "check_output", return_value=b'{"items": []}'),
            ):
                slack_review.review(slack, stage_only=True)
                slack.editor_posts.assert_not_called()
                # Publication starts from the committed, approved archive.
                archive.write_text('{"items": []}')
                slack_review.notify(slack, receipt=True)
                root, first, second = slack.post.call_args_list
                self.assertIn("2 items ready for review", root.args[0])
                self.assertEqual(first.args[1], "100.0")
                self.assertEqual(second.args[1], "100.0")
                self.assertIn("/one", first.args[0])
                self.assertIn("/two", second.args[0])

                slack_review.review(slack, stage_only=True)
                slack.decision.assert_not_called()
                slack_review.review(slack)
                self.assertEqual(slack_review.read_json(archive)["items"], items[:1])
                records = slack_review.read_json(queue)
                self.assertEqual(records["one"]["state"], "approved")
                self.assertEqual(records["two"]["state"], "rejected")
                slack_review.notify(slack, receipt=False)
                calls = slack.post.call_args_list
                self.assertIn("Approved", calls[-2].args[0])
                self.assertIn("Rejected", calls[-1].args[0])

    def test_editor_post_requires_approval_and_uses_post_month(self):
        slack = Mock()
        slack.editor_posts.return_value = [
            {"ts": "1797253200.000100", "text": "<https://example.org/article?utm_source=slack|Article name>", "reactions": [{"name": "white_check_mark"}]},
            {"ts": "1797253201.000100", "text": "<https://example.org/unreviewed>"},
        ]
        slack.decision.return_value = "approved"
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            (data / "sources.json").write_text('{"editorial": {}}')
            with patch.object(slack_review, "DATA", data):
                queue, published = {}, {}
                slack_review.review_submissions(slack, queue, published)
        self.assertEqual(len(published), 1)
        item = next(iter(published.values()))
        self.assertEqual(item["url"], "https://example.org/article")
        self.assertEqual(item["title"], "Article name")
        self.assertTrue(item["first_seen"].startswith("2026-12"))
        slack.decision.assert_called_once_with("1797253200.000100")
        self.assertEqual(queue[item["id"]]["thread"], "1797253200.000100")

    def test_published_editor_submission_can_be_removed_and_restored(self):
        item = {"id": "one", "title": "Article", "url": "https://example.org/article"}
        record = {"item": item, "state": "approved", "submitted": True,
                  "thread": "100.0", "message": "100.0", "receipt_sent": True}
        slack = Mock()
        slack.editor_posts.return_value = []
        slack.decision.side_effect = ["conflict", "rejected", "approved"]
        published = {"one": item}
        queue = {"one": record}
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            (data / "sources.json").write_text("{}")
            with patch.object(slack_review, "DATA", data):
                slack_review.review_submissions(slack, queue, published)
                self.assertEqual(published, {"one": item})
                slack_review.review_submissions(slack, queue, published)
                self.assertEqual(published, {})
                self.assertEqual(record["state"], "removed")
                self.assertNotIn("receipt_sent", record)
                slack_review.review_submissions(slack, queue, published)
                self.assertEqual(published, {"one": item})
                self.assertEqual(record["state"], "approved")
