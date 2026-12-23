import unittest
from datetime import date
from collector.adapters import east_events, jaharis_events, oxford_bulletins
from collector.transport import CollectionError

TODAY = date(2026, 12, 23)


class InstitutionalTests(unittest.TestCase):
    def test_workshops_pick_the_next_session_and_preserve_evidence(self):
        html = b"""<div class="entry"><h3>EAST OF BYZANTIUM WORKSHOP</h3>
            <h5>October 9, 2026, February 12, 2027, and June 3-4, 2027 | Zoom</h5>
            <h4>Studying East of Byzantium</h4><p>Speaker and lecture details.</p>
            <p><a href="https://eastofbyzantium.org/upcoming-events/studying/">More information</a></p></div>"""
        evidence = {}
        event, = east_events(html, TODAY, evidence)
        self.assertEqual(event.event, '2027-02-12')
        self.assertIn('Speaker and lecture', evidence[event.url])
        self.assertEqual(list(east_events(html, date(2027, 7, 1))), [])
        with self.assertRaises(CollectionError):
            list(east_events(b'<p>Access denied</p>', TODAY))

    def test_center_filters_sidebar_categories_past_events_and_foreign_links(self):
        html = b"""<article>Feb 26, 2027 <h1><a href="/events/entangled-visions">Entangled Visions</a></h1></article>
          <article>Feb 10, 2025 <h2><a href="/events/old">Old</a></h2></article>
          <h1><a href="https://other.invalid/events/study">Other</a></h1>
          <h1><a href="/events/category/lecture">Lectures</a></h1>"""
        event, = jaharis_events(html, TODAY)
        self.assertEqual(event.event, '2027-02-26')
        self.assertEqual(event.url, 'https://maryjahariscenter.org/events/entangled-visions')

    def test_oxford_notice_evidence_is_separate_and_no_replay(self):
        def bulletin(day):
            return f"""<rss version="2.0"><channel><item><title>The Byzness, December</title>
                <link>https://oxfordbyzantinesociety.wordpress.com/weekly/</link>
                <pubDate>{day} Dec 2026 10:00:00 GMT</pubDate><description><![CDATA[
                <p><strong>1. NEWS AND EVENTS</strong></p><p>Hello!</p>
                <p><strong>New lecture on mosaics</strong></p><p>Only first evidence.</p>
                <p><strong>2. CALLS FOR PAPERS</strong></p>
                <p><strong>Call for Papers on Cyprus</strong></p><p>Only second evidence.</p>
                ]]></description></item></channel></rss>"""
        evidence = {}
        first, second = oxford_bulletins(bulletin("Sun, 27"), evidence)
        self.assertNotEqual(first.url, second.url)
        self.assertIn('#:~:text=', first.url)
        self.assertIn('first evidence', evidence[first.url])
        self.assertNotIn('second evidence', evidence[first.url])
        self.assertEqual(second.category, "call")
        older, = oxford_bulletins(bulletin("Sun, 13"))
        self.assertNotIn('#', older.url)
