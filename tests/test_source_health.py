from datetime import datetime, timedelta, timezone
from functools import partial
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collector import health
from collector.__main__ import collect_channel
from collector.adapters import facebook_rss
from collector.archive import read_json, write_json
from collector.fetchrss import subscription
from collector.instagram import instagram_routes
from collector.transport import CollectionError

NOW = datetime(2026, 12, 23, 16, tzinfo=timezone.utc)
NAME = 'doaks / Facebook RSS'
PAGE = "1176888198441677"
URL = "https://fetchrss.com/feed/testSubscription12345678.rss"


def snapshot(posts, time="Wed, 23 Dec 2026 10:00:00 GMT"):
    items = "".join(f"""<item><title>A new lecture</title>
        <guid isPermaLink="false">{guid}</guid>
        <link>https://www.facebook.com{path.replace('&', '&amp;')}</link>
        <pubDate>Tue, 22 Dec 2026 18:03:26 GMT</pubDate></item>""" for guid, path in posts)
    body = f"""<rss version="2.0"><channel>
        <link>https://www.facebook.com/doaksDC</link><pubDate>{time}</pubDate>
        {items}</channel></rss>"""
    stats = {}
    entries = collect_channel(None, "Facebook RSS", lambda: (body.encode(), PAGE),
                              partial(facebook_rss, source="doaks", page="doaksDC"), stats)
    return entries, stats


class SourceHealthTests(unittest.TestCase):
    def test_existing_feeds_do_not_depend_on_new_secret(self):
        with patch.dict(os.environ, {"FETCHRSS_DOAKS_URL": URL}, clear=True):
            self.assertEqual(subscription("doaks"), (URL, PAGE))
            with self.assertRaises(CollectionError):
                subscription("spbs")

    def test_post_author_path_wins_over_different_guid_namespace(self):
        entries, stats = snapshot([('987654321_345', f'/{PAGE}/posts/123')])
        self.assertEqual(entries[0].url, 'https://www.facebook.com/doaksDC/posts/123')
        self.assertEqual(stats['skipped'], 0)

    def test_media_id_is_not_a_post_id(self):
        entries, stats = snapshot([
            ('photo', '/photo?fbid=1814560427342638&set=a.496534245811936'),
            ('photo2', '/photo.php?fbid=123'), (f'{PAGE}_678', '/photo/?fbid=321'),
            ('clip', '/doaksDC/videos/44/'), ('reel', '/reel/45/'),
            ('bad', '/other/photos/1'), ('bad2', '/photo/?fbid=1&fbid=2'),
            ('bad3', '/photo?id=999&fbid=1'), ('bad4', '/photo?fbid=oops')])
        self.assertEqual([x.url.split('facebook.com')[-1] for x in entries], [
            '/photo/?fbid=1814560427342638', '/photo/?fbid=123', '/doaksDC/posts/678',
            '/doaksDC/videos/44', '/reel/45'])
        self.assertEqual(stats['skipped'], 4)
        self.assertEqual(health.result(stats, entries, NOW)['issues'], ['partial'])

    def test_freshness_uses_snapshot_even_when_zero_eligible_posts(self):
        _, stats = snapshot([('one', '/doaksDC/posts/12')])
        self.assertEqual(health.result(stats, [], NOW)['issues'], [])
        self.assertEqual(health.result(stats, [], NOW + timedelta(hours=31))['issues'], ['stale'])
        self.assertEqual(health.result({'snapshot':None}, [], NOW)['issues'], ['clock'])

    def test_missing_instagram_credentials_never_erases_both_checks(self):
        routes = instagram_routes(None)
        self.assertEqual(len(routes), 2)
        for _, _, get, _ in routes:
            with self.assertRaises(CollectionError) as err:
                get()
            self.assertEqual(health.failure(err.exception), 'credentials')

    def test_one_notification_per_change_and_no_private_details(self):
        sent = []
        bad = {NAME: health.result({}, [], NOW, CollectionError("HTTP 403 at " + URL))}
        state = health.reconcile(bad, {}, sent.append)
        health.reconcile(bad, state, sent.append)
        self.assertEqual(len(sent), 1)
        self.assertNotIn(URL, sent[0] + health.summary(bad))
        clear = {NAME: health.result({'fallback': 'archive.org'}, [], NOW)}
        health.reconcile(clear, state, sent.append)
        self.assertEqual(len(sent), 2)
        self.assertIn('restored', sent[1])
        self.assertIn('via archive.org', health.summary(clear))

    def test_alert_failure_retries_without_altering_review_or_acknowledging(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp, "run.json")
            review = Path(tmp, "slack-review.json")
            state = Path(tmp, "source-health.json")
            write_json(review, {"preserved": True})
            write_json(report, {NAME: health.result({}, [], NOW, CollectionError('HTTP 403'))})
            with patch.dict(os.environ, REVIEW_FILE=str(review), SOURCE_REPORT=str(report)), \
                    patch("collector.slack_review.Slack.post") as post, \
                    patch("collector.slack_review.Slack.__init__",return_value=None):
                post.side_effect = RuntimeError
                with self.assertRaises(RuntimeError):
                    health.main()
                self.assertFalse(state.exists())
                post.side_effect = None
                health.main()
                health.main()
                self.assertEqual(post.call_count, 2)
                self.assertIn(NAME, read_json(state))
                self.assertEqual(read_json(review), {"preserved": True})

    def test_receipt_distinguishes_an_old_snapshot_from_a_quiet_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp, "run.json")
            old = {"snapshot": "2026-12-21T08:23:00+00:00"}
            write_json(report, {NAME: health.result(old, [], NOW), 's / c': health.result({}, [], NOW)})
            with patch.dict(os.environ, SOURCE_REPORT=str(report), GITHUB_RUN_ID="123"):
                self.assertIn("1/2", health.receipt())
                self.assertIn("21 Dec, 10:23 Sofia", health.receipt())
                self.assertIn("/runs/123", health.receipt())

    def test_photo_and_post_are_only_coalesced_for_same_source_date_and_caption(self):
        from collector.slack_review import photo_alias
        photo = {'url':'https://www.facebook.com/photo?fbid=123', 'published':'2026-12-23',
                 'source':'byzantine-legacy', 'title':'The Nativity and other scenes from the life of Christ'}
        item = {**photo, 'url':'https://www.facebook.com/byzants/posts/321',
                'title':photo['title'] + ' Ivory triptych from Constantinople'}
        queue = {'123':{'item':photo}}
        self.assertTrue(photo_alias(item, queue))
        for diff in [{'source':'spbs'}, {'published':'2026-12-24'}, {'title':'The Nativity'},
                     {'url':'https://www.facebook.com/photo?fbid=456'}]:
            self.assertFalse(photo_alias({**item, **diff}, queue))
