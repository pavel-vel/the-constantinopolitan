import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from collector import __main__ as cli
from collector.adapters import bluesky, podcast_rss, spbs_rss, srsb_events
from collector.archive import Entry, canonical, merge, write_json
from collector.transport import CollectionError, Fetcher


FIXTURES = Path(__file__).with_name("fixtures")
SOURCES = {"spbs": {}, "srsb": {}}
TODAY = "2026-12-11"
ARTICLE = Entry("spbs", "Byzantine manuscripts", "lecture",
                "https://www.byzantium.ac.uk/lecture/?utm_source=rss",
                "Talk on manuscript transmission.", "2026-10-10")


class AdapterTests(unittest.TestCase):
    def test_podcast_uses_publisher_episode_links_and_feed_dates(self):
        found = list(podcast_rss((FIXTURES / "podcast.xml").read_bytes()))
        self.assertEqual(len(found), 1)
        episode = found[0]
        self.assertEqual((episode.category, episode.published), ("podcast", "2026-10-10"))
        self.assertEqual(episode.url, "https://byzantiumandfriends.podbean.com/e/a-conversation-about-manuscripts/")
        self.assertEqual(episode.description, "Anthony Kaldellis in conversation with Example Guest. 60 min.")

    def test_feed_uses_dates_and_classifies_calls_before_conferences(self):
        found = list(spbs_rss((FIXTURES / "spbs.xml").read_bytes()))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].category, found[0].published), ("call", "2026-10-10"))
        self.assertIn("Manuscripts", found[0].description)
        self.assertNotIn("publisher’s extended prose", found[0].description)

    def test_srsb_matches_subject_with_speaker_date_and_details(self):
        conference, lecture = srsb_events((FIXTURES / "srsb.html").read_bytes())
        self.assertEqual((conference.category, conference.event), ("conference", "2026-11-27"))
        self.assertEqual(conference.url, "https://srsb.ro/conference-programme.pdf")
        self.assertEqual((lecture.title, lecture.event), ("Tradiția manuscrisă", "2026-12-15"))
        self.assertEqual(lecture.url, "https://srsb.ro/lecture.pdf")
        self.assertIn("Ioana Exemplu on Zoom", lecture.description)

    def test_bluesky_ignores_reposts_and_prefers_organizer_url(self):
        actor = "spbsuk.bsky.social"
        post = {"author": {"handle": actor}, "uri": "at://did:plc:test/app.bsky.feed.post/123",
                "record": {"text": "Lecture on manuscripts", "createdAt": "2026-03-10T12:00:00Z",
                           "embed": {"external": {"uri": "https://www.byzantium.ac.uk/lecture/"}}}}
        payload = {"feed": [{"post": post, "reason": {"$type": "repost"}}, {"post": post}]}
        found = list(bluesky(json.dumps(payload), actor, "spbs"))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].category, found[0].url),
                         ("lecture", "https://www.byzantium.ac.uk/lecture/"))


    def test_jaharis_uses_bluesky_only_for_first_party_links(self):
        from collector.adapters import routes, JAHARIS_ACTOR
        from datetime import date
        evidence = {}
        route, = (r for r in routes(date.today(), evidence) if r[0] == "mary-jaharis-center" and "public.api.bsky.app" in str(r[2]))
        self.assertEqual(route[0], "mary-jaharis-center")
        url = "https://maryjahariscenter.org/blog/example"
        def post(link, actor=JAHARIS_ACTOR):
            return {"post": {"author": {"handle": actor}, "uri": "at://example/post/1",
                             "record": {"text": "The original public caption", "createdAt": "2026-12-17T12:00:00Z",
                                        "facets": [{"features": [{"uri": link}]}]}}}
        feed = [post(url + "?utm_source=bluesky"), post(url, "other.test"),
                post(url.replace(".org", ".org.example")), post(url.replace("blog", "admin")),
                {**post(url), "reason": {"type": "repost"}}]
        item, = route[3](json.dumps({"feed": feed}))
        self.assertEqual(item.url, url)
        self.assertEqual(evidence, {url: "The original public caption"})

    def test_jaharis_collects_center_links_and_skips_unrelated_domains(self):
        actor = "mjcbac.bsky.social"
        def post(url):
            return {"post": {"author": {"handle": actor}, "uri": "at://did:plc:test/app.bsky.feed.post/a",
                             "record": {"text": "Call for contributors: Medieval essays",
                                        "createdAt": "2026-12-10T12:00:00Z",
                                        "embed": {"external": {"uri": url, "title": "Medieval essays | Mary Jaharis Center"}}}}}
        official = "https://maryjahariscenter.org/blog/medieval-essays"
        body = json.dumps({"feed": [post("https://example.com/blog/medieval-essays"), post(official)]})
        item, = bluesky(body, actor, "mary-jaharis-center")
        self.assertEqual((item.title, item.category, item.url), ("Medieval essays", "call", official))

    def test_legacy_collects_original_posts_with_their_own_permalink(self):
        actor = "thebyzantinelegacy.bsky.social"
        post = {"author": {"handle": actor}, "uri": "at://did:plc:test/app.bsky.feed.post/a",
                "record": {"text": "The Golden Gate in Constantinople. Further context.",
                           "createdAt": "2026-12-11T12:00:00Z"}}
        body = json.dumps({"feed": [{"post": post, "reason": {"$type": "repost"}}, {"post": post}]})
        item, = bluesky(body, actor, "byzantine-legacy")
        self.assertEqual(item.title, "The Golden Gate in Constantinople.")
        self.assertEqual(item.url, f"https://bsky.app/profile/{actor}/post/a")


class ArchiveTests(unittest.TestCase):
    def test_duplicate_urls_across_channels_use_first_record_and_preserve_archive(self):
        social = Entry("spbs", "BYZANTINE MANUSCRIPTS!", "lecture",
                       "https://byzantium.ac.uk/lecture/", "Social card.", "2026-10-10")
        stored = merge([], [ARTICLE, social], SOURCES, TODAY)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["description"], ARTICLE.description)
        self.assertEqual(stored[0]["url"], "https://www.byzantium.ac.uk/lecture/")
        self.assertEqual(merge(stored, [], SOURCES, "2026-12-12"), stored)
        self.assertEqual(merge(stored, [ARTICLE, social], SOURCES, "2026-12-12"), stored)

    def test_dated_title_joins_social_link_to_original_without_collapsing_recurring_events(self):
        social = Entry("spbs", "Byzantine manuscripts!", "lecture",
                       "https://bsky.app/profile/example/post/1", "Social card.", "2026-10-10")
        later = Entry("spbs", ARTICLE.title, "lecture", "https://www.byzantium.ac.uk/lecture-2/",
                      ARTICLE.description, "2027-10-10")
        stored = merge([], [social], SOURCES, TODAY)
        merged = merge(stored, [ARTICLE, later], SOURCES, "2026-12-12")
        self.assertEqual(len(merged), 2)
        original = next(row for row in merged if row["id"] == stored[0]["id"])
        self.assertEqual(original["url"], "https://www.byzantium.ac.uk/lecture/")

    def test_rejects_an_unsafe_url_and_an_impossible_date(self):
        with self.assertRaises(ValueError):
            canonical("javascript:alert(1)")
        with self.assertRaises(ValueError):
            Entry("spbs", "Lecture", "lecture", ARTICLE.url, "Lecture", "2026-02-31").clean(SOURCES)

    def test_all_channel_failure_leaves_archive_intact(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            write_json(data / "sources.json", SOURCES)
            write_json(data / "manual.json", [])
            original = {"items": merge([], [ARTICLE], SOURCES, TODAY)}
            write_json(data / "archive.json", original)
            with patch.object(cli, "DATA", data), patch.object(cli, "Fetcher") as fetcher, patch("sys.argv", ["collector"]):
                fetcher.return_value.get.side_effect = CollectionError("offline")
                with self.assertLogs(level="WARNING"):
                    self.assertEqual(cli.main(), 1)
            self.assertEqual(json.loads((data / "archive.json").read_text(encoding="utf-8")), original)


class CrawlTests(unittest.TestCase):
    def test_robots_wildcard_blocks_query_paths_before_request(self):
        fetcher = Fetcher()
        with patch.object(fetcher, "opener") as opener:
            response = opener.open.return_value.__enter__.return_value
            response.headers.get_content_type.return_value = "text/plain"
            response.read.return_value = b"User-agent: *\nDisallow: /*?\n"
            with self.assertRaisesRegex(CollectionError, "robots.txt disallows"):
                fetcher.get("https://aiebnet.gr/?internal=1")
            self.assertEqual(opener.open.call_count, 1)

    def test_robots_server_failure_blocks_collection(self):
        fetcher = Fetcher()
        with patch.object(fetcher, "opener") as opener:
            opener.open.side_effect = HTTPError("https://aiebnet.gr/robots.txt", 503, "", {}, None)
            with self.assertRaisesRegex(CollectionError, "HTTP 503"):
                fetcher.get("https://aiebnet.gr/")
            self.assertEqual(opener.open.call_count, 1)
