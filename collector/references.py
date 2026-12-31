"""Use roundups as leads. Only follow recognised public article/catalogue links."""
from datetime import date
import json
import re
from urllib.parse import urlsplit

from .archive import canonical


PAGES = {
    "press.uchicago.edu": r"/ucp/books/book/[\w/-]+/bo\d+\.html",
    "press.umich.edu": r"/Books/[\w/-]+",
    "brill.com": r"/(?:edcollbook|display/book|display/title|title)/[\w/.-]+",
    "www.degruyterbrill.com": r"/document/doi/10\.1515/[\w.-]+/html",
    "www.cambridge.org": r"/core/(?:books|journals)/[\w/.-]+",
    "muse.jhu.edu": r"/(?:book|issue|article)/\d+",
    "www.jobs.ac.uk": r"/job/[A-Z0-9]+/[\w-]+/?",
    "byzgovag.academyofathens.gr": r"/news/[\w-]+/?",
    "www.news247.gr": r"/[\w-]+/[\w-]+/?",
    "greekreporter.com": r"/\d{4}/\d\d/\d\d/[\w-]+/?",
    "www.reuters.com": r"/[\w/-]+-\d{4}-\d\d-\d\d/?",
}


def allowed_page(target):
    return (target.scheme == "https" and target.netloc in PAGES and not target.query
            and not target.fragment and ".." not in target.path
            and bool(re.fullmatch(PAGES[target.netloc], target.path)))


def original_link(node):
    urls = set()
    for anchor in node.select("a[href]"):
        try:
            address = canonical(anchor["href"])
            if allowed_page(urlsplit(address)):
                urls.add(address)
        except ValueError:
            continue
    return urls.pop() if len(urls) == 1 else None


def article_day(url):
    target = urlsplit(url)
    if target.netloc not in {"www.reuters.com", "greekreporter.com"}:
        return None
    match = re.search(r"(\d{4})[/-](\d\d)[/-](\d\d)/", target.path)
    if match:
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            pass


def words(title):
    return re.findall(r"\w+", title.casefold())


def episode_title(title):
    return words(re.sub(r"^(?:episode\s*)?\d+[.):-]?\s+", "", title, flags=re.I))


def matching_book(title, lead, episode, host):
    """Only match a short catalogue notice with a host discussing their own book."""
    if len(lead) > 320 or re.search(r"\b(?:review|lecture|interview|launch|conference|workshop)\b", lead, re.I):
        return False
    match = re.search(r"\bmy (?:new |recent )?book (.+?),? with ", episode["title"], re.I)
    if not match or len(words(match[1])) < 2:
        return False
    name = re.split(r"[:.]\s*|\s+[–—]\s+", title, maxsplit=1)[0]
    return (words(name) == words(match[1])
            and bool(re.search(r"\bby " + re.escape(host) + r"\b", lead, re.I)))


def chapter_query(isbn):
    return ("https://api.crossref.org/works?filter=isbn:" + isbn
            + ",type:book-chapter&rows=10&select=title,container-title,DOI")


def chapter_titles(fetcher, url, title):
    """De Gruyter e-book DOIs carry the ISBN. Verify both the parent title and DOI."""
    match = re.fullmatch(r"https://www\.degruyterbrill\.com/document/doi/10\.1515/(97[89]\d{10})/html", url)
    if not match:
        return ""
    rows = json.loads(fetcher.get(chapter_query(match[1])))["message"]["items"]
    chapters = []
    for row in rows:
        parent = (row.get("container-title") or [""])[0]
        if not (row.get("DOI", "").startswith("10.1515/" + match[1] + "-")
                and len(words(parent)) >= 2 and words(title)[:len(words(parent))] == words(parent)):
            continue
        name = re.sub(r"^\d+(?=[A-Za-z])", "", (row.get("title") or [""])[0]).strip()
        if len(words(name)) >= 4 and name not in chapters:
            chapters.append(name)
    return "Chapter titles from the publisher’s Crossref records: " + " / ".join(chapters) if chapters else ""
