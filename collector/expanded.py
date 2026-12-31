"""Independent, public listings. Keep the rollout baseline in private review storage."""
from datetime import date, datetime
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup
import feedparser

from . import cas_calendar
from .adapters import category_for, linked_heading, markup, text
from .archive import Entry, canonical, plain, read_json, write_json
from .references import original_link
from .transport import CollectionError, VerificationRequired

# The label is also part of a persistent health and baseline key.
LISTINGS = (
    ("medievalists", "Byzantium RSS", "https://www.medievalists.net/tag/byzantium/feed/"),
    ("byzrev", "Reviews RSS", "https://ejournals.uni-muenster.de/byzrev/gateway/plugin/WebFeedGatewayPlugin/rss2"),
    ("mbp", "Museum events RSS", "https://www.mbp.gr/news-category/ekdiloseis/feed/"),
    ("ekbmm", "Monuments RSS", "https://ekbmm.gr/en/feed/"),
    ("cas-sofia", "Seminars", "https://cas.bg/en/events/"),
    ("visanu", "Institute RSS", "https://visanu.rs/en/feed/"),
    ("mount-athos", "Athos RSS", "https://www.agioritikiestia.gr/en/?format=feed&type=rss"),
    ("orient-med", "Research RSS", "https://www.orient-mediterranee.com/feed/"),
    ("aisees", "Southeast Europe RSS", "https://aisees.org/feed/"),
    ("anatolian-archaeology", "Anatolian discoveries RSS", "https://www.anatolianarchaeology.net/feed/"),
    ("archaeology", "Archaeology RSS", "https://archaeology.org/feed/"),
    ("arkeofili", "Arkeofili RSS", "https://arkeofili.com/feed/"),
    ("north-of-byzantium", "Newsletters", "https://www.northofbyzantium.org/newsletters/"),
    ("north-of-byzantium", "North events", "https://www.northofbyzantium.org/n-o-b-events/"),
    ("nhrf", "Section news", "https://www.eie.gr/en/institutes/ihr/research/sections/sbr/newsroom/news/"),
    ("nhrf", "Section events", "https://www.eie.gr/en/institutes/ihr/research/sections/sbr/newsroom/events/"),
    ("bmgs", "FirstView", "https://www.cambridge.org/core/journals/byzantine-and-modern-greek-studies/firstview"),
    ("byzs", "Latest issue", "https://www.degruyterbrill.com/journal/key/byzs/html"),
    ("iae", "Istanbul agenda", "https://www.iae.org.tr/Ajanda"),
    ("pera", "Pera programme", "https://www.peramuseum.org/"),
    ("doaks", "Byzantine events", "https://www.doaks.org/events/byzantine-studies"),
    ("liturgica-byzantino-slavica", "Substack RSS", "https://liturgicabyzantinoslavica.substack.com/feed"),
    ("among-the-ruins", "Substack RSS", "https://jondellisola.substack.com/feed"),
    ("byzantio-explained", "Substack RSS", "https://byzantioexplained.substack.com/feed"),
)

CHANNELS = {(source, label) for source, label, _ in LISTINGS}
INDEPENDENT = {source: urlsplit(url).netloc for source, label, url in LISTINGS if label == "Substack RSS"}
CAS_EVENTS = "https://cas.bg/en/wp-json/tribe/events/v1/events/"
CAS_CALENDAR = "https://cas.bg/en/?post_type=tribe_events&ical=1&eventDisplay=list"
ISSUES = ("https://api.crossref.org/journals/1868-9027/works?rows=20&sort=published"
          "&order=desc&select=title,volume,issue,published,DOI,container-title")
BROAD = {"cas-sofia", "orient-med", "aisees", "anatolian-archaeology", "archaeology",
         "arkeofili", "bmgs", "iae", "pera", "among-the-ruins"}

# Test the headline and the lead, never site navigation or related-story links.
TOPIC = re.compile(
    r"\b(?:byzan\w*|bizans\w*|βυζαν\w*|визан\w*|constantinop\w*|"
    r"konstantinop\w*|eastern roman\w*|east roman\w*|doğu roma\w*|empire romain d.orient|"
    r"hagia sophia|aya ?sofya\w*|justinian\w*|justinien\w*|justinyen\w*|palaiolog\w*|"
    r"komnen\w*|theodosian walls|iconoclasm|late roman east|"
    r"mésobyzantin\w*|protobyzantin\w*)\b", re.I)
PERIOD = re.compile(r"late antiq\w*|late roman|geç antik|geç roma|antiquité tardive|early christian", re.I)
REGION = re.compile(r"anatoli\w*|anadolu|aegean|balkans?|greece|thessalon\w*|istanbul|"
                    r"ephes\w*|efes|cyprus|cappadocia|levant|syria|antioch|eastern mediterranean", re.I)
NOISE = re.compile(r"\b(?:merry christmas|holiday greetings|happy new year|opening hours|"
                   r"öffnungszeiten|ωράριο|ευχές|χριστουγεννιάτικη συναυλία|καλή χρονιά|"
                   r"postponed opening|newsletter signup|become a member)\b", re.I)


def relevant(source, title, lead):
    if NOISE.search(title):
        return False
    if source == "byzantio-explained" and re.search(
            r"expand its reach|on social media|christmas wishes|καλοκαιρινή παύση|our merch", title, re.I):
        return False
    if source == "mbp":
        return bool(re.search(r"βυζαντ|αγιογραφ|ψηφιδωτ|εικόν|έκθεσ|αρχαιολογ|χειρογράφ|"
                              r"αγιορειτικ|τοιχογραφ|Byzant|iconograph|exhibition", title, re.I)
                    and not re.search(r"φυλακτικ|πρόσληψη|προσωπικ|επαγγέλματα", title, re.I))
    if source not in BROAD:
        return True
    if source == "aisees" and re.search(r"fellowships?|travel grants?|funding opportunities", title, re.I):
        return not re.search(r"awardees|winners|recipients", title, re.I)
    sample = f"{title} {lead[:600]}"
    return bool(TOPIC.search(sample) or (PERIOD.search(sample) and REGION.search(sample)))


def research_rows(source, link, fragment, title, day, evidence=None):
    """Keep stable discovery IDs, and retain a specific primary link per notice."""
    target = urlsplit(link)
    if (target.scheme != "https" or target.netloc != INDEPENDENT[source]
            or not re.fullmatch(r"/p/[^/]+/?", target.path) or not title or not day):
        return
    link = target._replace(query="", fragment="").geturl()
    for tag in fragment.select(".button-wrapper, .subscription-widget-wrap, .footnotes, .captioned-image-container"):
        tag.decompose()
    def notice(node, name):
        discover = linked_heading(link, name[:200])
        if evidence is not None and (original := original_link(node)):
            evidence.setdefault("_originals", {})[discover] = original
        return discover
    if source == "among-the-ruins" and re.search("new in medieval studies", title, re.I):
        # A match for one book must not admit the entire medieval bibliography.
        books = fragment.select("li")
        if not books:
            raise CollectionError("Unrecognised medieval book listing")
        for book in books:
            name = text(book)
            if name:
                yield name, notice(book, name), name, day, None
        return
    headings = fragment.select("h4") if source == "byzantio-explained" else []
    if len(headings) >= 2 and not re.search(r"new episode", title, re.I):
        for heading in headings:
            original = text(heading)
            if not original:
                continue
            name = re.sub(r"^#?cfp\b\s*[-–—:]?\s*", "Call for papers — ", original, flags=re.I)
            lines = [original]
            for block in heading.find_next_siblings():
                if block.name in {"h1", "h2", "h3", "h4", "hr"} or block.find("hr"):
                    break
                if block.name in {"p", "ol", "ul", "blockquote"}:
                    lines.append(text(block))
            yield name, notice(heading, original), plain(" ".join(lines)), day, None
        return
    yield title, link, text(fragment), day, None


def rss_rows(source, body, evidence=None):
    # Feedparser must receive bytes, never a URL supplied by a publisher.
    feed = feedparser.parse(body)
    if not feed.version or not feed.entries or feed.bozo:
        problem = type(feed.bozo_exception).__name__ if feed.bozo else "no entries"
        raise CollectionError(f"Malformed or empty expanded feed ({problem})")
    for item in feed.entries:
        title = plain(item.get("title", ""))
        raw = (item.get("content") or [{}])[0].get("value") or item.get("summary", "")
        fragment = BeautifulSoup(raw, "html.parser")
        for tag in fragment.select("nav, aside, script, style, form, iframe, .related-posts, figure"):
            tag.decompose()
        stamp = item.get("published_parsed") or item.get("updated_parsed")
        day = date(*stamp[:3]).isoformat() if stamp else None
        link = item.get("link", "")
        if source in INDEPENDENT:
            yield from research_rows(source, link, fragment, title, day, evidence)
            continue
        tags = {plain(t.get("term", "")).casefold().replace(" & ", " and ") for t in item.get("tags", [])}
        if (source == "medievalists" and "podcast" in tags
                and tags & {"byzantium and friends", "the history of byzantium", "history of byzantium"}):
            # A normal but syndicated entry counts as a readable feed, even when all are repeats.
            yield title, link, None, day, None
            continue
        lead = re.sub(r"\s*The post .{1,550} appeared first on .{1,120}$", "", text(fragment))
        published, event = (None, day) if source == "cas-sofia" else (day, None)
        if source == "byzrev":
            title = re.sub(r"^ByzRev [\w.]+:\s*", "", title)
            author = plain(item.get("author", ""))
            if author:
                lead = f"Book review by {author}. {lead}"
        if source == "cas-sofia":
            guid = urlsplit(item.get("id", ""))
            number = parse_qs(guid.query).get("p")
            if number and guid.netloc == "cas.bg" and urlsplit(link).netloc == "cas.bg":
                link = cas_calendar.shortlink(number[0])
        yield title, link, lead, published, event


def programme_rows(source, label, page, url):
    if source == "cas-sofia":
        for node in page.select("article.tribe-events-calendar-list__event"):
            a = node.select_one('h3 a[href*="/event/"]')
            stamp = node.select_one("time[datetime]")
            if a and stamp:
                link = a["href"]
                number = next((cls[5:] for cls in node["class"] if re.fullmatch(r"post-\d+", cls)), None)
                if number and urlsplit(urljoin(url, link)).netloc == "cas.bg":
                    link = cas_calendar.shortlink(number)
                yield text(a), link, text(node), None, date.fromisoformat(stamp["datetime"][:10]).isoformat()
    elif label == "Newsletters":
        for a in page.select('.post-content a[href$=".pdf"]'):
            if match := re.fullmatch(r"(Fall|Spring|Autumn|Winter|Summer) (20\d\d)", text(a)):
                title = "North of Byzantium newsletter, " + text(a)
                yield title, a["href"], title, None, None
    elif label == "North events":
        for node in page.select(".post-content li"):
            a = node.find("a", href=True)
            if a and not text(node).startswith("Abstract"):
                link = urljoin(url, a["href"])
                if urlsplit(link).netloc != urlsplit(url).netloc:
                    link = linked_heading(url, text(a))
                yield text(a), link, text(node), None, None
    elif source == "nhrf":
        for node in page.select("article.tbe"):
            heading = node.select_one("h1")
            if not heading:
                continue
            a = heading.find("a", href=True)
            link = urljoin(url, a["href"]) if a else ""
            if urlsplit(link).netloc != urlsplit(url).netloc:
                link = linked_heading(url, text(heading))
            yield text(heading), link, text(node), None, None
    elif source == "bmgs":
        for node in page.select("ul.details"):
            a = node.select_one('a.part-link[href*="/article/"]')
            if a:
                stamp = node.select_one("span.date")
                day = datetime.strptime(text(stamp), "%d %B %Y").date().isoformat() if stamp else None
                lead = " ".join(text(x) for x in node.select("li.author, .abstract"))
                yield text(a), a["href"], lead, day, None
    elif source == "byzs":
        a = page.select_one("a#view-latest-issue[href]")
        if a and (match := re.fullmatch(r"/journal/key/byzs/(\d+)/(\d+)/html", a["href"])):
            title = f"Byzantinische Zeitschrift, volume {match[1]}, issue {match[2]}"
            yield title, a["href"], title, None, None
    elif source == "iae":
        for node in page.select('[data-container-type="singleCalenderItem"]'):
            a = node.select_one('h3 a[href]') or node.select_one('h2 a[href]')
            if a:
                yield text(a), a["href"], text(node), None, None
    elif source == "pera":
        for a in page.select("a.no-link[href], .home-slider a[href]"):
            heading = a.select_one("h3, h2")
            link = a["href"]
            path = urlsplit(link).path
            if re.match(r"/(?:exhibition|agenda|learning|blog)/.+/\d+/?$", path):
                title = text(heading) if heading else unquote(path.split("/")[-2]).replace("-", " ").strip()
                yield title, link, text(a), None, None
    elif source == "doaks":
        for node in page.select(".card"):
            a = node.select_one(".cardTitle a[href]")
            desc = node.select_one(".cardDescription")
            if a and desc:
                when = text(desc).partition("|")[0]
                # The same URLs are reused every year. Preserve that year's identity.
                title = f"{text(a)} · {when.strip()}"
                yield title, linked_heading(urljoin(url, a["href"]), when.strip()), text(node), None, None


def calendar_rows(body):
    # Read only the published local date, title, description and link.
    calendar = re.sub(r"\r?\n[ \t]", "", body.decode("utf-8-sig"))
    for event in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", calendar, re.S):
        fields = {}
        for line in event.splitlines():
            name, _, value = line.partition(":")
            fields[name.split(";")[0]] = re.sub(r"\\([,;nN])", lambda m: " " if m[1] in "nN" else m[1], value)
        if {"DTSTART", "SUMMARY", "URL"} <= fields.keys():
            start = date.fromisoformat(fields["DTSTART"][:8]).isoformat()
            link = fields["URL"]
            if "UID" in fields and urlsplit(link).netloc == "cas.bg":
                link = cas_calendar.from_uid(fields["UID"])
            yield fields["SUMMARY"], link, fields.get("DESCRIPTION", ""), None, start


def json_rows(source, body):
    data = json.loads(body)
    if source == "cas-sofia":
        for row in data.get("events", []):
            start = date.fromisoformat(row["start_date"][:10]).isoformat()
            link = row["url"]
            if "id" in row and urlsplit(link).netloc == "cas.bg":
                link = cas_calendar.shortlink(row["id"])
            yield text(BeautifulSoup(row["title"], "html.parser")), link, text(
                BeautifulSoup(row["description"], "html.parser")), None, start
    elif source == "byzs":
        issues = {}
        for row in data["message"]["items"]:
            vol, num = row.get("volume", ""), row.get("issue", "")
            if (vol.isdigit() and num.isdigit() and "Byzantinische Zeitschrift" in row.get("container-title", [])
                    and row.get("DOI", "").startswith("10.1515/bz-") and row.get("title")):
                issues.setdefault((int(vol), int(num)), []).extend(row["title"])
        if issues:
            vol, num = max(issues)
            title = f"Byzantinische Zeitschrift, volume {vol}, issue {num}"
            yield title, f"/journal/key/byzs/{vol}/{num}/html", "Contents: " + " / ".join(issues[vol, num]), None, None


def listing_key(source, url, title):
    # Among the Ruins sometimes lists the same book again in a later instalment.
    # Keep one review for the citation while retaining the actual post as attribution.
    if source == "among-the-ruins" and urlsplit(url).fragment.startswith(":~:text="):
        return "book:" + plain(title).casefold()
    return url


def parse_listing(body, *, source, label, url, evidence):
    if source == "cas-sofia" and isinstance(body, cas_calendar.Calendar):
        if not body.rows:
            return []
        rows = body.rows
    elif source == "cas-sofia" and b"<html" in body[:3000].lower():
        if b"tribe-events-calendar-list" not in body:
            challenge = re.search(rb"captcha|checking your browser|challenge|just a moment|verify you|access denied|enable javascript", body, re.I)
            if challenge:
                raise VerificationRequired("Publisher requires interactive verification")
            raise CollectionError("Received non-calendar HTML")
        rows = programme_rows(source, label, markup(body), url)
    elif source in {"cas-sofia", "byzs"} and body.lstrip().startswith(b"{"):
        try:
            rows = list(json_rows(source, body))
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise CollectionError("Unexpected listing metadata") from error
    elif source == "cas-sofia" and b"BEGIN:VCALENDAR" in body[:120]:
        rows = calendar_rows(body)
    elif label.endswith(" RSS") or source == "cas-sofia" and b"<rss" in body[:2000]:
        rows = rss_rows(source, body, evidence)
    else:
        rows = programme_rows(source, label, markup(body), url)
    found, seen = [], set()
    valid = False
    for title, href, lead, published, event in rows:
        if not title or not href:
            continue
        target = urljoin(url, href)
        if urlsplit(target).netloc != urlsplit(url).netloc or not target.startswith("https://"):
            continue
        link = canonical(target)
        valid = True
        if lead is None or (not urlsplit(link).fragment and
                            re.search(r"\b(?:newsletter|weekly bulletin|monthly round[ -]?up|news digest)\b", title, re.I)):
            continue
        key = listing_key(source, link, title[:400])
        if key in seen or not relevant(source, title, lead):
            continue
        seen.add(key)
        if evidence is not None and lead and lead != title:
            evidence[link] = lead[:6500]
            if original := evidence.get("_originals", {}).get(link):
                evidence.setdefault(original, lead[:6500])
        category = category_for(title)
        if (source in {"byzrev", "byzs", "bmgs"} or label == "Newsletters"
                or source in {"liturgica-byzantino-slavica", "among-the-ruins"} and category == "announcement"):
            category = "publication"
        elif source == "cas-sofia":
            category = "lecture"
        elif source == "nhrf" and "podcast" in title.lower():
            category = "podcast"
        found.append(Entry(source, title[:400], category, link, (lead or title)[:400], published, event))
    if not valid:
        raise CollectionError("No matching publication links on this listing")
    return found


def additional_routes(evidence):
    def locations(source, url):
        # CAS dates in RSS refer to the seminar, not to the announcement.
        if source == "cas-sofia":
            direct = (CAS_EVENTS, url, CAS_CALENDAR, url + "feed/")
            return (cas_calendar.fetch, *direct) if os.environ.get("CAS_SOFIA_CALENDAR_ID") else direct
        if source == "byzs":
            return (url, ISSUES)
        return url

    return tuple((source, label, locations(source, url), partial(parse_listing, source=source, label=label,
                                              url=url, evidence=evidence))
                 for source, label, url in LISTINGS)


class Baselines:
    """Snapshot each listing only on its first successful scheduled read."""

    def __init__(self):
        self.path = Path(os.environ["REVIEW_FILE"]).with_name("source-baselines.json")
        if self.path.is_symlink() or self.path.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
            raise ValueError("Invalid private baseline location")
        self.records = read_json(self.path) if self.path.exists() else {}

    def after_launch(self, key, entries):
        def fingerprint(entry):
            return sha256(listing_key(entry.source, entry.url, entry.title).encode()).hexdigest()
        if key not in self.records:
            self.records[key] = sorted(fingerprint(item) for item in entries)
            return []
        original = set(self.records[key])
        return [item for item in entries if fingerprint(item) not in original]

    def save(self):
        write_json(self.path, self.records)
