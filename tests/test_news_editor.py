import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from collector import __main__ as collect, news_editor as news, slack_review as review
from collector.adapters import spbs_rss
from collector.archive import read_json, write_json
from collector.instagram import parse_posts

STORY = {
    "id": "story", "url": "https://example.org/article", "title": "Original announcement",
    "source": "spbs", "category": "lecture", "first_seen": "2026-12-17",
}
SOURCES = {"spbs": {"name": "SPBS"}, "editorial": {"name": "Editorial picks"}}
TEXT = ("The exhibition Books & Buildings in Oxford explores Byzantine manuscripts. "
        "Visitors can compare the illustrations with photographs of the buildings they depict.")
COPY = {"headline": "Books & Buildings opens in Oxford",
        "summary": "Visitors can compare the illustrations in Byzantine manuscripts with photographs of the buildings they depict."}


def response(**changes):
    result = {**COPY, "status": "ready", "excerpt": "explores Byzantine manuscripts", **changes}
    return {"status": "completed", "output": [
        {"type": "reasoning"},
        {"type": "message", "content": [{"type": "output_text", "text": json.dumps(result)}]},
    ]}


class NewsEditorTests(unittest.TestCase):
    def test_contemporary_byzantine_painting_is_a_proper_name(self):
        title = "Fikos on contemporary Byzantine painting"
        summary = ("Fikos looks back at contemporary Byzantine painting and the artists "
                   "who made it a movement. His account is @contemporarybyzantinepainting.")
        facts = news.payload({**STORY, "title": title}, "Fikos", title + ". " + summary)
        draft = news.extract_copy(response(headline=title, summary=summary, excerpt=title), facts)
        self.assertEqual(draft["headline"], "Fikos on Contemporary Byzantine Painting")
        self.assertIn("Contemporary Byzantine Painting", draft["summary"])
        self.assertIn("@contemporarybyzantinepainting", draft["summary"])

    def test_explicit_opt_in(self):
        for env in ({}, {"OPENAI_API_KEY": "test"}, {"OPENAI_NEWS_ENABLED": "true"},
                    {"OPENAI_NEWS_ENABLED": "false", "OPENAI_API_KEY": "test"}):
            with patch.dict(os.environ, env, clear=True):
                self.assertIsNone(news.configured_editor())
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test", "OPENAI_NEWS_ENABLED": "true"}, clear=True):
            self.assertIsInstance(news.configured_editor(), news.Editor)

    @patch.object(news, "build_opener")
    def test_request_has_only_public_evidence_and_no_credentials_in_body(self, opener):
        request = opener.return_value.open
        request.return_value.__enter__.return_value.read.return_value = json.dumps(response()).encode()
        raw = TEXT + " https://example.com/?token=private contact@example.com " + "Ω" * 8000
        editor = news.Editor("secret-key", {STORY["url"]: raw}, SOURCES)
        self.assertEqual(editor.draft(STORY), COPY)
        sent = request.call_args.args[0]
        self.assertEqual(sent.full_url, "https://api.openai.com/v1/responses")
        self.assertEqual(sent.get_header("Authorization"), "Bearer secret-key")
        body = json.loads(sent.data)
        self.assertIs(body["store"], False)
        self.assertIs(body["text"]["format"]["strict"], True)
        self.assertEqual(body["model"], news.MODEL)
        self.assertEqual(body["max_output_tokens"], 900)
        self.assertLessEqual(len(json.loads(body["input"])["evidence"].encode()), 6500)
        for word in ("secret-key", "private", "example.com", STORY["url"]):
            self.assertNotIn(word, body["input"])

    @patch.object(news, "request_draft")
    def test_usage_log_only_reports_token_counts(self, api):
        api.return_value = {**response(), "usage": {"input_tokens": 400, "output_tokens": 102, "detail": TEXT}}
        with self.assertLogs(level="INFO") as logs:
            draft = news.Editor("secret-key", {STORY["url"]: TEXT}, SOURCES).draft(STORY)
        self.assertEqual(draft, COPY)
        self.assertEqual(logs.output, ["INFO:root:OpenAI input_tokens = 400", "INFO:root:OpenAI output_tokens = 102"])

    @patch.object(news, "request_draft", return_value=response(status="hold"))
    def test_hold_is_distinct_from_a_skipped_request(self, api):
        item = {**STORY, "description": "x" * 399 + "…"}
        with self.assertLogs(level="INFO") as logs:
            self.assertIsNone(news.Editor("key", {}, SOURCES).draft(item))
            api.assert_not_called()
            self.assertIsNone(news.Editor("key", {STORY["url"]: TEXT}, SOURCES).draft(item))
            api.assert_called_once()
        self.assertIn("No API request made", logs.output[0])
        self.assertIn("withheld the draft", logs.output[1])
        self.assertNotIn(TEXT, str(logs.output))

    @patch.object(news, "request_draft")
    def test_no_draft_for_weak_or_malformed_responses(self, api):
        for result in [response(status="hold"), response(summary=COPY["summary"] + " This costs 900 euros."),
                       response(excerpt="A different source"), response(summary=COPY["summary"] + " See https://fake.example"),
                       response(headline=COPY["summary"]), response(summary="x" * 401),
                       {"status": "incomplete"}, {"status": "completed", "output": []},
                       {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal"}]}]},
                       {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "garbage"}]}]}]:
            with self.subTest(result=result):
                api.return_value = result
                self.assertIsNone(news.Editor("key", {STORY["url"]: TEXT}, SOURCES).draft(STORY))

    @patch.object(news, "request_draft", return_value=response())
    def test_skips_thin_evidence_and_caps_requests(self, api):
        editor = news.Editor("key", {}, SOURCES)
        self.assertIsNone(editor.draft({**STORY, "description": "Original Facebook post."}))
        self.assertIsNone(editor.draft({**STORY, "title": TEXT, "description": TEXT}))
        api.assert_not_called()
        for _ in range(20):
            editor.draft({**STORY, "description": TEXT})
        self.assertEqual(api.call_count, 15)

    @patch.object(news, "request_draft")
    def test_rate_limit_stops_other_attempts(self, api):
        api.side_effect = HTTPError(news.ENDPOINT, 429, "busy", {}, None)
        editor = news.Editor("key", {STORY["url"]: TEXT}, SOURCES)
        with self.assertLogs(level="WARNING"):
            self.assertIsNone(editor.draft(STORY))
            self.assertIsNone(editor.draft(STORY))
        api.assert_called_once()

    def test_feed_and_instagram_use_long_text_without_changing_archive(self):
        cache = {}
        story, = spbs_rss(f"""<rss version="2.0"><channel><item>
            <title>New exhibition</title><link>https://www.byzantium.ac.uk/show/</link>
            <description><![CDATA[<p>{TEXT}</p>]]></description>
            <pubDate>Sun, 20 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>""".encode(), cache)
        self.assertEqual(cache[story.url], TEXT)
        self.assertNotIn(TEXT, story.description)
        post = {"permalink": "https://www.instagram.com/p/ABC/", "timestamp": "2026-12-18T00:00:00Z",
                "caption": "New exhibition\n" + TEXT * 4}
        data = {"business_discovery": {"username": "artist", "media": {"data": [post]}}}
        picture, = parse_posts(json.dumps(data).encode(), "artist", "artist", cache)
        self.assertEqual(len(picture.description), 400)
        self.assertTrue(cache[picture.url].endswith(TEXT))
        self.assertGreater(len(cache[picture.url]), 400)

    @patch.object(news, "request_draft", return_value=response(hold_reason="none"))
    def test_caption_after_long_preamble_and_verified_instagram_handle_reach_editor(self, api):
        username = "contemporarybyzantinepainting"
        caption = "An anniversary I wanted to mark. " * 16 + TEXT
        post = {"permalink": "https://www.instagram.com/p/ABC/", "timestamp": "2026-12-31T12:00:00Z",
                "caption": caption}
        data = {"business_discovery": {"username": username, "media": {"data": [post]}}}
        evidence = {}
        picture, = parse_posts(json.dumps(data).encode(), username, "byzantine-painting", evidence)
        directory = {picture.source: {"name": "@byzantinepainting"}}
        self.assertEqual(news.Editor("key", evidence, directory).draft(vars(picture)), COPY)
        api.assert_called_once()
        facts = json.loads(api.call_args.args[1]["input"])
        self.assertEqual(facts["source"], "@" + username + " (artist Fikos)")
        self.assertEqual(facts["source_type"], "Instagram caption")
        self.assertEqual(facts["evidence"], caption)
        self.assertNotIn("original_title", facts)

    @patch.object(news, "request_draft")
    def test_social_hold_explains_what_was_read_without_echoing_model_text(self, api):
        item = {**STORY, "url": "https://www.facebook.com/example/posts/123", "title": TEXT[:40]}
        editor = news.Editor("key", {item["url"]: TEXT}, SOURCES)
        for reason in ("needs_visual", "<!channel>"):
            api.return_value = response(status="hold", hold_reason=reason)
            self.assertIsNone(editor.draft(item))
            self.assertIn(f"{len(TEXT)} characters", editor.reason)
            self.assertNotIn("channel", editor.reason)
            if reason == "needs_visual":
                self.assertIn("image or video", editor.reason)
            self.assertNotIn("original_title", json.loads(api.call_args.args[1]["input"]))
        self.assertEqual(api.call_count, 2)

    def test_collection_passes_facebook_body_to_editor_only_through_temp_file(self):
        def facebook_only(today, evidence):
            return tuple(route for route in real_routes(today, evidence) if route[0] == "byzantine-time-traveller" and route[1] == "Facebook RSS")

        real_routes = collect.routes
        xml = f"""<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
            <channel><link>https://www.facebook.com/ByzantineTimeTraveller</link><item>
            <title>New exhibition</title><link>https://m.facebook.com/ByzantineTimeTraveller/posts/1234</link>
            <description>New exhibition</description>
            <content:encoded><![CDATA[<p>{TEXT}</p><footer>Unrelated promotion</footer>]]></content:encoded>
            <pubDate>Wed, 23 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>""".encode()
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            write_json(data / "archive.json", {"items": []})
            write_json(data / "manual.json", [])
            write_json(data / "sources.json", {"byzantine-time-traveller": {"name": "Time Traveller"}})
            env = {"OPENAI_NEWS_ENABLED": "true", "NEWS_EVIDENCE_FILE": str(data / "temp.json")}
            with (patch.dict(os.environ, env, clear=True), patch("sys.argv", ["collector"]),
                  patch.multiple(collect, DATA=data, routes=facebook_only, instagram_routes=lambda *_: ()),
                  patch("collector.adapters.read_subscription", return_value=(xml, "123456789")),
                  patch.object(news, "request_draft", return_value=response()) as api):
                self.assertEqual(collect.main(), 0)
                api.assert_not_called()
                item, = read_json(data / "archive.json")["items"]
                self.assertNotIn(TEXT, json.dumps(item))
                self.assertEqual(item["url"], "https://www.facebook.com/ByzantineTimeTraveller/posts/1234")
                os.environ["OPENAI_API_KEY"] = "test"
                self.assertEqual(news.configured_editor().draft(item), COPY)
                self.assertEqual(json.loads(api.call_args.args[1]["input"])["evidence"], TEXT)

    def test_website_is_filtered_and_other_hosts_never_fetched(self):
        fetcher = Mock()
        fetcher.get.return_value = f"<main><nav>Menu</nav><p>{TEXT}</p><script>noise</script></main>".encode()
        self.assertEqual(news.source_text(STORY, {}, fetcher), "")
        fetcher.get.assert_not_called()
        web = {**STORY, "url": "https://www.byzantium.ac.uk/story/"}
        self.assertEqual(news.source_text(web, {}, fetcher), TEXT)
        fetcher.get.assert_called_once_with(web["url"])
        self.assertFalse(news.article_text(b"<title>Just a moment</title><main>" + b"!" * 150 + b"</main>"))
        self.assertFalse(news.article_text(fetcher.get.return_value, episode=True))


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = Path(directory.name)
        self.edits = data / "news-copy.json"
        self.archive = data / "archive.json"
        self.queue = data / "slack-review.json"
        write_json(self.queue, {})
        write_json(self.archive, {"items": [STORY]})
        write_json(data / "sources.json", SOURCES)
        write_json(data / "manual.json", [])
        self.enterContext(patch.multiple(review, DATA=data, QUEUE=self.queue, ARCHIVE=self.archive))
        self.enterContext(patch.object(review.time, "sleep"))
        self.enterContext(patch.object(review.subprocess, "check_output", return_value=b'{"items": []}'))
        self.enterContext(patch.dict(os.environ, {"SLACK_BOT_TOKEN": "fake", "SLACK_EDITOR_USER_ID": "editor",
                                                  "SLACK_CHANNEL_ID": "channel"}))
        self.slack = review.Slack()
        self.slack.editor_posts = Mock(return_value=[])
        self.slack.request = Mock(return_value={"ts": "2.0"})
        self.editor = news.Editor("test", {STORY["url"]: TEXT}, SOURCES)
        self.enterContext(patch.object(review, "configured_editor", return_value=self.editor))
        self.api = self.enterContext(patch.object(news, "request_draft", return_value=response()))

    def send(self):
        review.review(self.slack)
        review.notify(self.slack, receipt=True)
        return self.slack.request.call_args.args[1]

    def vote(self, blocks, vote="white_check_mark", user="editor"):
        self.slack.request.return_value = {"message": {
            "blocks": blocks, "reactions": [{"name": vote, "users": [user]}]}}
        review.review(self.slack)

    def test_fresh_posts_and_oldest_waits_share_the_same_budget(self):
        queued = {}

        def add(key, added, published=None):
            item = {**STORY, "id": key, "url": f"https://example.org/{key}", "description": TEXT,
                    "first_seen": added, "published": published, "event": "2027-02-01"}
            queued[key] = {"item": item, "state": "pending"}

        add("import", "2026-12-27", "2026-12-01")
        for day in range(20, 25):
            add(f"old{day}", f"2026-12-{day}")
        for i in range(13):
            add(f"fresh{i}", "2026-12-27", "2026-12-26")
        write_json(self.queue, queued)
        review.notify(self.slack, receipt=True)
        sent = self.slack.request.call_args_list
        self.assertIn("4 more queued", sent[0].args[1]["text"])
        self.assertIn("Published 2026-12-26 · Added 2026-12-27", sent[1].args[1]["text"])
        self.assertIn("Added 2026-12-20", sent[5].args[1]["text"])
        self.assertNotIn("Published", sent[5].args[1]["text"])
        self.assertEqual(self.api.call_count, 15)
        remaining = {key for key, row in read_json(self.queue).items() if not row.get("message")}
        self.assertEqual(remaining, {"import", "old23", "old24", "fresh12"})

    def test_backlog_warns_once_across_collections_and_resets_after_clearance(self):
        def enqueue(prefix):
            queue = read_json(self.queue)
            for i in range(4):
                key = f"{prefix}{i}"
                queue[key] = {"item": {**STORY, "id": key}, "state": "pending"}
            write_json(self.queue, queue)

        def collect():
            self.editor.remaining = 1
            review.notify(self.slack, receipt=True)

        def warnings():
            return [call.args[1]["text"] for call in self.slack.request.call_args_list
                    if "Review backlog" in call.args[1]["text"]]

        enqueue("first")
        collect()
        review.notify(self.slack, receipt=False, decisions_only=True)
        self.assertFalse(warnings())
        collect()
        self.assertIn("2 still waiting for Slack", warnings()[0])
        collect()
        collect()
        self.assertEqual(len(warnings()), 1)
        self.assertEqual(self.api.call_count, 4)
        # All four are still pending in Slack. They do not constitute a backlog.
        enqueue("second")
        collect()
        self.assertEqual(len(warnings()), 1)
        collect()
        self.assertEqual(len(warnings()), 2)

    def test_timeout_preserves_waiting_links_and_original_dates(self):
        item = {**STORY, "published": "2026-12-12"}
        write_json(self.queue, {"story": {"item": item, "state": "pending"}})
        self.editor.deadline = 0
        with self.assertLogs(level="WARNING"):
            review.notify(self.slack, receipt=True)
        self.slack.request.assert_not_called()
        self.api.assert_not_called()
        self.assertNotIn("message", read_json(self.queue)["story"])
        with patch.object(review, "configured_editor", return_value=None):
            review.notify(self.slack, receipt=True)
        link = self.slack.request.call_args.args[1]["text"]
        self.assertIn("Published 2026-12-12 · Added 2026-12-17", link)

    def test_bluesky_caption_gets_a_draft_and_requires_approval(self):
        url = "https://bsky.app/profile/spbsuk.bsky.social/post/abc"
        item = {**STORY, "url": url, "description": "Original Bluesky post."}
        write_json(self.archive, {"items": [item]})
        self.editor.evidence[url] = TEXT
        sent = self.send()
        self.assertIn("Bluesky", sent["text"])
        self.assertIn(url, sent["text"])
        self.assertEqual(json.loads(self.api.call_args.args[1]["input"])["evidence"], TEXT)
        self.assertEqual(read_json(self.archive)["items"], [])
        self.vote(sent["blocks"])
        self.assertEqual(read_json(self.edits), {"story": COPY})
        self.assertEqual(read_json(self.archive)["items"], [item])

    def test_only_exact_approved_copy_reaches_site(self):
        sent = self.send()
        self.assertIn(STORY["url"], sent["text"])
        self.assertEqual(sent["blocks"][0]["text"]["text"], COPY["headline"])
        self.assertEqual(sent["blocks"][1]["text"]["text"], COPY["summary"])
        self.assertNotIn(COPY["headline"], self.queue.read_text())
        self.assertFalse(self.edits.exists())
        review.notify(self.slack, receipt=False)
        self.api.assert_called_once()
        self.assertEqual(self.slack.request.call_count, 2)
        self.vote(sent["blocks"], user="reader")
        self.vote([])
        changed = json.loads(json.dumps(sent["blocks"]))
        changed[0]["text"]["text"] = "Different title"
        self.vote(changed)
        self.assertFalse(self.edits.exists())
        self.assertEqual(read_json(self.archive)["items"], [])
        sent["blocks"][0]["text"]["text"] = COPY["headline"].replace("&", "&amp;")
        self.vote(sent["blocks"])
        self.assertEqual(read_json(self.edits), {"story": COPY})
        self.assertEqual(read_json(self.archive)["items"], [STORY])

    def test_declined_draft_never_publishes(self):
        self.vote(self.send()["blocks"], vote="x")
        self.assertEqual(read_json(self.queue)["story"]["state"], "rejected")
        self.assertEqual(read_json(self.archive)["items"], [])
        self.assertFalse(self.edits.exists())

    def test_existing_edit_wins_over_pending_draft(self):
        sent = self.send()
        manual = {"story": {"headline": "Edited by hand"}}
        write_json(self.edits, manual)
        self.vote(sent["blocks"])
        self.assertEqual(read_json(self.edits), {"story": {**COPY, "headline": "Edited by hand"}})

    def test_no_backfill_or_bill_for_prior_review_and_older_items(self):
        write_json(self.queue, {
            "old": {"state": "pending", "message": "1.0", "item": {**STORY, "id": "old"}},
            "prior": {"state": "pending", "item": {**STORY, "id": "prior", "published": "2026-11-30"}},
        })
        review.notify(self.slack, receipt=False)
        self.api.assert_not_called()
        self.assertEqual(read_json(self.queue)["old"]["message"], "1.0")

    def test_timeout_does_not_let_an_unedited_link_through(self):
        self.api.side_effect = TimeoutError
        sent = self.send()
        self.assertNotIn("blocks", sent)
        self.assertIn("Needs editing", sent["text"])
        self.assertIn("Edit story", sent["text"])
        self.vote([])
        self.assertEqual(read_json(self.archive)["items"], [])
        self.assertEqual(read_json(self.queue)["story"]["state"], "pending")
        self.assertFalse(self.edits.exists())

    def test_manual_episode_uses_public_notes_and_separate_approval(self):
        url = "https://open.spotify.com/episode/6RUHrBGZRc5RVDskySwXas"
        episode = {**STORY, "url": url + "?si=tracking", "title": "private label", "source": "editorial"}
        record = {"state": "approved", "submitted": True, "message": "1.0", "thread": "1.0", "item": episode}
        write_json(self.queue, {"story": record})
        write_json(self.archive, {"items": [episode]})
        self.editor.fetcher = Mock()
        self.editor.fetcher.get.return_value = (
            f'<meta name="description" content="This episode explores Byzantine manuscripts. {TEXT}">'
            '<meta property="og:description" content="Show · Episode">').encode()
        review.notify(self.slack, receipt=False)
        self.editor.fetcher.get.assert_called_once_with(url)
        body = self.api.call_args.args[1]["input"]
        self.assertNotIn("private label", body)
        self.assertNotIn("tracking", body)
        self.assertEqual(json.loads(body)["category"], "podcast")
        self.assertFalse(self.edits.exists())
        sent = self.slack.request.call_args.args[1]
        self.assertEqual(sent["thread_ts"], "1.0")
        self.vote(sent["blocks"])
        self.assertEqual(read_json(self.edits), {"story": COPY})
        self.assertEqual(read_json(self.archive)["items"], [episode])
        self.assertNotIn("edit_message", read_json(self.queue)["story"])


class CalendarReviewTests(unittest.TestCase):
    def setUp(self):
        ApprovalTests.setUp(self)
        self.quote = "Abstract deadline 10 January 2027 for the Athens conference."
        self.editor.evidence[STORY["url"]] = TEXT + " " + self.quote + " The conference will be held 15–16 April 2027."
        self.row = dict(label="Abstract deadline", title="Athens & Byzantium", start="2027-01-10",
                        end="2027-01-10", location="", quote=self.quote)
        self.event = dict(self.row, label="Conference", start="2027-04-15", end="2027-04-16",
                          quote="The conference will be held 15–16 April 2027.")
        self.api.return_value = response(dates=[self.row, self.event])
        # These fixtures remain future-dated regardless of when CI runs.
        from datetime import datetime
        mocked = self.enterContext(patch.object(news, "datetime"))
        mocked.now.return_value = datetime(2026, 12, 22)

    send = ApprovalTests.send
    vote = ApprovalTests.vote

    def test_calendar_is_approved_with_news_only_after_review(self):
        sent = self.send()
        self.assertIn("2027-04-15 to 2027-04-16", sent["text"])
        self.assertNotIn("Athens", self.queue.read_text())
        self.vote(sent["blocks"])
        dates = read_json(self.queue)["story"]["calendar"]
        self.assertEqual(len(dates), 2)
        self.assertNotIn("quote", dates[0])
        self.assertEqual(read_json(self.edits), {"story": COPY})

    def test_news_only_and_changed_dates(self):
        sent = self.send()
        blocks = json.loads(json.dumps(sent["blocks"]))
        blocks[2]["text"]["text"] = blocks[2]["text"]["text"].replace("2027", "2030")
        self.vote(blocks)
        self.assertEqual(read_json(self.queue)["story"]["state"], "pending")
        self.vote(sent["blocks"], vote="newspaper")
        self.assertNotIn("calendar", read_json(self.queue)["story"])
        self.assertEqual(read_json(self.edits), {"story": COPY})

    def test_confirmed_lecture_and_registration_are_reviewed_together(self):
        item = dict(STORY, event="2027-03-24", title="From Lararium to Liturgy")
        write_json(self.archive, {"items": [item]})
        self.editor.evidence[item["url"]] = (
            TEXT + " On 24 March 2027, a visiting scholar will discuss family rituals. "
            "Registration for the lecture opens on 24 February 2027.")
        self.api.return_value = response(dates=[])
        sent = self.send()
        self.assertIn("2027-02-24 · Registration opens", sent["text"])
        self.assertIn("2027-03-24 · Lecture", sent["text"])
        self.assertNotIn("deadline", sent["text"])
        self.vote(sent["blocks"])
        dates = read_json(self.queue)["story"]["calendar"]
        self.assertEqual([(r["label"], r["start"]) for r in dates],
                         [("Registration opens", "2027-02-24"), ("Lecture", "2027-03-24")])

    def test_lecture_can_use_a_dated_speaker_sentence_or_a_listing(self):
        facts = dict(today_sofia="2026-12-24", original_title="Entangled Visions",
                     category="lecture", event_or_deadline="2027-02-26")
        for text in (
            "On 26 February 2027, a visiting scholar will speak on Zoom about medieval Georgia. "
            "The centre lists 29 January 2027 as the opening of registration.",
            "Date: Feb 26, 2027 Time: 12:00 PM Location: Zoom. This lecture explores painting. "
            "REGISTRATION OPENS JANUARY 29, 2027",
        ):
            result = news.news_dates.suggestions({}, dict(facts, evidence=text))
            self.assertEqual([(r["label"], r["start"], r["location"]) for r in result["dates"]],
                             [("Registration opens", "2027-01-29", "Zoom"),
                              ("Lecture", "2027-02-26", "Zoom")])

    def test_opening_is_never_an_application_deadline_and_real_deadlines_survive(self):
        opening = "Registration opens on 24 February 2027."
        closing = "Registration deadline 20 March 2027."
        lecture = "On 24 March 2027, a visiting scholar will speak about family life."
        facts = dict(today_sofia="2026-12-24", original_title="Family rituals", category="lecture",
                     event_or_deadline="2027-03-24", evidence=" ".join([opening, closing, lecture]))
        def entry(label, day, quote):
            return dict(self.event, label=label, start=day, end=day, quote=quote)
        rows = [entry("Registration opens", "2027-02-24", opening),
                entry("Registration deadline", "2027-03-20", closing),
                entry("Lecture", "2027-03-24", lecture)]
        rows[0]["title"] = "Sign-up for Athens"
        result = news.news_dates.suggestions({"dates": rows}, facts)
        self.assertEqual(result["dates"][0]["title"], rows[2]["title"])
        self.assertEqual([r["label"] for r in result["dates"]], [r["label"] for r in rows])
        self.assertNotIn("check_dates", result)
        for label in ("Application deadline", "Registration deadline", "Lecture"):
            result = news.news_dates.suggestions({"dates": [dict(rows[0], label=label)]}, facts)
            self.assertTrue(result["check_dates"])
            self.assertEqual([r["label"] for r in result["dates"]], ["Registration opens", "Lecture"])

    def test_no_invented_or_stale_lecture_dates(self):
        text = "On 24 March 2027, a visiting scholar will discuss family rituals."
        facts = dict(today_sofia="2026-12-24", original_title="Family rituals", category="lecture",
                     event_or_deadline="2027-03-24", evidence=text)
        for change in ({"event_or_deadline": "2027-02-24"}, {"event_or_deadline": None},
                       {"today_sofia": "2027-04-01"}, {"original_title": "Private | meeting ID"},
                       {"evidence": "Registration opens on 24 March 2027."},
                       {"evidence": text + " This talk has been postponed."},
                       {"evidence": "On 24 March 2027 a report was published."}):
            self.assertNotIn("dates", news.news_dates.suggestions({}, facts | change))
        for addition in ("Registration opens on 10 December 2026.", "Registration opens in February.",
                         "Registration opens March 28, 2027.", "Registration opens Feb 30, 2027."):
            result = news.news_dates.suggestions({}, dict(facts, evidence=text + " " + addition))
            self.assertEqual([r["label"] for r in result["dates"]], ["Lecture"])

    def test_unsupported_date_cannot_publish(self):
        self.api.return_value = response(dates=[dict(self.row, start="2027-01-11", end="2027-01-11")])
        sent = self.send()
        self.assertIn("Unconfirmed", sent["text"])
        self.vote(sent["blocks"])
        self.assertNotIn("calendar", read_json(self.queue)["story"])

    def test_request_edit_is_a_single_reply_not_a_new_story(self):
        write_json(self.queue, {"story": {"state": "approved", "message": "1.1", "thread": "1.0",
                                          "item": STORY, "receipt_sent": True, "request_edit": True}})
        review.notify(self.slack, receipt=False)
        review.notify(self.slack, receipt=False)
        self.assertEqual(self.slack.request.call_count, 1)
        self.assertFalse(self.edits.exists())
        self.vote(self.slack.request.call_args.args[1]["blocks"])
        self.assertEqual(read_json(self.edits), {"story": COPY})
        self.assertEqual(len(read_json(self.archive)["items"]), 1)


    def test_excerpt_normalises_typography_but_not_words_or_numeric_facts(self):
        match = news.news_dates.evidence_match
        self.assertTrue(match("A ‘Byzantine’ workshop, 15–16 April", "A Byzantine workshop 15 - 16 April"))
        self.assertFalse(match("Fee 1500", "Fee 15.00"))
        self.assertFalse(match("15–16 April", "15–17 April"))
        self.assertFalse(match("Registration required", "Registration is not required"))


    def test_caption_recovery_keeps_one_vote_target_and_only_sends_public_facts(self):
        record = {"state": "pending", "message": "1.1", "thread": "1.0", "item": STORY,
                  "request_edit": True, "reference": {"url": "https://example.org/catalogue",
                                                      "facts": "Verified public catalogue details."}}
        write_json(self.queue, {"story": record})
        review.notify(self.slack, receipt=False)
        self.assertIn("Verified public catalogue details", self.api.call_args.args[1]["input"])
        self.assertNotIn("https://example.org/catalogue", self.api.call_args.args[1]["input"])
        self.assertIn("Supporting source", self.slack.request.call_args.args[1]["text"])
        self.assertEqual(read_json(self.queue)["story"]["message"], "2.0")
        self.assertNotIn("edit_message", read_json(self.queue)["story"])
        self.vote(self.slack.request.call_args.args[1]["blocks"])
        self.assertEqual(read_json(self.edits), {"story": COPY})

    def test_separate_rounds_with_shared_heading(self):
        quote = ("Application deadlines: 10 January 2027 for Spring Semester 2027 "
                 "(1 February-31 May 2027) 3 May 2027 for Summer 2027 (1 June-31 August 2027)")
        self.editor.evidence[STORY["url"]] = TEXT + " " + quote
        self.api.return_value = response(dates=[
            dict(self.row, quote=quote, label="Application deadline", title="Athens, spring"),
            dict(self.row, quote=quote, label="Application deadline", title="Athens, summer",
                 start="2027-05-03", end="2027-05-03")])
        self.vote(self.send()["blocks"])
        dates = read_json(self.queue)["story"]["calendar"]
        self.assertEqual([r["start"] for r in dates], ["2027-01-10", "2027-05-03"])

    def test_explicit_following_deadline_can_share_the_first_heading(self):
        quote = ("Application deadlines: 10 January 2027 for Spring Semester 2027 "
                 "(1 February-31 May 2027) 3 May 2027 for Summer 2027 (1 June-31 August 2027)")
        self.editor.evidence[STORY["url"]] = TEXT + " " + quote
        self.api.return_value = response(dates=[dict(self.row, quote="Application deadlines: 10 January 2027",
                                                    label="Application deadline")])
        self.vote(self.send()["blocks"])
        dates = read_json(self.queue)["story"]["calendar"]
        self.assertEqual([r["start"] for r in dates], ["2027-01-10", "2027-05-03"])
        self.assertIn("summer", dates[-1]["title"])

    def test_unrelated_dates_never_inherit_deadline_heading(self):
        quote = ("Application deadlines: 10 January 2027 for Spring Semester 2027. "
                 "The programme runs from 3 May 2027 for Summer 2027.")
        self.editor.evidence[STORY["url"]] = TEXT + " " + quote
        self.api.return_value = response(dates=[dict(self.row, quote="Application deadlines: 10 January 2027",
                                                    label="Application deadline")])
        self.vote(self.send()["blocks"])
        dates = read_json(self.queue)["story"]["calendar"]
        self.assertEqual([r["start"] for r in dates], ["2027-01-10"])
