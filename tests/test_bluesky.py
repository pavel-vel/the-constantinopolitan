import json
import unittest
from datetime import date, datetime, timezone

from collector.__main__ import collect_channel
from collector.adapters import BLUESKY_FEEDS, FACEBOOK_FEEDS, routes
from collector.archive import DATA, read_json
from collector.health import result
from collector.transport import CollectionError


class BlueskyTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {}
        self.stats = {}
        self.actors = {source: (actor, did) for source, actor, did in BLUESKY_FEEDS}
        self.routes = {s: parse for s, channel, _, parse in routes(date(2026, 12, 26), self.evidence)
                       if channel == "Bluesky"}

    def post(self, source, text, **fields):
        actor, did = self.actors[source]
        return {"post": {"author": {"handle": actor, "did": did},
                         "uri": f"at://{did}/app.bsky.feed.post/abc",
                         "record": {"createdAt": "2026-12-26T10:00:00Z", "text": text, **fields}}}

    def collect(self, source, *posts):
        return collect_channel(None, "Bluesky", lambda: json.dumps({"feed": posts}),
                               self.routes[source], self.stats)

    def test_public_profiles_are_the_ones_polled_once(self):
        self.assertEqual(set(self.routes), {"doaks", "spbs", "byzantine-legacy"})
        self.assertTrue(self.routes.keys().isdisjoint(dict(FACEBOOK_FEEDS)))
        sources = read_json(DATA / "sources.json")
        for source, (actor, did) in self.actors.items():
            self.assertIn(f"https://bsky.app/profile/{actor}", sources[source].values())

    def test_only_own_originals_with_full_caption_after_cutover(self):
        name = "byzantine-legacy"
        caption = "The Golden Gate in Constantinople.\nMore about the inscription."
        post = self.post(name, caption)
        item, = self.collect(name, {**post, "reason": {"$type": "repost"}},
                             self.post(name, "Reply", reply={"root": {}}),
                             self.post(name, "Previously collected", createdAt="2026-12-25T18:00:00Z"), post)
        self.assertEqual(item.title, "The Golden Gate in Constantinople.")
        self.assertEqual(item.url, "https://bsky.app/profile/thebyzantinelegacy.bsky.social/post/abc")
        self.assertEqual(self.evidence, {item.url: caption.replace("\n", " ")})
        self.assertNotIn("inscription", item.description)

    def test_old_originals_are_quiet_but_missing_feed_or_impersonation_breaks(self):
        name = "spbs"
        old = self.post(name, "Lecture", createdAt="2026-08-25T08:00:00Z")
        entries = self.collect(name, old)
        self.assertEqual(entries, [])
        row = result(self.stats, entries, datetime(2026, 12, 26, tzinfo=timezone.utc))
        self.assertEqual(row["status"], "quiet")
        self.assertTrue(row["newest_post"].startswith("2026-08-25"))
        with self.assertRaises(CollectionError):
            self.collect(name)
        old["post"]["author"]["did"] = "did:plc:other"
        with self.assertRaises(CollectionError):
            self.collect(name, old)

    def test_dumbarton_oaks_includes_byzantine_programmes_and_skips_unrelated_posts(self):
        name = "doaks"
        good = self.post(name, "Applications open for the Byzantine Coins and Seals Summer Program.")
        item, = self.collect(name, self.post(name, "Garden store is closed"), good)
        self.assertIn("Coins and Seals", item.title)
        self.assertIn("dumbartonoaks.bsky.social", item.url)

    def test_spbs_preserves_richer_feed_evidence_and_official_link(self):
        name = "spbs"
        url = "https://www.byzantium.ac.uk/call-for-papers/"
        self.evidence[url] = "Full announcement"
        def linked(address):
            return self.post(name, "Call for Papers", facets=[{"features": [{"uri": address}]}])
        story, = self.collect(name, linked(url + "?utm_source=bluesky"))
        self.assertEqual(story.url, url)
        self.assertEqual(self.evidence[url], "Full announcement")
        unrelated, = self.collect(name, linked("https://www.byzantium.ac.uk.example.org/event/"))
        self.assertTrue(unrelated.url.startswith("https://bsky.app/"))
