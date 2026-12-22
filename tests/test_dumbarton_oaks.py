import json
import unittest
from datetime import date
from unittest.mock import Mock, call, patch

from collector.__main__ import collect_channel
from collector.adapters import DO_ARCHIVE, DO_MIRROR, DO_PAPERS, routes
from collector.archive import merge
from collector.transport import CollectionError, Fetcher


ISSUE = b"""<article id="content"><h1>Volume 80 (2026)</h1>
<p><strong>A. Author, "Inscriptions of <em>Thrace</em>"</strong></p>
<p>Full article abstract.</p><p><strong>B. Writer, "Reading mosaics"</strong></p></article>"""


def record(ordinal, title, volume=80, year=2026):
    return {"identifier": f"DOP{volume}_{ordinal:02}_Author", "year": year, "title": title,
            "publisher": "Washington, DC: Dumbarton Oaks, Trustees for Harvard University"}


def metadata(*docs):
    return json.dumps({"response": {"docs": docs}}).encode()


class PapersTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {}
        self.fetch = Mock(spec=Fetcher)
        self.route, = (r[1:] for r in routes(date(2026, 12, 23), self.evidence)
                       if r[:2] == ("doaks", "Current journal issue"))

    def collect(self, *responses):
        self.fetch.get.side_effect = responses
        entry, = collect_channel(self.fetch, *self.route)
        return entry

    def test_primary_alone_keeps_existing_link_and_supplies_titles(self):
        row = self.collect(ISSUE)
        self.fetch.get.assert_called_once_with(DO_PAPERS)
        self.assertEqual(row.url, DO_PAPERS + "#:~:text=Volume%2080%20%282026%29")
        self.assertIn("Inscriptions of Thrace", self.evidence[row.url])
        self.assertNotIn("abstract", self.evidence[row.url])
        self.assertNotIn("Thrace", row.description)

    def test_denied_robots_uses_official_mirror_with_same_archive_identity(self):
        row = self.collect(CollectionError("HTTP 403 at robots.txt"), ISSUE)
        self.assertEqual(self.fetch.get.call_args_list, [call(DO_PAPERS), call(DO_MIRROR)])
        self.assertEqual(row.title, "Dumbarton Oaks Papers, Volume 80 (2026)")
        self.assertEqual(row.published, "2026")
        self.assertEqual(row, self.collect(ISSUE))

    def test_archive_groups_articles_and_never_resubmits_same_issue(self):
        body = metadata(record(1, "Thracian inscriptions"), record(2, "Reading mosaics"),
                        record(1, "Previous volume", 79, 2025))
        row = self.collect(CollectionError("HTTP 403"), b"<h1>Checking your browser</h1>", body)
        self.assertEqual(self.fetch.get.call_args_list, [call(DO_PAPERS), call(DO_MIRROR), call(DO_ARCHIVE)])
        self.assertIn("Reading mosaics", self.evidence[row.url])
        self.assertNotIn("Previous volume", self.evidence[row.url])
        previous = merge([], [self.collect(ISSUE)], {"doaks": {}}, "2026-12-14")
        self.assertEqual(merge(previous, [row], {"doaks": {}}, "2026-12-23"), previous)
        next_issue = self.collect(ISSUE.replace(b"80 (2026)", b"81 (2027)"))
        self.assertEqual(len(merge(previous, [next_issue], {"doaks": {}}, "2027-12-01")), 2)

    def test_do_not_silently_report_success_for_incomplete_or_conflicting_data(self):
        for body in (b"{}", b"<h1>Access denied</h1>", metadata(),
                     metadata(record(1, "A"), record(2, "B", 79, 2025), record(1, "C", 79, 2025)),
                     metadata(record(1, "A"), record(2, "B", 81)),
                     metadata(record(1, "A"), {**record(2, "B"), "publisher": "Someone else"}),
                     CollectionError("HTTP 503")):
            with self.subTest(body=body), self.assertRaises(CollectionError):
                self.collect(b"{}", CollectionError("HTTP 403"), body)

    def test_archive_fetch_is_limited_to_search_and_respects_robots(self):
        fetcher = Fetcher()
        with patch.object(fetcher, "opener") as opener:
            with self.assertRaisesRegex(CollectionError, "outside"):
                fetcher.get("https://archive.org/details/example")
            opener.open.assert_not_called()
            response = opener.open.return_value.__enter__.return_value
            response.headers.get_content_type.return_value = "text/plain"
            response.read.return_value = b"User-agent: *\nDisallow: /advancedsearch.php\n"
            with self.assertRaisesRegex(CollectionError, "robots.txt disallows"):
                fetcher.get(DO_ARCHIVE)
            self.assertEqual(opener.open.call_count, 1)
