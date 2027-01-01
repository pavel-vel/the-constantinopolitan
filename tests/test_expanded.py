from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from collector import expanded as feeds, news_editor as editor, slack_review as review
from collector import health, slack_channels
from collector.__main__ import collect_channel
from collector.archive import read_json, write_json, DATA
from collector.transport import HOSTS, CollectionError, Fetcher, research_request


def listing(source, evidence=None):
    return next(row[1:] for row in feeds.additional_routes(evidence) if row[0] == source)


def rss(title, path="/test", lead=""):
    return (f'<rss version="2.0"><channel><item><title>{title}</title><link>https://arkeofili.com{path}</link>'
            f'<description>{lead}</description></item></channel></rss>').encode()


class Listings(unittest.TestCase):
    def test_inventory_and_hosts(self):
        names = {source for source, _, _ in feeds.LISTINGS}
        self.assertEqual(len(names - {"doaks"}), 21)
        self.assertEqual(len(feeds.CHANNELS), 24)
        self.assertTrue(names <= read_json(DATA / "sources.json").keys())
        self.assertTrue(all(feeds.urlsplit(url).hostname in HOSTS for _, _, url in feeds.LISTINGS))

    def test_filter_before_evidence_collection(self):
        evidence = {}
        _, _, parse = listing("arkeofili", evidence)
        self.assertEqual(parse(rss("Anadolu’da Tunç Çağı kılıcı")), [])
        self.assertEqual(evidence, {})
        item, = parse(rss("İznik’te Bizans dönemi mozaiği", "/test?utm_source=x", "Yeni bulgular"))
        self.assertEqual(item.url, "https://arkeofili.com/test")
        self.assertEqual(evidence, {item.url: "Yeni bulgular"})
        self.assertTrue(feeds.relevant("orient-med", "La société mésobyzantine", ""))
        self.assertTrue(feeds.relevant("archaeology", "A Late Antique church", "Excavated in Anatolia"))
        self.assertFalse(feeds.relevant("archaeology", "A Late Antique settlement", "in Britain"))
        self.assertFalse(feeds.relevant("mbp", "Ευχές από το Μουσείο Βυζαντινού Πολιτισμού", ""))
        self.assertFalse(feeds.relevant("cas-sofia", "A seminar on political history", ""))
        self.assertFalse(feeds.relevant("bmgs", "Modern Greek linguistics", ""))

    def test_bad_listing_is_not_quiet(self):
        _, _, parse = listing("arkeofili")
        for bad in (b"<html>not a feed</html>", rss("Byzantium").replace(b"arkeofili.com", b"elsewhere.test")):
            with self.assertRaises(CollectionError):
                parse(bad)
        with self.assertRaises(CollectionError):
            listing("byzs")[2](b"<html>Not the journal</html>")

    def test_cas_uses_event_date_across_formats(self):
        label, urls, parse = listing("cas-sofia")
        entry = {"title": "Byzantine Balkans", "start_date": "2027-01-14 16:30:00",
                 "description": "On late antique history.", "url": "https://cas.bg/en/event/fellow/"}
        item, = parse(json.dumps({"events": [entry]}).encode())
        self.assertEqual((item.event, item.published), ("2027-01-14", None))
        page = b'<article class="tribe-events-calendar-list__event"><h3><a href="/en/event/fellow/">Byzantine Balkans</a></h3><time datetime="2027-01-14"></time></article>'
        fetcher = Mock()
        fetcher.get.side_effect = [CollectionError("Unavailable"), page]
        stats = {}
        fallback, = collect_channel(fetcher, label, urls, parse, stats)
        self.assertEqual((fallback.event, fallback.url), (item.event, item.url))
        self.assertEqual(stats["fallback"], "cas.bg")
        ics = b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Byzantine Bal\r\n kans\r\nDTSTART;TZID=Europe/Sofia:20270114T163000\r\nURL:https://cas.bg/en/event/fellow/\r\nEND:VEVENT\r\nEND:VCALENDAR"
        synced, = parse(ics)
        self.assertEqual((synced.title, synced.url, synced.event), (item.title, item.url, item.event))

    def test_interactive_check_stops_automatic_requests(self):
        label, urls, parse = listing("cas-sofia")
        fetcher = Mock()
        fetcher.get.return_value = b"<html>Just a moment, verify your browser</html>"
        with self.assertRaises(CollectionError) as error:
            collect_channel(fetcher, label, urls, parse)
        fetcher.get.assert_called_once_with(urls[0])
        self.assertEqual(health.failure(error.exception), "verification")

    def test_issues_keep_same_link(self):
        _, _, parse = listing("byzs")
        item, = parse(b'<a id="view-latest-issue" href="/journal/key/byzs/119/3/html"></a>')
        paper = {"volume": "119", "issue": "3", "title": ["New research"], "DOI": "10.1515/bz-2026-0047",
                 "container-title": ["Byzantinische Zeitschrift"]}
        metadata, = parse(json.dumps({"message": {"items": [paper]}}).encode())
        self.assertEqual(metadata.url, item.url)
        with self.assertRaises(CollectionError):
            parse(json.dumps({"message": {"items": [{**paper, "container-title": ["Other"]}]}}).encode())

    def test_first_successful_pass_is_silent_and_persistent(self):
        _, _, parse = listing("arkeofili")
        old, = parse(rss("Bizans", "/old"))
        new, = parse(rss("Bizans", "/new"))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"REVIEW_FILE": tmp+"/queue.json"}):
            first = feeds.Baselines()
            self.assertEqual(first.after_launch("source", [old]), [])
            self.assertEqual(first.after_launch("quiet", []), [])
            first.save()
            again = feeds.Baselines()
            self.assertNotIn(old.url, again.path.read_text())
            self.assertEqual(again.after_launch("source", [old, new]), [new])
            self.assertEqual(again.after_launch("quiet", [new]), [new])
            self.assertEqual(again.after_launch("late recovery", [new]), [])

    def test_deduplication_is_date_sensitive(self):
        story = {"title": "Byzantine research in Europe and the Eastern Mediterranean today", "event": "2027-01-14"}
        self.assertEqual(review.notice_key(story), review.notice_key({**story, "title": story["title"].upper()}))
        self.assertNotEqual(review.notice_key(story), review.notice_key({**story, "event": "2027-01-15"}))
        self.assertIsNone(review.notice_key({**story, "category": "publication"}))
        self.assertIsNone(review.notice_key({**story, "title": "Fellow seminar"}))

    def test_english_draft_needs_original_evidence(self):
        lead = "Arkeologlar İznik’te Bizans dönemine ait yeni bir mozaik keşfetti. Kazı çalışmaları gelecek yıl devam edecek."
        item = {"source": "arkeofili", "url": "https://arkeofili.com/test", "title": "İznik’te yeni mozaik", "category": "announcement"}
        request = editor.payload(item, "Arkeofili", lead)
        self.assertIn("translate the substance", request["instructions"])
        result = {"status": "ready", "headline": "Byzantine mosaic uncovered at İznik",
                  "summary": "Archaeologists uncovered a mosaic dating to the Byzantine period at İznik and plan to continue excavations next year."}
        def verify(excerpt):
            return editor.extract_copy({"status": "completed", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": json.dumps({**result, "excerpt": excerpt})}]}]}, request)
        self.assertIsNotNone(verify("Bizans dönemine ait yeni bir mozaik"))
        self.assertIsNone(verify("a new mosaic of the Byzantine period"))

    def test_no_general_pdf_extraction(self):
        fetcher = Mock()
        fetcher.get.return_value = b"not PDF"
        item = {"source": "north-of-byzantium", "url": "https://www.northofbyzantium.org/wp-content/uploads/2027/01/issue.pdf"}
        self.assertEqual(editor.source_text({**item, "source": "editorial"}, {}, fetcher), "")
        fetcher.get.assert_not_called()
        self.assertEqual(editor.source_text(item, {}, fetcher), "")
        fetcher.get.assert_called_once_with(item["url"])


class IndependentResearch(unittest.TestCase):
    def test_external_lookups_are_limited_to_the_allowed_pages_and_exact_metadata_query(self):
        fetcher = Fetcher()
        with patch.object(fetcher, "_policy") as policy:
            for url in ["https://press.uchicago.edu/other", "https://press.uchicago.edu/ucp/books/book/P/bo1.html?x=1",
                        "https://api.crossref.org/works?rows=100", "https://api.crossref.org/works?filter=isbn:123",
                        "https://unrelated.example/ucp/books/book/chicago/P/bo1.html"]:
                with self.assertRaises(CollectionError):
                    fetcher.get(url)
            policy.assert_not_called()

    def test_roundups_are_leads_and_only_specific_catalogue_links_are_followed(self):
        source = "byzantio-explained"
        evidence = {}
        self.assertEqual(self.post(source, "December newsletter", "<p>Other news</p>"), [])
        catalogue = "https://www.degruyterbrill.com/document/doi/10.1515/9783111589619/html"
        book, lecture, third = self.post(source, "December newsletter", f"""
            <h4><a href="{catalogue}?utm_source=test">Alchemy in Byzantium</a></h4>
            <p>Edited by Gerasimos Merianos.</p>
            <h4><a href="https://unknown.example/book">A lecture</a></h4><p>In Athens.</p>
            <h4><a href="https://press.uchicago.edu/redirect">Another book</a></h4>
            <p>Other chapters</p>""", evidence=evidence)
        self.assertEqual(evidence["_originals"], {book.url: catalogue})
        self.assertIn("Merianos", evidence[catalogue])
        self.assertNotIn("Athens", evidence[catalogue])
        self.assertNotIn("chapters", evidence[catalogue])

    def test_muse_challenge_uses_only_the_matching_journal_issue(self):
        title = "New Issue of the Journal of Late Antiquity"
        item = dict(source="byzantio-explained", category="publication", title=title,
                    url="https://muse.jhu.edu/issue/58010", description=title + " Volume 19, Number 2")
        row = {"volume": "19", "issue": "2", "DOI": "10.1353/jla.2026.a1006646",
               "container-title": ["Journal of Late Antiquity"],
               "title": ["Secrets and Secrecy in Byzantine Literature"]}
        wrong = [{**row, "issue": "1"}, {**row, "volume": "18"}, {**row, "DOI": "10.1234/other"},
                 {**row, "container-title": ["Another Journal"]}]
        for rows in (wrong, wrong + [row, row]):
            fetcher = Mock()
            fetcher.get.side_effect = [b"<title>Verification required!</title>",
                                       json.dumps({"message": {"items": rows}}).encode()]
            body = editor.source_text(item, {}, fetcher)
            self.assertIn("journals/1942-1273/works", fetcher.get.call_args.args[0])
            self.assertEqual(body.count(row["title"][0]), int(row in rows))
            if rows == wrong:
                self.assertEqual(body, "")

    def test_chapter_metadata_must_match_parent_title_and_doi(self):
        url = "https://www.degruyterbrill.com/document/doi/10.1515/9783111589619/html"
        title = "Alchemy in Byzantium . De Gruyter, 2026"
        item = dict(source="byzantio-explained", title=title, url=url, description=title + " edited by G. Merianos")
        chapter = {"container-title": ["Alchemy in Byzantium"], "DOI": "10.1515/9783111589619-003",
                   "title": ["Homeric Alchemy between Byzantium and Baghdad"]}
        wrong = [dict(chapter, DOI="10.1515/9783111589620-003", title=["Another book with similar topics"]),
                 {**chapter, "container-title": ["A different title"], "title": ["A chapter on the wrong book"]}]
        for rows in [wrong, [*wrong, chapter, chapter]]:
            fetcher = Mock()
            fetcher.get.side_effect = [b"", json.dumps({"message": {"items": rows}}).encode()]
            body = editor.source_text(item, {}, fetcher)
            self.assertEqual(fetcher.get.call_args_list[0].args[0], url)
            self.assertIn("filter=isbn:9783111589619,type:book-chapter", fetcher.get.call_args.args[0])
            self.assertEqual(body.count("Homeric Alchemy"), int(chapter in rows))
            self.assertNotIn("Another book", body)
            self.assertNotIn("wrong book", body)
            if rows == wrong:
                self.assertEqual(body, "")

    def test_syndication_is_quiet_but_an_original_article_can_still_pass(self):
        _, _, parse = listing("medievalists", {})
        body = b"""<rss version="2.0"><channel><item><title>A discussion</title>
            <link>https://www.medievalists.net/2026/12/interview/</link>
            <category>Podcast</category><category>Byzantium &amp; Friends</category>
            <description>A conversation on late antique evidence.</description></item></channel></rss>"""
        self.assertEqual(parse(body), [])
        self.assertEqual(len(parse(body.replace(b">Podcast<", b">Research<"))), 1)

    def test_podcast_has_the_original_notes_and_only_matching_book_context(self):
        url = "https://byzantiumandfriends.podbean.com/e/episode/"
        item = dict(source="byzantium-and-friends", category="podcast", url=url,
                    title="165. A discussion of my new book Phantom Byzantium, with Bryan Lauer",
                    description="Hosted by Anthony Kaldellis. 87 min.")
        note = "A conversation with Bryan Lauer about my recent book Phantom Byzantium and its subject."
        original = "https://press.uchicago.edu/ucp/books/book/chicago/P/bo262368024.html"
        evidence = {url: note, "_originals": {"notice": original}}
        for name, match in [("Phantom Byzantium: Europe, Empire", True),
                            ("Phantom Byzantium Revisited", False), ("Review of Phantom Byzantium", False)]:
            evidence["notice"] = name + " by Anthony Kaldellis"
            fetcher = Mock()
            fetcher.get.return_value = b"<article>Publisher description " + b"book content " * 12 + b"</article>"
            body = editor.source_text(item, evidence, fetcher)
            self.assertIn(note, body)
            self.assertIn("Anthony Kaldellis", body)
            self.assertIn("87 min.", body)
            self.assertEqual(fetcher.get.called, match)
            self.assertEqual("Publisher description" in body, match)
        self.assertEqual(editor.source_text(item, {url: item["title"]}, Mock()), "")

    def test_reader_keeps_the_publisher_policy_and_never_takes_a_destination(self):
        connection = "constantinopolitan-research-rss.example.workers.dev " + "a" * 64
        url = "https://jondellisola.substack.com/feed"
        request = research_request(feeds.urlsplit(url), connection)
        self.assertEqual(request.full_url, "https://constantinopolitan-research-rss.example.workers.dev/jondellisola/feed")
        for bad in (url + "/private", url + "?next=another", "https://unknown.substack.com/feed"):
            with self.assertRaises(CollectionError):
                research_request(feeds.urlsplit(bad), connection)
        with self.assertRaises(CollectionError):
            research_request(feeds.urlsplit(url), "unrelated.example " + "a" * 64)
        fetcher = Fetcher()
        with patch.dict(os.environ, {"RESEARCH_READER": connection}), patch.object(fetcher.opener, "open") as opened:
            response = opened.return_value.__enter__.return_value
            response.read.return_value = b"User-agent: *\nDisallow: /feed\n"
            with self.assertRaisesRegex(CollectionError, "robots.txt disallows"):
                fetcher.get(url)
            self.assertEqual(opened.call_count, 1)
            self.assertTrue(opened.call_args.args[0].full_url.endswith("/jondellisola/robots.txt"))
            fetcher._request("https://www.doaks.org/robots.txt", robots=True)
            self.assertFalse(opened.call_args.args[0].has_header("Authorization"))

    def post(self, source, title, body, slug="issue", host=None, evidence=None):
        label, url, parse = listing(source, evidence)
        host = host or feeds.urlsplit(url).netloc
        xml = f"""<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
          <channel><item><title>{title}</title><link>https://{host}/p/{slug}?utm_source=test</link>
          <pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate>
          <content:encoded><![CDATA[{body}]]></content:encoded></item></channel></rss>"""
        return collect_channel(None, label, xml.encode, parse)

    def test_public_article_stays_on_its_own_host(self):
        source = "liturgica-byzantino-slavica"
        evidence = {}
        entry, = self.post(source, "A witness to Vespers", "<p>A Slavonic manuscript.</p>"
                          "<div class='subscription-widget-wrap'>Subscribe</div>", evidence=evidence)
        self.assertEqual(entry.published, "2026-12-29")
        self.assertEqual(entry.url, "https://liturgicabyzantinoslavica.substack.com/p/issue")
        fetcher = Mock()
        self.assertEqual(editor.source_text(vars(entry), evidence, fetcher), "A Slavonic manuscript.")
        fetcher.get.assert_not_called()
        with self.assertRaises(CollectionError):
            self.post(source, "A text", "Some writing", host="other.substack.com")

    def test_only_relevant_books_are_reviewed_once_across_issues(self):
        series = "What’s New in Medieval Studies"
        source = "among-the-ruins"
        self.assertEqual(self.post(source, "Politics today", "<p>Other news</p>"), [])
        self.assertEqual(self.post(source, series, "<ul><li>Medieval Bristol</li></ul>"), [])
        book = "<li>Byzantine Silk (<a href='https://publisher.test'>Press</a>)</li>"
        first, = self.post(source, series, f"<ul><li>Medieval Bristol</li>{book}{book}</ul>")
        self.assertNotIn("Bristol", first.description)
        self.assertEqual(first.category, "publication")
        again, fresh = self.post(source, series, f"<ol>{book}<li>Eastern Roman seals</li></ol>", "next")
        self.assertEqual(review.notice_key(vars(first)), review.notice_key(vars(again)))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"REVIEW_FILE": tmp+"/queue.json"}):
            start = feeds.Baselines()
            self.assertEqual(start.after_launch(source, [first]), [])
            start.save()
            self.assertEqual(feeds.Baselines().after_launch(source, [again, fresh]), [fresh])

    def test_split_news_and_opportunities_without_crossing_sections(self):
        evidence = {}
        talk, call = self.post("byzantio-explained", "December newsletter", """
            <h4>Byzantine lecture</h4><p>In Athens. <a href="https://zoom.us/j/42">Join</a></p>
            <div><hr></div><p>Buy our merch.</p>
            <h4>#CfP - Constantinople and its port</h4><p>Send abstracts by 15 January.</p>
            <h4>Help Βυζάντιο explained Expand Its Reach</h4><p>Subscribe.</p>""", evidence=evidence)
        self.assertEqual(talk.category, "lecture")
        self.assertEqual(call.category, "call")
        self.assertNotEqual(talk.url, call.url)
        self.assertIn("/p/issue#:~:text=", talk.url)
        self.assertIn("Athens", evidence[talk.url])
        self.assertNotIn("abstracts", evidence[talk.url])
        self.assertNotIn("merch", evidence[talk.url])
        self.assertNotIn("Athens", evidence[call.url])
        self.assertIn("15 January", evidence[call.url])
        routes = slack_channels.classify([({"item": vars(item)}, None, "") for item in (talk, call)])
        self.assertEqual([r["kind"] for r in routes], ["news", "papers"])


class ReviewBudget(unittest.TestCase):
    def test_private_aggregate(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "REVIEW_FILE": tmp+"/queue.json", "GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "5", "GITHUB_RUN_ATTEMPT": "3"}):
            editor.record_usage(40)
            editor.record_usage(40, {"input_tokens": 1100, "input_tokens_details": {"cached_tokens": 1024},
                                     "output_tokens": 105, "extra": "never save this"})
            editor.record_usage(40, {"input_tokens": 100, "output_tokens": 30})
            editor.record_usage(40, {})
            path = Path(tmp)/"news-usage.json"
            row = read_json(path)[datetime.now(editor.ZoneInfo("Europe/Sofia")).strftime("%Y-%m")]["5.3"]
            self.assertEqual([row[k] for k in ("input_tokens", "output_tokens", "cached_tokens", "limit", "calls", "missing_usage")],
                             [1200, 135, 1024, 40, 3, 1])
            self.assertNotIn("never save this", path.read_text())

    def test_catchup_uses_private_backlog_across_runs(self):
        with tempfile.TemporaryDirectory() as tmp, patch.multiple(review, DATA=Path(tmp), QUEUE=Path(tmp)/"queue.json"):
            slack = Mock()
            slack.post.return_value = "1000.0001"
            items = {str(i): {"item": {"id": str(i), "url": "https://example.org/"+str(i), "source": "spbs",
                     "title": "Notice", "first_seen": "2026-12-27", "category":"announcement",
                     "description": "A verified public notice about Byzantine monuments with enough supporting text for one short summary."},
                     "state": "pending"} for i in range(60)}
            write_json(review.QUEUE, items)
            write_json(Path(tmp)/"sources.json", {"spbs": {"name": "SPBS"}})
            with (patch.dict(os.environ, {"OPENAI_NEWS_ENABLED": "true", "OPENAI_API_KEY": "test"}, clear=True),
                  patch.object(editor, "request_draft", return_value={"status": "incomplete"}) as paid):
                for expected, waiting in [(15, 45), (40, 5), (5, 0)]:
                    paid.reset_mock()
                    review.notify(slack, receipt=True)
                    self.assertEqual(paid.call_count, expected)
                    self.assertEqual(sum(not item.get("message") for item in read_json(review.QUEUE).values()), waiting)
                self.assertEqual(review.review_limit(60), 15)
                self.assertEqual(editor.Editor("test", {}, {}, limit=80).remaining, 40)
