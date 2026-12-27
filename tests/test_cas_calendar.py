"""Public subscription, source filtering and the normal review pipeline."""
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from collector import cas_calendar, expanded, news_editor
from collector.__main__ import collect_channel
from collector.transport import CollectionError, NoRedirect


ROW = {"status": "confirmed", "summary": "Seminar on early Byzantine inscriptions",
       "iCalUID": "12345-1234567890-1234567891@cas.bg",
       "description": "A <b>speaker</b> will present the inscriptions from a Balkan excavation.",
       "start": {"dateTime": "2027-01-13T23:30:00Z"}, "location": "Sofia"}


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "CAS_SOFIA_CALENDAR_ID": "publicfeed@import.calendar.google.com",
            "GOOGLE_CALENDAR_API_KEY": "test-key",
        }, clear=True))
        self.opener = self.enterContext(patch.object(cas_calendar, "build_opener"))
        self.open = self.opener.return_value.open
        self.response = self.open.return_value.__enter__.return_value
        self.evidence = {}
        _, self.label, self.locations, self.parse = next(
            row for row in expanded.additional_routes(self.evidence) if row[0] == "cas-sofia")
        self.fetcher = Mock()

    def read(self, items):
        self.response.read.return_value = json.dumps({"summary": "CAS", "items": items}).encode()
        return collect_channel(self.fetcher, self.label, self.locations, self.parse)

    def test_api_read_preserves_date_credit_and_filtering(self):
        other = {**ROW, "iCalUID": "42-1-2@cas.bg", "summary": "Discussion of economic policy",
                 "description": "A discussion about the future of European monetary policy."}
        item, = self.read([other, ROW, ROW, {**ROW, "status": "cancelled", "iCalUID": "33-1-2@cas.bg"}])
        self.assertEqual(item.url, "https://cas.bg/en/?p=12345")
        self.assertEqual(item.event, "2027-01-14")
        self.assertIsNone(item.published)
        self.assertEqual(list(self.evidence), [item.url])
        body = news_editor.source_text(vars(item), self.evidence, self.fetcher)
        self.assertIn("14 January 2027 at 01:30 (Sofia time)", body)
        self.assertIn("A speaker will present", body)
        self.fetcher.get.assert_not_called()
        self.assertIsInstance(self.opener.call_args.args[0], NoRedirect)
        request = self.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertTrue(request.full_url.startswith("https://www.googleapis.com/calendar/v3/calendars/publicfeed%40import.calendar.google.com/events?"))
        self.assertNotIn("test-key", request.full_url)
        self.assertEqual(request.get_header("X-goog-api-key"), "test-key")
        self.assertFalse(request.has_header("Authorization"))

    def test_empty_verified_calendar_is_quiet(self):
        self.assertEqual(self.read([]), [])
        self.fetcher.get.assert_not_called()

    def test_invalid_calendar_and_entries_rejected(self):
        for config in ("primary", "user@example.com", "abc@group.calendar.google.com"):
            with patch.dict(os.environ, {"CAS_SOFIA_CALENDAR_ID": config}), self.assertRaises(CollectionError):
                cas_calendar.fetch()
        self.open.assert_not_called()
        for data in ({"summary": "Events", "items": [ROW]}, {"summary": "CAS", "nextPageToken": "more", "items": [ROW]},
                     {"summary": "CAS", "items": [{**ROW, "iCalUID": "123-1-2@another.example"}]},
                     {"summary": "CAS", "items": [{**ROW, "start": {"dateTime": "2027-01-01T04:30:00"}}]}):
            self.response.read.return_value = json.dumps(data).encode()
            with self.assertRaises(CollectionError):
                cas_calendar.fetch()

    def test_same_link_across_all_sources(self):
        item, = self.read([{**ROW, "start": {"date": "2027-01-14"}}])
        raw = [
            json.dumps({"events": [{"title": ROW["summary"], "id": 12345, "start_date": "2027-01-14",
                                   "url": "https://cas.bg/en/event/lecture/", "description": ROW["description"]}]}),
            '<article class="tribe-events-calendar-list__event post-12345"><time datetime="2027-01-14"></time>'
            '<h3><a href="/en/event/lecture/">Byzantine coins</a></h3></article>',
            'BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Byzantine coins\nUID:12345-1-2@cas.bg\nURL:https://cas.bg/en/event/lecture/\n'
            'DTSTART;VALUE=DATE:20270114\nEND:VEVENT\nEND:VCALENDAR',
            '<rss version="2.0"><channel><item><title>Byzantine coins</title><link>https://cas.bg/en/event/lecture/</link>'
            '<guid>https://cas.bg/?post_type=tribe_events&amp;p=12345</guid>'
            '<pubDate>Thu, 14 Jan 2027 09:00:00 GMT</pubDate></item></channel></rss>',
        ]
        for body in raw:
            other, = self.parse(body.encode())
            self.assertEqual((other.url, other.event), (item.url, item.event))

    def test_api_failure_uses_normal_publisher_fallback_without_key(self):
        self.open.side_effect = HTTPError("https://example.test/test-key", 403, "denied", {}, None)
        self.fetcher.get.return_value = json.dumps({"events": [{
            "id": 12345, "title": ROW["summary"], "url": "https://cas.bg/en/event/lecture/",
            "description": ROW["description"], "start_date": "2027-01-14"}]}).encode()
        with self.assertLogs(level="INFO") as logs:
            item, = collect_channel(self.fetcher, self.label, self.locations, self.parse)
        self.assertNotIn("test-key", str(logs.output))
        self.fetcher.get.assert_called_once_with(expanded.CAS_EVENTS)
        self.assertEqual(item.url, "https://cas.bg/en/?p=12345")
