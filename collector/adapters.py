import json
import re
from datetime import date, datetime, timedelta, timezone
from functools import partial
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit

import feedparser
from bs4 import BeautifulSoup

from .archive import Entry, canonical, plain
from .fetchrss import read_subscription
from .transport import CollectionError


AIEB = "https://aiebnet.gr/"
SPBS = "https://www.byzantium.ac.uk/feed/"
# The History of Byzantium is listed on Podbean but its publisher feeds it via Acast.
PODCASTS = {
    "byzantium-and-friends": (
        "Byzantium & Friends", "https://feed.podbean.com/byzantiumandfriends/feed.xml",
        "https://byzantiumandfriends.podbean.com/e/", "Anthony Kaldellis",
    ),
    "history-of-byzantium": (
        "The History of Byzantium", "https://feeds.acast.com/public/shows/b53d3462-8bc8-46b5-875c-99d8b173ed52",
        "https://shows.acast.com/thehistoryofbyzantium/episodes/", "Robin Pierson",
    ),
}
SRSB = "https://srsb.ro/"
DO_PAPERS = "https://www.dopapers.org/for-readers/current-issue"
DO_MIRROR = "https://www.doaks.org/resources/publications/series/dopapers/for-readers/current-issue"
DO_ARCHIVE = "https://archive.org/advancedsearch.php?" + urlencode({
    "q": "collection:dumbarton-oaks-papers-collection AND mediatype:texts",
    "fl[]": ["identifier", "title", "year", "publisher"],
    "sort[]": ["date desc", "identifier asc"], "rows": 60, "output": "json",
}, doseq=True)
DO_BOOKS = "https://domedieval.org/volumes/byzantine-greek/"
MONTH = r"January|February|March|April|May|June|July|August|September|October|November|December"
ENGLISH_DATE = re.compile(rf"({MONTH})\s+(\d{{1,2}})(?:\s*[–-]\s*\d{{1,2}})?,\s*(\d{{4}})", re.I)
BOOK_DATE = re.compile(rf"\b({MONTH})\s+(\d{{4}})", re.I)
RO_DATE = re.compile(r"\b(\d{1,2}\.\d{1,2}\.\d{4})\b")


def markup(body):
    return BeautifulSoup(body, "html.parser", from_encoding="utf-8")


def text(node):
    return plain(node.get_text(" ", strip=True))


def category_for(title, tags=""):
    value = f"{title} {tags}".casefold()
    if re.search(r"\b(?:calls? for (?:papers|abstracts|proposals|articles)|cfp)\b", value):
        return "call"
    if re.search(r"\b(?:conferenc[ea]|congress|symposium|workshop|colloquium|colloque)\b", value):
        return "conference"
    if re.search(r"\b(?:lecture|seminar|webinar|talk)\b", value):
        return "lecture"
    if re.search(r"\b(?:new publication|new book|book release|new volume|book launch|new issue)\b", value):
        return "publication"
    return "announcement"


def linked_heading(url, title):
    # Text fragments give several records on a single listing page distinct, readable destinations.
    fragment = quote(title, safe="").replace("-", "%2D")
    return f"{url}#:~:text={fragment}"


def display_type(category):
    return {
        "lecture": "Lecture",
        "conference": "Conference or scholarly meeting",
        "publication": "Publication update",
        "call": "Submission call",
        "announcement": "Society announcement",
    }[category]


def checked(entries, channel):
    found = list(entries)
    if not found:
        raise CollectionError(f"No usable entries found in {channel}. Check the feed or page structure.")
    return found


def aieb_home(body):
    for heading in markup(body).select("h3.premium-dual-header-first-header"):
        subject = heading.select_one(".premium-dual-header-first-span")
        detail = heading.select_one(".premium-dual-header-second-header")
        if not subject or not detail or "International Congress of Byzantine Studies" not in text(subject):
            continue
        title = text(subject)
        place_and_date = text(detail).replace("Αthens", "Athens")
        match = re.search(rf"(\d{{1,2}})\s*(?:[–-]\s*\d{{1,2}})?\s+({MONTH})\s+(\d{{4}})", place_and_date)
        event = None
        if match:
            event = datetime.strptime(" ".join(match.groups()), "%d %B %Y").date().isoformat()
        yield Entry("aieb", title, "conference", linked_heading(AIEB, title),
                    f"AIEB’s international congress. {place_and_date}.", event=event)


def remember_feed_text(evidence, url, item):
    if evidence is None:
        return
    parts = [piece.get("value", "") for piece in item.get("content", [])]
    parts.append(item.get("summary", ""))
    body = text(BeautifulSoup(max(parts, key=len), "html.parser"))
    if body:
        evidence[canonical(url)] = body[:6500]


def spbs_rss(body, evidence=None):
    feed = feedparser.parse(body)
    for item in feed.entries:
        title = plain(BeautifulSoup(item.get("title", ""), "html.parser").get_text(" ", strip=True))
        link = item.get("link", "")
        published = item.get("published_parsed")
        if not title or urlsplit(link).hostname not in {"www.byzantium.ac.uk", "byzantium.ac.uk"} or not published:
            continue
        tags = [tag.get("term", "") for tag in item.get("tags", [])]
        category = category_for(title, " ".join(tags))
        description = f"{display_type(category)} from the Society for the Promotion of Byzantine Studies."
        specifics = [
            tag for tag in tags if 5 <= len(tag) <= 56
            and tag.casefold() not in title.casefold()
            and tag not in {"SPBS", "SPBS news", "Byzantine Studies"}
        ]
        if specifics:
            description += f" Topics include {', '.join(specifics[:2])}."
        remember_feed_text(evidence, link, item)
        yield Entry("spbs", title, category, link, description, date(*published[:3]).isoformat())


def podcast_minutes(duration):
    # Podbean uses seconds. Acast uses M:SS or H:MM:SS.
    if not re.fullmatch(r"\d{1,7}(?::[0-5]\d){0,2}", duration):
        return 0
    seconds = 0
    for part in duration.split(":"):
        seconds = seconds * 60 + int(part)
    return round(seconds / 60) if seconds >= 60 else 0


def podcast_rss(body, source="byzantium-and-friends", *, today=None, evidence=None):
    name, _, prefix, host = PODCASTS[source]
    feed = feedparser.parse(body)
    if feed.feed.get("title") != name:
        raise CollectionError(f"Podcast feed does not identify itself as {name}.")
    valid = False
    for item in feed.entries:
        # Keep the publisher's episode page. Never use an enclosure, share ID or show homepage.
        link = item.get("link", "").split("#", 1)[0].split("?", 1)[0]
        published = item.get("published_parsed")
        if not published or not link.startswith(prefix) or not re.fullmatch(r"[^/\s\\]+/?", link[len(prefix):]):
            continue
        title = text(BeautifulSoup(item.get("title", ""), "html.parser"))
        if not title or len(title) > 400:
            continue
        day = date(*published[:3])
        valid = True
        # The News archive starts in December 2026. A quiet show is still a working feed.
        if today and not date(2026, 12, 1) <= day <= today:
            continue
        parts = [item.get("summary", ""), *(p.get("value", "") for p in item.get("content", []))]
        notes = max((text(BeautifulSoup(value, "html.parser")) for value in parts), key=len)
        notes = re.sub(r"\s*Hosted on Acast\.\s*See acast\.com/privacy for more information\.\s*$", "", notes)
        if evidence is not None and notes:
            evidence[canonical(link)] = notes[:6500]
        guest = re.match(r"A conversation with ([^(.]{1,90}?)\s*(?:\(|\babout\b|\bon\b)", notes)
        speaker = plain(guest[1]).split(", ")[0].rstrip(",") if guest else ""
        description = f"{host} in conversation with {speaker}." if speaker else f"Hosted by {host}."
        minutes = podcast_minutes(item.get("itunes_duration", ""))
        if minutes:
            description += f" {minutes} min."
        yield Entry(source, title, "podcast", link, description, day.isoformat())
    if not valid:
        raise CollectionError(f"No usable entries found in the {name} podcast feed.")


def srsb_events(body):
    url = f"{SRSB}events/"
    page = markup(body)
    for widget in page.select(".elementor-text-editor"):
        lines = widget.find_all("p", recursive=False)
        if len(lines) < 2:
            continue
        label = text(lines[0])
        title = re.sub(r"^(?:International|(?:First|Second|Third) Annual) Conference\s+", "", label, flags=re.I)
        timing = ENGLISH_DATE.search(text(lines[1]))
        if title == label or not timing:
            continue
        event = datetime.strptime(" ".join(timing.groups()), "%B %d %Y").date().isoformat()
        _, _, location = text(lines[1]).partition("|")
        programme = widget.find("a", href=True, string=re.compile("Programme", re.I))
        link = urljoin(url, programme["href"]) if programme else linked_heading(url, title)
        description = f"SRSB conference in {plain(location)}." if location else "Conference organized by SRSB."
        yield Entry("srsb", title, "conference", link, description, event=event)

    for heading in page.select("h2.elementor-heading-title"):
        header = text(heading)
        timing = RO_DATE.search(header)
        if not timing or "|" not in header:
            continue
        row = heading.find_parent(class_="elementor-row")
        subject = row.select_one(".elementor-text-editor h2, .elementor-text-editor h3") if row else None
        if not subject or not text(subject):
            continue
        title = text(subject)
        speaker = plain(header.split("|", 1)[0])
        event = datetime.strptime(timing[1], "%d.%m.%Y").date().isoformat()
        details = subject.find("a", href=True)
        link = urljoin(url, details["href"]) if details else linked_heading(url, title)
        platform = " on Zoom" if "Zoom" in header else ""
        yield Entry("srsb", title, "lecture", link, f"Lecture by {speaker}{platform} in the SRSB series.", event=event)


def srsb_volumes(body, series, url):
    for heading in markup(body).select("h2.elementor-heading-title"):
        volume = text(heading)
        if not re.match(r"(?:(?:New|Old) series,\s*)?vol\.\s", volume, re.I):
            continue
        year = re.search(r"\b(\d{4})$", volume)
        if not year:
            continue
        title = f"{series}, {volume}"
        description = "Volume in the Romanian Society for Byzantine Studies’ publication series."
        yield Entry("srsb", title, "publication", linked_heading(url, volume), description, year[1])


def archived_papers(body):
    # The journal links each article to its own record in this collection.
    # Require corroborating records for the newest year, never a back issue.
    try:
        docs = json.loads(body)["response"]["docs"]
    except (ValueError, KeyError, TypeError) as error:
        raise CollectionError("Invalid Dumbarton Oaks Papers metadata") from error
    if not docs or not isinstance(docs, list) or not all(isinstance(d, dict) for d in docs):
        raise CollectionError("Missing Dumbarton Oaks Papers records")
    year = str(docs[0].get("year"))  # The search sorts by publication date, newest first.
    articles = {}
    volumes = set()
    for doc in docs:
        if str(doc.get("year")) != year:
            continue
        match = re.fullmatch(r"DOP([1-9]\d*)_(\d+)_\S+", str(doc.get("identifier")))
        if (match and doc.get("publisher") == "Washington, DC: Dumbarton Oaks, Trustees for Harvard University"
                and isinstance(doc.get("title"), str) and doc["title"].strip()):
            volumes.add(match[1])
            articles[int(match[2])] = plain(doc["title"])
    if (not re.fullmatch(r"[1-9]\d{3}", year) or len(volumes) != 1
            or 1 not in articles or len(set(articles.values())) < 2):
        raise CollectionError("Cannot verify the latest Dumbarton Oaks Papers volume")
    return volumes.pop(), year, [articles[n] for n in sorted(articles)]


def do_papers(body, evidence=None):
    if body.lstrip().startswith(b"{"):
        volume, year, articles = archived_papers(body)
    else:
        page = markup(body)
        for heading in page.select("h1"):
            match = re.fullmatch(r"Volume\s+([1-9]\d*)\s+\(([1-9]\d{3})\)", text(heading), re.I)
            if match:
                volume, year = match.groups()
                break
        else:
            return
        articles = [text(node) for node in page.select("#content p > strong:first-child")]

    # All three sources must produce the same archive ID and Slack decision.
    label = f"Volume {volume} ({year})"
    title = f"Dumbarton Oaks Papers, {label}"
    url = linked_heading(DO_PAPERS, label)
    if evidence is not None and articles:
        evidence[url] = title + ". Articles include " + " / ".join(articles)
    yield Entry("doaks", title, "publication", url,
                "Annual journal issue with research articles in Byzantine Studies.", year)


def do_books(body):
    for item in markup(body).select("li.acf-rpw-li"):
        link = item.select_one("h3 a[href]")
        meta = item.select_one(".metacard")
        if not link or not meta or not text(link):
            continue
        details = text(meta)
        published = BOOK_DATE.search(details)
        if published:
            month = datetime.strptime(" ".join(published.groups()), "%B %Y").strftime("%Y-%m")
            volume = re.search(r"\bVolume\s*\|\s*(\d+)", details)
            suffix = f" Volume {volume[1]}." if volume else ""
            yield Entry("doaks", text(link), "publication", urljoin(DO_BOOKS, link["href"]),
                        f"Byzantine Greek text and English translation in the Dumbarton Oaks Medieval Library.{suffix}",
                        month)


def bluesky_url(actor):
    return "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?" + urlencode({
        "actor": actor,
        "filter": "posts_no_replies",
        "limit": 35,
    })


JAHARIS_ACTOR = "mjcbac.bsky.social"


# Match each public handle to its immutable account ID. New routes start on
# the handover date so historical posts never flood the editorial queue.
BLUESKY_FEEDS = (
    ("doaks", "dumbartonoaks.bsky.social", "did:plc:p2p6ghmfxcmfcjbujbrhe4d5"),
    ("byzantine-legacy", "thebyzantinelegacy.bsky.social", "did:plc:bdasdzocayjgqdm7yv7zcfsy"),
    ("spbs", "spbsuk.bsky.social", "did:plc:uyqbzl4ms6xbuuty2fpcyv5l"),
)
BLUESKY_START = "2026-12-26"


def observe_post(stats, created):
    if stats is not None:
        stamp = created.astimezone(timezone.utc).isoformat()
        stats["newest_post"] = max(stats.get("newest_post", ""), stamp)


def bluesky(body, actor, source, evidence=None, *, did=None, since=None, stats=None):
    posts = json.loads(body).get("feed")
    if not isinstance(posts, list) or not posts:
        raise CollectionError(f"Missing posts from the public feed for {actor}")
    for item in posts:
        if item.get("reason"):  # repost or pinned item
            continue
        post = item.get("post", {})
        author = post.get("author", {})
        record = post.get("record", {})
        if record.get("reply"):
            continue
        uri = post.get("uri", "")
        if did and (author.get("did") != did or author.get("handle") != actor or
                    not re.fullmatch(rf"at://{re.escape(did)}/app\.bsky\.feed\.post/[a-zA-Z0-9._~:-]+", uri)):
            raise CollectionError(f"Unverified Bluesky post for {actor}.")
        if author.get("handle") != actor:
            continue
        if not record.get("createdAt") or not uri:
            raise CollectionError(f"Incomplete post from {actor}.")
        created = datetime.fromisoformat(record["createdAt"])
        if not created.tzinfo:
            raise CollectionError("Missing timezone on Bluesky post.")
        observe_post(stats, created)
        published = created.astimezone(timezone.utc).date().isoformat()
        content = record.get("text", "").strip()
        if not content or (since and published < since):
            continue
        external = record.get("embed", {}).get("external", {})
        external_url = external.get("uri", "")
        links = [external_url] + [feature.get("uri", "") for facet in record.get("facets", [])
                                  for feature in facet.get("features", [])]
        subject = plain(content.splitlines()[0])
        post_url = f"https://bsky.app/profile/{actor}/post/{uri.rsplit('/', 1)[-1]}"
        if source == "mary-jaharis-center":
            # Discover through the Center's account. Only deliver its own articles.
            official = next((url for url in links if isinstance(url, str) and re.fullmatch(
                r"https://(?:www[.])?maryjahariscenter[.]org/(?:blog|events|news)/[A-Za-z0-9_-]+/?(?:[?][^#\s]*)?",
                url)), None)
            if not official:
                continue
            label = external.get("title", "") if official == external_url else ""
            title = plain(label.split(" | Mary Jaharis Center")[0]) or subject
            external_url = canonical(official)
            if evidence is not None:
                evidence[external_url] = plain(content + " " + (external.get("description") or ""))[:6500]
            category = category_for(title, subject)
            if subject.lower().startswith(("call for contributors:", "call for participants:")):
                category = "call"
            yield Entry(source, title, category, external_url,
                        "Update shared by the Mary Jaharis Center.", published)
            continue

        # Dumbarton Oaks also runs unrelated garden and Pre-Columbian programmes.
        if source == "doaks" and not re.search(
                r"\b(?:byzant\w*|constantinop\w*|late antiq\w*|eastern roman|dumbarton oaks papers)\b",
                content + " " + (external.get("title") or ""), re.I):
            continue
        # The Society also publishes an RSS feed. Prefer the same canonical
        # article so a single announcement gets one Slack decision.
        url = post_url
        if source == "spbs":
            url = next((canonical(link) for link in links if isinstance(link, str)
                        and re.fullmatch(r"https://(?:www\.)?byzantium\.ac\.uk/[\w-]+/[^\s]*", link)), url)
        headline = re.split(r"(?<!\bSt\.)(?<!\br\.)(?<=[.!?])\s+", subject, maxsplit=1)[0].strip()
        if len(headline) > 160:
            headline = headline[:159].rsplit(" ", 1)[0] + "…"
        if evidence is not None:
            # Only the public caption, never images, replies or quoted posts.
            # Keep richer evidence when an official article already arrived.
            evidence.setdefault(url, plain(content)[:6500])
        yield Entry(source, headline, category_for(content), url, "Original Bluesky post.", published)


FACEBOOK_FEEDS = (
    ("byzantine-time-traveller", "ByzantineTimeTraveller"),
    ("history-of-byzantium", "100064404620975"),
    ("hidden-face-of-istanbul", "thehiddenfaceofistanbul"),
)


def facebook_link(item, page, page_id):
    """Keep author identity when normalizing posts, media and story aliases."""
    link = urlsplit(item.get("link", ""))
    if link.scheme != "https" or link.netloc not in {"facebook.com", "m.facebook.com", "www.facebook.com"}:
        return None
    base = "https://www.facebook.com"
    path = link.path.rstrip("/")
    page_path = rf"/(?:{re.escape(page)}|{re.escape(page_id)})"
    query = parse_qs(link.query, keep_blank_values=True)
    identity = re.fullmatch(r"(\d+)_([A-Za-z0-9]+)", item.get("id", ""))
    # A provider GUID can use a separate Facebook ID namespace. The
    # verified author path takes precedence for normal posts.
    if match := re.fullmatch(page_path + r"/posts/([A-Za-z0-9]+)", path, re.I):
        return f"{base}/{page}/posts/{match[1]}"
    if "id" in query and query["id"] not in ([page_id], [page]):
        return None
    if path in {"/permalink.php", "/story.php"} and "id" in query:
        ids = query.get("story_fbid", [])
        if len(ids) == 1 and re.fullmatch(r"[A-Za-z0-9]+", ids[0]):
            return f"{base}/{page}/posts/{ids[0]}"
    # A photo fbid is a media ID, not necessarily a post ID. Only a
    # page-bound GUID lets us merge with the corresponding /posts/ URL.
    media = None
    if path in {"/photo", "/photo.php"}:
        ids = query.get("fbid", [])
        if len(ids) == 1 and re.fullmatch(r"\d+", ids[0]):
            media = f"{base}/photo/?fbid={ids[0]}"
    elif match := re.fullmatch(page_path + r"/(photos|videos)/(?:a\.\d+/)?(\d+)", path, re.I):
        media = (f"{base}/photo/?fbid={match[2]}" if match[1].lower() == 'photos'
                 else f"{base}/{page}/videos/{match[2]}")
    elif re.fullmatch(r"/reel/\d+", path):
        media = base + path
    if media and identity and identity[1] == page_id:
        return f"{base}/{page}/posts/{identity[2]}"
    return media


def facebook_rss(subscription, source, page, evidence=None, stats=None):
    body, page_id = subscription
    # Don't re-queue pre-migration posts. New subscriptions start in December.
    since = (2026, 12, 1, 0, 0, 0) if source == "hidden-face-of-istanbul" else (2026, 12, 22, 16, 20, 0)
    feed = feedparser.parse(body)
    origin = urlsplit(feed.feed.get("link", ""))
    if (origin.scheme != "https" or origin.netloc not in {"facebook.com", "www.facebook.com", "m.facebook.com"}
            or origin.path.strip("/").casefold() not in {page.casefold(), page_id}):
        raise CollectionError("The Facebook feed belongs to a different page.")
    if stats is not None:
        stamp = feed.feed.get("updated_parsed") or feed.feed.get("published_parsed")
        stats["snapshot"] = datetime(*stamp[:6], tzinfo=timezone.utc).isoformat() if stamp else None
        stats["skipped"] = len(feed.entries)
    valid = False
    for item in feed.entries:
        url = facebook_link(item, page, page_id)
        published = item.get("published_parsed")
        if not url or not published:
            continue
        title = text(BeautifulSoup(item.get("title", ""), "html.parser"))
        # Only the author's caption belongs in the evidence and headline.
        captions = []
        for raw in [item.get("summary", ""), *(p.get("value", "") for p in item.get("content", []))]:
            summary = BeautifulSoup(raw, "html.parser")
            for credit in summary.select('span:has(a[href^="https://fetchrss.com/feedLink"]), script, aside, footer'):
                credit.decompose()
            captions.append(text(summary))
        caption = max(captions, key=len)
        if re.fullmatch(r"(?:Photos?|Videos?) from .+['’]s post", title, re.I) or not title:
            title = re.split(r"\s+#\w", caption, maxsplit=1)[0].strip()
        if not title:
            continue
        valid = True
        if stats is not None:
            stats["skipped"] -= 1
        observe_post(stats, datetime(*published[:6], tzinfo=timezone.utc))
        if published[:6] < since:
            continue
        if evidence is not None and caption:
            evidence[canonical(url)] = caption[:6500]
        yield Entry(source, title[:400], "announcement", url,
                    "Original Facebook post.", date(*published[:3]).isoformat())
    if not valid:
        raise CollectionError("No matching Facebook posts. Check the subscription and page ID.")


OXFORD = "https://oxfordbyzantinesociety.wordpress.com/feed/"
BOGAZICI = "https://byzantinestudies.bogazici.edu.tr/en/events_all"
MAINZ = "https://www.byzanz-mainz.de/en/news"


EAST = "https://eastofbyzantium.org/upcoming-events/"
JAHARIS = "https://maryjahariscenter.org/events"


def east_events(body, today, evidence=None):
    """The Mary Jaharis Center co-organizes East of Byzantium."""
    soup = markup(body)
    recognized = 0
    for heading in soup.select(".entry > h3"):
        if "east of byzantium" not in text(heading).casefold():
            continue
        block = []
        for element in heading.find_next_siblings():
            if element.name in {"h3", "figure"}:
                break
            block.append(element)
        title = next((text(t) for t in block if t.name == "h4"), "")
        timing = next((text(t) for t in block if t.name == "h5"), "")
        url = next((a['href'] for t in block for a in t.select("a[href]")
                    if a['href'].startswith(EAST) and len(a['href']) > len(EAST)), "")
        dates = [datetime.strptime(m[0], "%B %d, %Y").date() for m in ENGLISH_DATE.finditer(
            re.sub(r"(\d{1,2})[–-]\d{1,2},", r"\1,", timing))]
        if not title or not dates or not url:
            raise CollectionError("Unrecognized East of Byzantium session.")
        recognized += 1
        future = [when for when in dates if when >= today]
        if not future:
            continue
        if evidence is not None:
            evidence[canonical(url)] = " ".join(text(t) for t in [heading, *block])[:6500]
        yield Entry("mary-jaharis-center", title, category_for(text(heading)), url,
                    "Event in the East of Byzantium series co-organized by the Mary Jaharis Center.",
                    event=min(future).isoformat())
    if not recognized and not re.search(r"no (?:upcoming )?events|check back (?:in|for)", text(soup), re.I):
        raise CollectionError("The East of Byzantium listings changed.")


def jaharis_events(body, today, evidence=None):
    """Accept dated first-party listings only, never the deadline sidebar."""
    soup = markup(body)
    seen = set()
    for a in soup.select('a[href*="/events/"]'):
        url = urljoin(JAHARIS, a['href']).rstrip('/')
        if not re.fullmatch(re.escape(JAHARIS) + r'/[a-zA-Z0-9-]+', url) or url in seen:
            continue
        if not text(a) or not a.find_parent(["h1", "h2", "h3", "h4"]):
            continue
        for parent in list(a.parents)[:5]:
            if len({x['href'] for x in parent.select('a[href*="/events/"]')
                    if '/category/' not in x['href']}) != 1:
                break
            date_label = re.search(r"\b([A-Z][a-z]{2,8} \d{1,2}, 20\d\d)\b", text(parent))
            if date_label:
                fmt = "%b" if date_label[1][3] == ' ' else "%B"
                when = datetime.strptime(date_label[1], fmt + " %d, %Y").date()
                seen.add(url)
                if when >= today:
                    if evidence is not None:
                        evidence[url] = text(parent)[:6500]
                    yield Entry("mary-jaharis-center", text(a), "lecture", url,
                                "Event listed by the Mary Jaharis Center.", event=when.isoformat())
                break
    if not seen and not re.search(r"no (?:upcoming )?events", text(soup), re.I):
        raise CollectionError("No recognizable Mary Jaharis event listings.")


def bulletin_notices(html):
    """Split only bold standalone headings, leaving paragraphs with their notice."""
    section = False
    current = []
    for p in BeautifulSoup(html, "html.parser").select("p, h2, h3, h4"):
        line = text(p).replace("\u200b", "").strip()
        if not line:
            continue
        if re.match(r"^\d[.)]\s*(?:NEWS AND EVENTS|CALLS? FOR PAPERS|JOBS AND)", line, re.I):
            if len(current) > 1:
                yield current
            current = []
            section = True
            continue
        if not section:
            continue
        bold = p.find(["strong", "b"])
        if (p.name != "p" or (bold and text(bold) == text(p))) and 10 <= len(line) <= 300:
            if current and len(current) == 1:
                current.append(line)
                continue
            if len(current) > 1:
                yield current
            current = [line]
        elif current:
            current.append(line)
    if len(current) > 1:
        yield current


def oxford_bulletins(body, evidence=None):
    for item in feedparser.parse(body).entries:
        link = item.get("link", "")
        published = item.get("published_parsed")
        title = text(BeautifulSoup(item.get("title", ""), "html.parser"))
        if title and published and urlsplit(link).hostname == urlsplit(OXFORD).hostname:
            link = canonical(link)
            day = date(*published[:3]).isoformat()
            notices = []
            # Do not replay announcements in bulletins already reviewed as one link.
            if day >= "2026-12-23" and "byzness" in title.casefold():
                html = (item.get("content") or [{}])[0].get("value") or item.get("summary", "")
                notices = list(bulletin_notices(html))
            if not notices:
                remember_feed_text(evidence, link, item)
                yield Entry("oxford-byzantine-society", title, "announcement", link,
                            "Weekly bulletin from the Oxford University Byzantine Society.", day)
                continue
            for notice in notices:
                # A browser text fragment keeps every notice anchored to its
                # source without harvesting login, Zoom or tracking URLs.
                target = linked_heading(link.split('#')[0], notice[0])
                if evidence is not None:
                    evidence[target] = " ".join(notice)[:6500]
                yield Entry("oxford-byzantine-society", notice[0], category_for(notice[0]), target,
                            "Weekly bulletin from the Oxford University Byzantine Society.", day)


def bogazici_events(body, today):
    for item in markup(body).select(".events-list-spec > li"):
        subject = item.select_one("h3.query-title")
        link = item.select_one(".activities-step__list-right a[href]")
        parts = item.select(".activities-step__list-calendar .number, .activities-step__list-calendar .month")
        if not subject or not text(subject) or not link or len(parts) != 3:
            continue
        url = urljoin(BOGAZICI, link["href"])
        if urlsplit(url).hostname != urlsplit(BOGAZICI).hostname or not urlsplit(url).path.startswith("/en/events/"):
            continue
        event = datetime.strptime(" ".join(map(text, parts)), "%d %B %Y").date()
        if event >= today - timedelta(days=30):
            title = text(subject)
            yield Entry("bogazici-byzantine-studies", title, category_for(title), url,
                        "Event from the Byzantine Studies Research Center at Boğaziçi University.",
                        event=event.isoformat())


def mainz_news(body):
    for item in markup(body).select(".news-list-item h2"):
        link = item.select_one('a[href^="/en/news/details/"]')
        if not link or not text(link):
            continue
        timing = item.select_one(".news-list-date")
        match = RO_DATE.search(text(timing)) if timing else None
        published = datetime.strptime(match[0], "%d.%m.%Y").date().isoformat() if match else None
        title = text(link)
        yield Entry("mainz-sciencecampus-byzantium", title, category_for(title), urljoin(MAINZ, link["href"]),
                    "News from Leibniz ScienceCampus Byzantium in Mainz and Frankfurt.", published)


def routes(today, evidence=None):
    from .expanded import additional_routes
    return (
        ("oxford-byzantine-society", "Weekly bulletin RSS", OXFORD, partial(oxford_bulletins, evidence=evidence)),
        ("bogazici-byzantine-studies", "Recent and upcoming events", BOGAZICI, partial(bogazici_events, today=today)),
        ("mainz-sciencecampus-byzantium", "News listings", MAINZ, mainz_news),
        ("aieb", "Congress announcements", AIEB, aieb_home),
        ("mary-jaharis-center", "Official notices via Bluesky", bluesky_url(JAHARIS_ACTOR),
         partial(bluesky, actor=JAHARIS_ACTOR, source="mary-jaharis-center", evidence=evidence)),
        ("mary-jaharis-center", "East of Byzantium", EAST, partial(east_events, today=today, evidence=evidence)),
        ("mary-jaharis-center", "Center events", JAHARIS, partial(jaharis_events, today=today, evidence=evidence)),
        ("spbs", "News RSS", SPBS, partial(spbs_rss, evidence=evidence)),
        ("srsb", "Event listings", f"{SRSB}events/",
         lambda body: (entry for entry in srsb_events(body) if entry.event >= f"{today.year - 1}-01-01")),
        ("srsb", "Journal volumes", f"{SRSB}ebpb/",
         lambda body: srsb_volumes(body, "Études byzantines et post-byzantines", f"{SRSB}ebpb/")),
        ("srsb", "Supplement volumes", f"{SRSB}sebpb/",
         lambda body: srsb_volumes(body, "Supplementa Études byzantines et post-byzantines", f"{SRSB}sebpb/")),
        ("doaks", "Current journal issue", (DO_PAPERS, DO_MIRROR, DO_ARCHIVE),
         partial(do_papers, evidence=evidence)),
        ("doaks", "Byzantine Greek catalog", DO_BOOKS, do_books),
    ) + tuple(
        (source, "Podcast RSS", details[1], partial(podcast_rss, source=source, today=today, evidence=evidence))
        for source, details in PODCASTS.items()
    ) + tuple(
        (source, "Bluesky", bluesky_url(actor),
         partial(bluesky, actor=actor, source=source, did=did, since=BLUESKY_START, evidence=evidence))
        for source, actor, did in BLUESKY_FEEDS
    ) + tuple(
        (source, "Facebook RSS", partial(read_subscription, source),
         partial(facebook_rss, source=source, page=page, evidence=evidence))
        for source, page in FACEBOOK_FEEDS
    ) + additional_routes(evidence)
