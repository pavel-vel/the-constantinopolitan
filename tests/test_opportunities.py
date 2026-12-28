"""Channel routing and reaction safety without network, model calls or Slack posts."""
from collections import defaultdict
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from collector import slack_review as review
from collector.archive import read_json, write_json
from collector.review_export import approved_records
from collector.slack_channels import SlackError, check_access, classify, destination

NEWS = "C0000000001"
BOARD = "C0000000002"


def item(key, title):
    return {"id": key * 20, "source": "doaks", "first_seen": "2026-12-20",
            "title": title, "category": "announcement", "url": "https://example.test/" + key}


LECTURE = item("a", "Online lecture on Byzantine Constantinople")
OFFER = item("b", "Seeking abstracts for a workshop")
FUNDING = item("c", "Visiting research fellowships")
PAPER = {"headline": "The title of the workshop",
         "summary": "The organisers invite abstracts by 1 January 2027 for a workshop in May."}


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SLACK_CHANNEL_ID=NEWS, SLACK_BOT_TOKEN="fake",
                                     SLACK_OPPORTUNITIES_CHANNEL_ID=BOARD, SLACK_EDITOR_USER_ID="editor"))
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.queue = data / "review.json"
        self.archive = data / "archive.json"
        write_json(data / "sources.json", {"doaks": {"name": "Dumbarton Oaks"}, "editorial": {"name": "Editorial"}})
        write_json(data / "manual.json", [])
        write_json(self.archive, {"items": []})
        write_json(self.queue, {})
        self.enterContext(patch.multiple(review, DATA=data, QUEUE=self.queue, ARCHIVE=self.archive))
        self.enterContext(patch.object(review.subprocess, "check_output", return_value=b'{"items":[]}'))
        self.enterContext(patch.object(review.time, "sleep"))
        self.editor = self.enterContext(patch.object(review, "configured_editor", return_value=None))
        self.slack = review.Slack()
        self.slack.request = Mock(side_effect=self.request)
        self.sent = defaultdict(list)
        self.votes = {}
        self.posts = defaultdict(list)
        self.broken = False

    def request(self, method, fields, **options):
        channel = fields["channel"]
        if channel == BOARD and self.broken:
            raise SlackError(method + ": not_in_channel")
        if method == "conversations.info":
            return {"channel": {"name": "opportunities", "is_member": True}}
        if method == "conversations.history":
            return {"messages": self.posts[channel]}
        if method == "chat.postMessage":
            self.sent[channel].append(fields)
            # Deliberately use the same timestamps in both channels.
            return {"ts": str(len(self.sent[channel])) + ".0"}
        if method == "reactions.get":
            ts = fields["timestamp"]
            vote = self.votes.get((channel, ts))
            reactions = [{"name": vote, "users": ["editor"]}] if vote else []
            blocks = self.sent[channel][int(float(ts))-1].get("blocks", []) if ts == "2.0" else []
            return {"message": {"reactions": reactions, "blocks": blocks}}
        self.fail(method)

    def seed(self, *items):
        write_json(self.queue, {i["id"]: {"item": i, "state": "pending"} for i in items})

    def test_empty_collection_posts_once_per_channel_without_creating_review_items(self):
        with patch.object(review, "classify") as classify_batch:
            review.notify(self.slack, receipt=True)
            review.notify(self.slack, receipt=True, decisions_only=True)
            review.notify(self.slack, receipt=False)
            classify_batch.assert_not_called()
        self.assertEqual(len(self.sent[NEWS]), 1)
        self.assertEqual(len(self.sent[BOARD]), 1)
        self.assertIn("Collection complete. No new opportunities for review.", self.sent[BOARD][0]["text"])
        self.assertNotIn("thread_ts", self.sent[BOARD][0])
        self.assertEqual(read_json(self.queue), {})

    def test_news_only_posts_board_receipt_and_does_not_repeat_at_publication(self):
        self.seed(LECTURE)
        review.notify(self.slack, receipt=True)
        review.notify(self.slack, receipt=False, decisions_only=True)
        self.assertEqual(len(self.sent[NEWS]), 2)
        self.assertEqual(len(self.sent[BOARD]), 1)
        self.assertIn("No new opportunities", self.sent[BOARD][0]["text"])

    def test_deferred_items_and_sorting_failures_are_distinct_from_empty_results(self):
        self.seed(LECTURE, FUNDING)
        with patch.object(review, "review_limit", return_value=1):
            review.notify(self.slack, receipt=True)
        self.assertIn("1 still queued", self.sent[BOARD][0]["text"])
        with patch.object(review, "classify", return_value=[None]):
            review.notify(self.slack, receipt=True)
        self.assertIn("sorting failed", self.sent[BOARD][1]["text"])
        self.assertIn("#newsfeed", self.sent[BOARD][1]["text"])
        self.assertNotIn("No new opportunities", self.sent[BOARD][1]["text"])

    def test_empty_channel_access_failure_warns_news(self):
        self.broken = True
        review.notify(self.slack, receipt=True)
        self.assertFalse(self.sent[BOARD])
        self.assertIn("Could not verify access", self.sent[NEWS][0]["text"])

    def test_receipt_failure_surfaces_after_delivering_news(self):
        self.seed(LECTURE)
        def fail_receipt(method, fields, **options):
            if fields["channel"] == BOARD and method == "chat.postMessage":
                raise SlackError("chat.postMessage: restricted_action")
            return self.request(method, fields, **options)
        self.slack.request.side_effect = fail_receipt
        with self.assertRaises(SlackError):
            review.notify(self.slack, receipt=True)
        self.assertEqual(len(self.sent[NEWS]), 2)
        self.assertTrue(read_json(self.queue)[LECTURE["id"]]["message"])

    def test_one_run_shared_drafts_separate_reactions_and_receipts(self):
        self.seed(LECTURE, OFFER, FUNDING)
        editor = Mock(remaining=2, deadline=float("inf"), reason="", sources={"doaks": {"name": "Dumbarton Oaks"}})
        editor.draft.side_effect = [None, PAPER]
        self.editor.return_value = editor
        review.notify(self.slack, receipt=True)
        self.assertEqual(editor.draft.call_count, 2)
        self.assertIn(LECTURE["url"], self.sent[NEWS][1]["text"])
        self.assertEqual(len(self.sent[BOARD]), 2)
        self.assertIn("Call for papers", self.sent[BOARD][1]["text"])
        self.assertEqual(self.sent[BOARD][1]["thread_ts"], "1.0")
        history = read_json(self.queue)
        self.assertNotIn("thread", history[FUNDING["id"]])
        self.assertNotIn(PAPER["summary"], self.queue.read_text())
        self.assertEqual(history[OFFER["id"]]["channel_id"], BOARD)
        self.votes = {(NEWS, "2.0"): "x", (BOARD, "2.0"): "white_check_mark"}
        review.review(self.slack)
        self.assertEqual(read_json(self.archive)["items"], [OFFER])
        self.assertEqual(read_json(self.archive.parent/"news-copy.json"), {OFFER["id"]: PAPER})
        public = approved_records(read_json(self.queue), read_json(self.archive))
        self.assertNotIn(BOARD, str(public))
        self.assertNotIn(LECTURE["id"], public)
        review.notify(self.slack, receipt=False, decisions_only=True)
        self.assertIn("Rejected", self.sent[NEWS][-1]["text"])
        self.assertIn("Approved", self.sent[BOARD][-1]["text"])
        self.assertEqual(self.sent[BOARD][-1]["thread_ts"], "1.0")
        self.assertEqual(editor.draft.call_count, 2)

    def test_preexisting_thread_stays_in_news(self):
        self.seed(FUNDING)
        records = read_json(self.queue)
        records[FUNDING["id"]]["thread"] = "1234.5"
        write_json(self.queue, records)
        review.notify(self.slack, receipt=True)
        self.assertEqual(self.sent[NEWS][0]["thread_ts"], "1234.5")
        self.assertEqual(len(self.sent[BOARD]), 1)
        self.assertIn("existing #newsfeed threads", self.sent[BOARD][0]["text"])

    def test_unavailable_channel_falls_back_before_any_message(self):
        self.seed(FUNDING)
        self.broken = True
        review.notify(self.slack, receipt=True)
        self.assertEqual(len(self.sent[NEWS]), 2)
        self.assertIn("Could not verify access", self.sent[NEWS][0]["text"])
        self.assertFalse(self.sent[BOARD])
        self.assertNotIn("channel_id", read_json(self.queue)[FUNDING["id"]])

    def test_refused_new_thread_falls_back_but_timeout_does_not_duplicate(self):
        def refused(method, fields, **options):
            if fields["channel"] == BOARD and method == "chat.postMessage":
                raise SlackError("chat.postMessage: restricted_action")
            return self.request(method, fields, **options)
        self.seed(FUNDING)
        self.slack.request.side_effect = refused
        review.notify(self.slack, receipt=True)
        self.assertEqual(len(self.sent[NEWS]), 2)
        self.assertNotIn("channel_id", read_json(self.queue)[FUNDING["id"]])
        self.seed(FUNDING)
        def timed_out(method, fields, **options):
            if method == "chat.postMessage":
                raise SlackError("chat.postMessage did not return a usable response")
            return self.request(method, fields, **options)
        self.slack.request.side_effect = timed_out
        with self.assertRaises(SlackError):
            review.notify(self.slack, receipt=True)
        self.assertEqual(len(self.sent[NEWS]), 2)
        self.assertNotIn("thread", read_json(self.queue)[FUNDING["id"]])

    def test_one_channel_failure_cannot_approve_or_block_the_other(self):
        self.seed(FUNDING, LECTURE)
        review.notify(self.slack, receipt=True)
        self.votes = {(NEWS, "2.0"): "white_check_mark"}
        self.broken = True
        review.review(self.slack)
        self.assertEqual(read_json(self.archive)["items"], [LECTURE])
        self.assertEqual(read_json(self.queue)[FUNDING["id"]]["state"], "pending")

    def test_manual_links_in_opportunities_read_once(self):
        ts = "1797253200.000100"
        self.posts[BOARD].append({"ts": ts, "user": "editor", "text": "https://example.test/fellowships",
                                  "reactions": [{"name": "white_check_mark"}]})
        self.votes[(BOARD, ts)] = "white_check_mark"
        review.review(self.slack)
        review.review(self.slack)
        self.assertEqual(len(read_json(self.archive)["items"]), 1)
        self.assertEqual(next(iter(read_json(self.queue).values()))["channel_id"], BOARD)

    def test_read_only_probe_and_disabled_mode(self):
        check_access(self.slack, destination(self.slack))
        self.assertEqual([x.args[0] for x in self.slack.request.call_args_list],
                         ["conversations.info", "conversations.history"])
        with patch.dict(os.environ, SLACK_OPPORTUNITIES_CHANNEL_ID=NEWS):
            self.assertRaises(SlackError, destination, self.slack)
        with patch.dict(os.environ, SLACK_OPPORTUNITIES_CHANNEL_ID=""):
            self.seed(FUNDING)
            review.notify(self.slack, receipt=True)
            self.assertEqual(len(self.sent[NEWS]), 2)
            self.assertFalse(self.sent[BOARD])

    def test_all_categories_and_no_classifier(self):
        rows = [LECTURE, FUNDING, item("d", "Research assistant position. Applications open"),
                item("e", "Summer school applications open"), item("f", "Call for papers"),
                item("g", "Call for membership of the commission")]
        batch = [({"item": x}, None, "") for x in rows]
        self.assertEqual([s["kind"] for s in classify(batch)],
                         ["news", "funding", "jobs", "courses", "papers", "other"])
        with patch("collector.slack_channels.subprocess.run", side_effect=FileNotFoundError):
            self.assertEqual(classify(batch), [None]*len(batch))
