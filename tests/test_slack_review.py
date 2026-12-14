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
        slack.post.side_effect = ["100.0", "100.1", "100.2", "100.3", "100.4", "100.5"]
        slack.decision.side_effect = ["approved", "rejected"]
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            archive = data / "archive.json"
            queue = data / "slack-review.json"
            archive.write_text(json.dumps({"items": items}))
            (data / "manual.json").write_text("[]")
            with (
                patch.object(slack_review, "DATA", data),
                patch.object(slack_review, "ARCHIVE", archive),
                patch.object(slack_review, "QUEUE", queue),
                patch.object(slack_review.subprocess, "check_output", return_value=b'{"items": []}'),
            ):
                slack_review.review(slack)
                self.assertEqual(slack_review.read_json(archive)["items"], [])
                slack_review.notify(slack, receipt=True)
                root, first, second = slack.post.call_args_list
                self.assertIn("Found 2 new items", root.args[0])
                self.assertEqual(first.args[1], "100.0")
                self.assertEqual(second.args[1], "100.0")
                self.assertIn("/one", first.args[0])
                self.assertIn("/two", second.args[0])

                slack_review.review(slack)
                self.assertEqual(slack_review.read_json(archive)["items"], items[:1])
                records = slack_review.read_json(queue)
                self.assertEqual(records["one"]["state"], "approved")
                self.assertEqual(records["two"]["state"], "rejected")
                slack_review.notify(slack, receipt=False)
                calls = slack.post.call_args_list
                self.assertIn("Approved", calls[-2].args[0])
                self.assertIn("Rejected", calls[-1].args[0])
