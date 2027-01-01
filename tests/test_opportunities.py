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
                                     SLACK_OPPORTUNITIES_CHANNEL_ID=BOARD, SLACK_EDITOR_USER_ID="editor",
                                     GITHUB_OUTPUT=""))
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
        if method == "auth.test":
            return {"user_id": "collector", "bot_id": "B123"}
        channel = fields["channel"]
        if channel == BOARD and self.broken:
            raise SlackError(method + ": not_in_channel")
        if method == "conversations.info":
            return {"channel": {"name": "opportunities", "is_member": True}}
        if method == "conversations.history":
            return {"messages": self.posts[channel]}
        if method == "conversations.replies":
            return {"messages": [{"ts": fields["ts"]}, *self.posts[(channel, fields["ts"])]]}
        if method == "chat.postMessage":
            self.sent[channel].append(fields)
            # Deliberately use the same timestamps in both channels.
            return {"ts": str(len(self.sent[channel])) + ".0"}
        if method == "reactions.get":
            ts = fields["timestamp"]
            for msg in self.posts[(channel, "1.0")]:
                if msg.get("ts") == ts and msg.get("user") == "editor":
                    return {"message": msg}
            vote = self.votes.get((channel, ts))
            reactions = [{"name": vote, "users": ["editor"]}] if vote else []
            blocks = self.sent[channel][int(float(ts))-1].get("blocks", []) if ts == "2.0" else []
            return {"message": {"reactions": reactions, "blocks": blocks}}
        self.fail(method)

    def seed(self, *items):
        write_json(self.queue, {i["id"]: {"item": i, "state": "pending"} for i in items})

    def test_digest_leads_prefer_originals_and_dont_inherit_the_digest_date(self):
        lead = dict(item("a", "Alchemy in Byzantium"), source="byzantio-explained", published="2026-12-31")
        stale = dict(item("b", "An old discovery"), source="byzantio-explained", published="2026-12-31")
        repeat = dict(lead, id="c" * 20, url="https://example.test/other")
        primary = "https://www.degruyterbrill.com/document/doi/10.1515/9783111589619/html"
        origins = {lead["url"]: primary, repeat["url"]: primary,
                   stale["url"]: "https://greekreporter.com/2026/05/12/discovery/"}
        evidence = self.archive.parent / "evidence.json"
        write_json(evidence, {"_originals": origins})
        write_json(self.archive, {"items": [lead, stale, repeat]})
        with patch.dict(os.environ, NEWS_EVIDENCE_FILE=str(evidence)):
            review.review(self.slack, stage_only=True)
            review.review(self.slack, stage_only=True)
        records = read_json(self.queue)
        self.assertEqual(list(records), [lead["id"]])
        self.assertEqual(records[lead["id"]]["via"], lead["url"])
        self.assertEqual(records[lead["id"]]["item"], dict(lead, url=primary, published=None))
        self.slack.request.assert_not_called()

    def test_repeat_issue_is_caught_even_when_only_in_yesterdays_queue(self):
        prior = dict(item("a", "This week we look at the new issue of the Journal of Late Antiquity (fall 2026, volume..."),
                     source="spbs", category="publication", published="2026-12-15")
        title = "New Issue of the Journal of Late Antiquity"
        lead = dict(item("b", title), source="byzantio-explained", category="publication",
                    description=title + " Volume 19, Number 2", published="2026-12-31")
        original = {"item": prior, "state": "pending", "thread": "12.0", "message": "12.1"}
        write_json(self.queue, {prior["id"]: original, lead["id"]: {"item": lead, "state": "pending"}})
        other = dict(item("c", title), description=title + " Volume 19, Number 1")
        review_article = item("d", "A review of the new issue of the Journal of Late Antiquity (fall 2026)")
        unrelated = item("e", title)
        write_json(self.archive, {"items": [other, review_article, unrelated]})
        review.review(self.slack, stage_only=True)
        records = read_json(self.queue)
        self.assertEqual(records[prior["id"]], original)
        self.assertEqual(records[lead["id"]]["state"], "duplicate")
        for keep in (other, review_article, unrelated):
            self.assertEqual(records[keep["id"]]["state"], "pending")
        self.slack.request.assert_not_called()

    def test_same_batch_prefers_firsthand_issue_and_rechecks_older_digest_destinations(self):
        primary = item("a", "Latest issue of the Journal of Late Antiquity, Vol. 19, No. 2")
        repeat = dict(item("b", "New issue of Journal of Late Antiquity (autumn 2026)"), source="byzantio-explained")
        book = dict(item("c", "Alchemy in Byzantium"), source="byzantio-explained", published="2026-12-31")
        self.seed(book)
        destination = "https://www.degruyterbrill.com/document/doi/10.1515/9783111589619/html"
        evidence = self.archive.parent / "evidence.json"
        write_json(evidence, {"_originals": {book["url"]: destination}})
        write_json(self.archive, {"items": [repeat, primary]})
        with patch.dict(os.environ, NEWS_EVIDENCE_FILE=str(evidence)):
            review.review(self.slack, stage_only=True)
            review.review(self.slack, stage_only=True)
        records = read_json(self.queue)
        self.assertEqual(set(records), {book["id"], primary["id"]})
        self.assertEqual(records[book["id"]]["item"], dict(book, url=destination, published=None))
        self.assertEqual(records[book["id"]]["via"], book["url"])
        self.slack.request.assert_not_called()

    def test_suppressed_backlog_cannot_hide_the_original_while_it_waits_for_delivery(self):
        primary = item("a", "New issue of the Journal of Late Antiquity (fall 2026)")
        repeat = dict(item("b", "New issue of the Journal of Late Antiquity 19.2"), source="byzantio-explained")
        self.seed(repeat, primary)
        write_json(self.archive, {"items": [repeat, primary]})
        for _ in range(2):
            review.review(self.slack, stage_only=True)
            records = read_json(self.queue)
            self.assertEqual(records[repeat["id"]]["state"], "duplicate")
            self.assertEqual(records[primary["id"]]["state"], "pending")
        review.notify(self.slack, receipt=False)
        self.assertEqual(len(self.sent[NEWS]), 2)
        self.assertIn(primary["url"], self.sent[NEWS][1]["text"])

    def test_prefer_podcast_over_matching_book_notice_but_keep_a_separate_review(self):
        notice = dict(item("a", "Phantom Byzantium: Europe, Empire"), source="byzantio-explained",
                      description="Phantom Byzantium: Europe, Empire by Anthony Kaldellis")
        episode = dict(item("b", "165. My new book Phantom Byzantium, with Bryan Lauer"),
                       source="byzantium-and-friends", category="podcast")
        repost = dict(item("c", episode["title"][5:]), source="medievalists")
        article = dict(item("d", notice["title"]), source="byzantio-explained",
                       description="A review of Phantom Byzantium by Anthony Kaldellis")
        write_json(self.archive, {"items": [notice, repost, article, episode]})
        review.review(self.slack, stage_only=True)
        self.assertEqual(set(read_json(self.queue)), {episode["id"], article["id"]})
        write_json(self.archive, {"items": [notice, repost]})
        review.review(self.slack, stage_only=True)
        self.assertEqual(set(read_json(self.queue)), {episode["id"], article["id"]})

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

    def test_missing_ack_recovers_original_draft_and_calendar_vote(self):
        self.seed(OFFER)
        draft = dict(PAPER, dates=[dict(start="2027-01-01", end="2027-01-01",
                     label="Abstract deadline", title="Books in Motion", location="")])
        editor = Mock(remaining=1, deadline=float("inf"), reason="", sources={"doaks": {"name": "Dumbarton Oaks"}})
        editor.draft.return_value = draft
        self.editor.return_value = editor

        def accepted(method, fields, **options):
            result = self.request(method, fields, **options)
            if method == "chat.postMessage" and fields.get("thread_ts"):
                self.posts[(BOARD, "1.0")].append(dict(fields, ts="2.0", bot_id="B123"))
                raise SlackError("chat.postMessage did not return a usable response")
            return result

        self.slack.request.side_effect = accepted
        review.notify(self.slack, receipt=True)
        self.assertEqual(len(self.sent[BOARD]), 2)
        record = read_json(self.queue)[OFFER["id"]]
        self.assertEqual(record["message"], "2.0")
        self.assertEqual(record["draft_hash"], review.draft_hash(OFFER, draft))
        self.assertTrue(record["calendar_preview"])
        self.assertNotIn(PAPER["summary"], self.queue.read_text())
        self.votes[(BOARD, "2.0")] = "white_check_mark"
        review.review(self.slack)
        self.assertEqual(read_json(self.archive)["items"], [OFFER])
        self.assertEqual(read_json(self.queue)[OFFER["id"]]["calendar"], draft["dates"])
        self.assertEqual(editor.draft.call_count, 1)

    def test_recover_pre_fix_reply_on_second_page_before_approval_sweep(self):
        item = dict(OFFER, url="https://example.test/december#:~:text=Books%20in%20Motion")
        self.seed(item)
        records = read_json(self.queue)
        record = records[item["id"]]
        record.update(thread="1.0", channel_id=BOARD, draft_checked=True)
        write_json(self.queue, records)
        text = f"*Web* · {review.slack_link(item)} · Added {item['first_seen']}"
        client = self.slack.in_channel(BOARD)
        client.post("header")
        client.post(text, "1.0", draft=PAPER)
        match = dict(self.sent[BOARD][1], user="collector", ts="2.0")

        def paged(method, fields, **options):
            if method == "conversations.replies":
                self.assertEqual(fields["channel"], BOARD)
                if fields.get("cursor") == "page2":
                    return {"messages": [match]}
                return {"messages": [{"ts": "1.0"}, dict(match, user="other", ts="1.1")],
                        "has_more": True, "response_metadata": {"next_cursor": "page2"}}
            return self.request(method, fields, **options)

        self.slack.request.side_effect = paged
        self.votes[(BOARD, "2.0")] = "white_check_mark"
        review.review(self.slack)
        self.assertEqual(read_json(self.archive)["items"], [item])
        self.assertEqual(read_json(self.archive.parent / "news-copy.json"), {item["id"]: PAPER})
        self.assertEqual(len(self.sent[BOARD]), 2)
        self.editor.assert_not_called()

    def test_partial_delivery_caps_counts_and_redrafts_only_after_verified_absence(self):
        self.seed(LECTURE, OFFER, FUNDING)
        editor = Mock(remaining=2, deadline=float("inf"), reason="", sources={"doaks": {"name": "Dumbarton Oaks"}})
        editor.draft.side_effect = [None, PAPER, PAPER]
        self.editor.return_value = editor
        output = self.queue.with_name("outputs")
        self.enterContext(patch.dict(os.environ, GITHUB_OUTPUT=str(output)))

        def fail(method, fields, **options):
            if method == "chat.postMessage" and fields.get("thread_ts") and fields["channel"] == BOARD:
                return {}  # No usable timestamp and no matching reply.
            return self.request(method, fields, **options)

        self.slack.request.side_effect = fail
        with self.assertRaises(SlackError):
            review.notify(self.slack, receipt=True)
        self.assertEqual(output.read_text(), "review=1 of 2 confirmed, 1 queued\n")
        record = read_json(self.queue)[OFFER["id"]]
        self.assertNotIn("message", record)
        self.assertNotIn(PAPER["summary"], self.queue.read_text())
        self.assertIn("draft_hash", record)
        editor.remaining = 1
        self.slack.request.side_effect = self.request
        review.notify(self.slack, receipt=True)
        self.assertEqual(editor.draft.call_count, 3)
        self.assertEqual(len(self.sent[BOARD]), 2)
        self.assertIn(PAPER["summary"], self.sent[BOARD][-1]["text"])
        self.assertEqual(self.sent[BOARD][-1]["thread_ts"], "1.0")

    def test_unreadable_or_ambiguous_reply_does_not_duplicate_or_block_news(self):
        self.seed(OFFER, LECTURE)
        records = read_json(self.queue)
        record = records[OFFER["id"]]
        record.update(thread="1.0", channel_id=BOARD, draft_checked=True)
        write_json(self.queue, records)
        self.broken = True
        with self.assertRaises(SlackError):
            review.notify(self.slack, receipt=True)
        self.assertEqual(len(self.sent[NEWS]), 2)
        self.assertFalse(self.sent[BOARD])
        self.broken = False
        reply = dict(ts="2.0", user="collector", thread_ts="1.0",
                     text=f"*Web* · {review.slack_link(OFFER)} · Added {OFFER['first_seen']}")
        self.posts[(BOARD, "1.0")] = [reply, dict(reply, ts="3.0")]
        with self.assertRaises(SlackError):
            review.notify(self.slack, receipt=True)
        self.assertFalse(self.sent[BOARD])
        self.assertNotIn("message", read_json(self.queue)[OFFER["id"]])

    def test_mismatch_and_incomplete_reads_never_become_receipts(self):
        item = dict(OFFER, url="https://example.test/p/december#:~:text=one")
        record = dict(item=item, state="pending", thread="1.0", channel_id=BOARD)
        line = f"*Web* · {review.slack_link(item)} · Added {item['first_seen']}"
        reply = dict(ts="2.0", user="collector", thread_ts="1.0", text=line)
        self.posts[(BOARD, "1.0")] = [dict(reply, user="editor"), dict(reply, thread_ts="other"),
                                     dict(reply, text=line.replace("text=one", "text=two"))]
        self.assertFalse(review.reconcile(self.slack, [record]))
        self.assertNotIn("message", record)
        self.slack.request.side_effect = [{"user_id": "collector"}, {"messages": [{"ts": "1.0"}], "has_more": True}]
        self.assertEqual(review.reconcile(self.slack, [record]), [record])
        self.assertNotIn("message", record)

    def test_delivery_probe_is_read_only_even_when_the_reply_exists(self):
        record = dict(item=OFFER, state="pending", thread="1.0", channel_id=BOARD)
        write_json(self.queue, {OFFER["id"]: record})
        original = self.queue.read_bytes()
        line = f"*Web* · {review.slack_link(OFFER)} · Added {OFFER['first_seen']}"
        self.posts[(BOARD, "1.0")] = [dict(ts="2.0", user="collector", thread_ts="1.0", text=line)]
        with patch.object(review, "Slack", return_value=self.slack), \
                patch("sys.argv", ["slack_review", "check-delivery"]), patch("builtins.print") as output:
            self.assertEqual(review.main(), 0)
        self.assertIn("Found: 1.", output.call_args.args[0])
        self.assertEqual(self.queue.read_bytes(), original)
        self.assertFalse(self.sent)
        self.editor.assert_not_called()

    def test_changed_draft_keeps_its_original_hash_and_waits(self):
        record = dict(item=OFFER, state="pending", thread="1.0", channel_id=BOARD)
        review.remember_draft(record, PAPER)
        line = f"*Web* · {review.slack_link(OFFER)} · Added {OFFER['first_seen']}"
        self.slack.in_channel(BOARD).post(line, "1.0", draft=dict(PAPER, headline="Changed"))
        self.posts[(BOARD, "1.0")] = [dict(self.sent[BOARD][0], ts="2.0", user="collector")]
        self.assertEqual(review.reconcile(self.slack, [record]), [record])
        self.assertNotIn("message", record)
        self.assertEqual(record["draft_hash"], review.draft_hash(OFFER, PAPER))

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
        write_json(self.archive.parent / "news-copy.json", {LECTURE["id"]: {
            "headline": "A lecture in Athens", "summary": "Scholars discuss the city walls of Constantinople."}})
        review.notify(self.slack, receipt=True)
        self.votes = {(NEWS, "2.0"): "white_check_mark"}
        self.broken = True
        review.review(self.slack)
        self.assertEqual(read_json(self.archive)["items"], [LECTURE])
        self.assertEqual(read_json(self.queue)[FUNDING["id"]]["state"], "pending")

    def test_only_approved_editor_copy_from_the_right_thread_unlocks_a_hold(self):
        self.seed(FUNDING)
        review.notify(self.slack, receipt=True)
        record = read_json(self.queue)[FUNDING["id"]]
        self.assertIn("Needs editing", self.sent[BOARD][1]["text"])
        self.assertTrue(record["needs_copy"])
        self.votes[(BOARD, "2.0")] = "white_check_mark"
        replies = self.posts[(BOARD, "1.0")]
        command = review.edit_command(record)
        body = command + "\n" + PAPER["headline"] + "\n" + PAPER["summary"]
        msg = dict(ts="3.0", thread_ts="1.0", user="editor", text=body,
                   reactions=[{"name":"white_check_mark", "users":["editor"]}])
        for invalid in [dict(msg, user="elsewhere"), dict(msg, thread_ts="2.0"), dict(msg, text="Edit other\nA\nB"),
                        dict(msg, text=command+"\nHeadline"), dict(msg, reactions=[]),
                        dict(msg, text=body + " https://example.test/"), dict(msg, bot_id="fake"),
                        dict(msg, reactions=[{"name":"white_check_mark", "users":["elsewhere"]}])]:
            replies[:] = [invalid]
            review.review(self.slack)
            self.assertEqual(read_json(self.archive)["items"], [])
        replies[:] = [msg, dict(msg, ts="4.0", reactions=[])]
        review.review(self.slack)
        self.assertEqual(read_json(self.archive)["items"], [])
        replies[:] = [msg]
        with patch.object(review.Slack, "review_replies", side_effect=SlackError("offline")):
            review.review(self.slack)
        self.assertEqual(read_json(self.archive)["items"], [])
        review.review(self.slack)
        self.assertEqual(read_json(self.archive)["items"], [FUNDING])
        self.assertEqual(read_json(self.archive.parent/"news-copy.json"), {FUNDING["id"]: PAPER})
        self.assertNotIn(command, self.queue.read_text())
        self.editor.assert_called_once()

    def test_rejection_beats_an_edit_and_does_not_send_another_copy(self):
        self.seed(LECTURE)
        review.notify(self.slack, receipt=True)
        self.votes[(NEWS, "2.0")] = "x"
        review.review(self.slack)
        self.assertEqual(read_json(self.queue)[LECTURE["id"]]["state"], "rejected")
        self.assertEqual(read_json(self.archive)["items"], [])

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
