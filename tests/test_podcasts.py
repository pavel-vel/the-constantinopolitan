from dataclasses import asdict
from datetime import date
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from collector.__main__ import collect_channel
from collector.adapters import routes
from collector.archive import merge
from collector.news_editor import payload, source_text
from collector.transport import CollectionError

DAY = date(2026, 12, 23)
FRIENDS = "byzantium-and-friends"
HISTORY = "history-of-byzantium"
ACAST = "https://shows.acast.com/thehistoryofbyzantium/episodes/"
NOTES = ("Robin Pierson discusses the fortifications of Constantinople and explains "
         "how the engineers designed its outer wall.")


def feed(link=ACAST + "example", when="Fri, 18 Dec 2026 10:00:00 GMT"):
    return f"""<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>
    <title>The History of Byzantium</title><item><title>New episode</title><link>{link}</link>
    <pubDate>{when}</pubDate><itunes:duration>1:02:12</itunes:duration>
    <description><![CDATA[<p>{NOTES}</p><hr/><p>Hosted on Acast. See acast.com/privacy for more information.</p>]]></description>
    <enclosure url="https://example.org/audio.mp3" type="audio/mpeg" length="9999"/>
    </item></channel></rss>""".encode()


class ScheduledPodcastTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {}
        self.channels = {source: (label, url, parse) for source, label, url, parse in routes(DAY, self.evidence)
                         if label == "Podcast RSS"}
        self.assertEqual(set(self.channels), {FRIENDS, HISTORY})

    def collect(self, source, body):
        fetcher = Mock()
        fetcher.get.return_value = body
        entries = collect_channel(fetcher, *self.channels[source])
        fetcher.get.assert_called_once_with(self.channels[source][1])
        return entries

    def test_acast_supplies_editorial_evidence_without_audio_or_spotify(self):
        entry, = self.collect(HISTORY, feed())
        self.assertEqual((entry.source, entry.category, entry.published), (HISTORY, "podcast", "2026-12-18"))
        self.assertEqual(entry.description, "Hosted by Robin Pierson. 62 min.")
        self.assertEqual(entry.url, ACAST + "example")
        item = asdict(entry)
        fetcher = Mock()
        body = source_text(item, self.evidence, fetcher)
        fetcher.get.assert_not_called()
        facts = json.loads(payload(item, "The History of Byzantium", body)["input"])
        self.assertIn("Host: Robin Pierson", facts["evidence"])
        self.assertIn(NOTES, facts["evidence"])
        self.assertNotIn("acast.com", facts["evidence"])
        self.assertEqual(facts["original_title"], entry.title)
        self.assertEqual(facts["category"], "podcast")

    def test_podbean_uses_longer_show_notes_and_repeated_runs_do_not_duplicate(self):
        fixture = Path(__file__).with_name("fixtures") / "podcast.xml"
        body = fixture.read_text().replace("10 Oct", "19 Dec").replace(
            "<channel>", '<channel xmlns:content="http://purl.org/rss/1.0/modules/content/">').replace(
            "<pubDate>", f"<content:encoded><![CDATA[<p>{NOTES}</p>]]></content:encoded><pubDate>")
        episode, = self.collect(FRIENDS, body.encode())
        self.assertEqual(self.evidence, {episode.url: NOTES})
        self.assertIn("podbean.com/e/", episode.url)
        once = merge([], [episode], {FRIENDS: {}}, DAY.isoformat())
        self.assertEqual(merge(once, [episode], {FRIENDS: {}}, "2026-12-24"), once)

    def test_old_or_future_episodes_do_not_create_a_backlog_or_false_alarm(self):
        for when in ["Tue, 23 Jun 2026 16:18:46 GMT", "Thu, 24 Dec 2026 12:00:00 GMT"]:
            self.assertEqual(self.collect(HISTORY, feed(when=when)), [])
        self.assertEqual(self.evidence, {})

    def test_wrong_show_and_non_episode_urls_fail_loudly(self):
        with self.assertRaises(CollectionError):
            self.collect(FRIENDS, feed())
        for url in ["https://shows.acast.com/other/episodes/example", ACAST, "https://example.com/audio.mp3"]:
            with self.assertRaises(CollectionError):
                self.collect(HISTORY, feed(link=url))
        self.assertEqual(self.evidence, {})
