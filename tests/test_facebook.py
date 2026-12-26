import json
import os
import unittest
from datetime import date
from unittest.mock import patch
from urllib.error import HTTPError
from xml.sax.saxutils import escape

from collector.__main__ import collect_channel
from collector.adapters import FACEBOOK_FEEDS, routes
from collector.archive import DATA, merge, read_json
from collector.fetchrss import read_subscription
from collector.transport import CollectionError, NoRedirect


FEED = "https://fetchrss.com/feed/testSubscription12345678.rss"
PAGE = "123456789012"
ISTANBUL = "hidden-face-of-istanbul"


def item(path, day="Wed, 23 Dec 2026 10:00:00 GMT", host="www.facebook.com"):
    return f"""<item><title>Photos from Example's post</title>
        <description><![CDATA[<p>A lecture about the Pantokrator Monastery.</p>
        <span>(Feed generated with <a href="https://fetchrss.com/feedLink?w=test">FetchRSS</a>)</span>]]></description>
        <link>https://{host}{escape(path)}</link><pubDate>{day}</pubDate></item>"""


class FacebookTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {}
        self.sources = read_json(DATA / "sources.json")
        self.channels = {source: (channel, fetch, parse)
                         for source, channel, fetch, parse in routes(date(2026, 12, 23), self.evidence)
                         if channel == "Facebook RSS"}

    def collect(self, source, *posts, origin=None):
        channel, _, parse = self.channels[source]
        origin = origin or dict(FACEBOOK_FEEDS)[source]
        link = f"<link>https://www.facebook.com/{origin}/</link>"
        body = '<rss version="2.0"><channel>' + link + "".join(posts) + '</channel></rss>'
        return collect_channel(None, channel, lambda: (body.encode(), PAGE), parse)

    def test_only_sources_without_a_bluesky_match(self):
        self.assertEqual(set(self.channels), {
            "byzantine-time-traveller", "history-of-byzantium", ISTANBUL,
        })
        self.assertTrue(self.channels.keys() <= self.sources.keys())

    def test_feed_aliases_make_one_story_with_caption_and_source_credit(self):
        posts = self.collect("byzantine-time-traveller", item(f"/{PAGE}/posts/321?fbclid=xx"),
                             item("/ByzantineTimeTraveller/posts/321/", host="m.facebook.com"),
                             item(f"/permalink.php?id={PAGE}&story_fbid=321"))
        self.assertEqual(len(posts), 3)
        story, = merge([], posts, self.sources, "2026-12-23")
        self.assertEqual(story["url"], "https://www.facebook.com/ByzantineTimeTraveller/posts/321")
        self.assertEqual(story["category"], "announcement")
        self.assertEqual(story["title"], "A lecture about the Pantokrator Monastery.")
        self.assertEqual(self.evidence, {story["url"]: story["title"]})
        self.assertEqual(merge([story], posts, self.sources, "2026-12-24"), [story])

    def test_quiet_page_is_healthy_but_does_not_repeat_old_slack_decisions(self):
        old = item(f"/{PAGE}/posts/123", "Tue, 22 Dec 2026 16:19:59 GMT")
        for source in self.channels.keys() - {ISTANBUL}:
            self.assertEqual(self.collect(source, old), [])
        self.assertEqual(self.evidence, {})
        post, = self.collect("byzantine-time-traveller", old, item("/ByzantineTimeTraveller/posts/pfbidABC"))
        self.assertTrue(post.url.endswith("/posts/pfbidABC"))

    def test_initial_istanbul_selection_starts_in_december(self):
        post, = self.collect(ISTANBUL, item(f"/{PAGE}/posts/1", "Fri, 13 Nov 2026 11:00:00 GMT"),
                             item(f"/{PAGE}/posts/2", "Sun, 20 Dec 2026 15:33:00 GMT"))
        self.assertEqual(post.published, "2026-12-20")
        self.assertEqual(post.source, ISTANBUL)

    def test_empty_wrong_or_malformed_feeds_raise_instead_of_appearing_quiet(self):
        with self.assertRaises(CollectionError):
            self.collect(ISTANBUL, item(f"/{PAGE}/posts/321"), origin="otherpage")
        for bad in ["", item("/999999/posts/2"), item(f"/{PAGE}/posts/5", host="other.test"),
                    item("/permalink.php?id=999999&story_fbid=2"), item(f"/{PAGE}/posts/1", "no date"),
                    item(f"/story.php?id={PAGE}&story_fbid=1&story_fbid=2")]:
            with self.subTest(bad=bad), self.assertRaises(CollectionError):
                self.collect(ISTANBUL, bad)
        self.assertEqual(self.evidence, {})

    @patch("collector.fetchrss.build_opener")
    def test_feed_urls_are_validated_and_not_disclosed_on_error(self, opener):
        with patch.dict(os.environ, {}, clear=True):
            for url in ["", FEED.replace("https:", "http:"), FEED + "?next=1",
                        FEED.replace("fetchrss.com", "fetchrss.com.other.test")]:
                os.environ["FETCHRSS_FEEDS"] = json.dumps({"byzantine-time-traveller": {"url": url, "page_id": PAGE}})
                with self.assertRaises(CollectionError):
                    read_subscription("byzantine-time-traveller")
            opener.assert_not_called()
            os.environ["FETCHRSS_FEEDS"] = json.dumps({"byzantine-time-traveller": {"url": FEED, "page_id": PAGE}})
            opener.return_value.open.side_effect = HTTPError(FEED, 302, FEED, {}, None)
            with self.assertRaisesRegex(CollectionError, "HTTP 302") as failure:
                read_subscription("byzantine-time-traveller")
            self.assertIsInstance(opener.call_args.args[0], NoRedirect)
            self.assertNotIn(FEED, str(failure.exception))
