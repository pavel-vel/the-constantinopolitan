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


JLA = "journal of late antiquity"
JLA_METADATA = ("https://api.crossref.org/journals/1942-1273/works?rows=60&sort=published"
                "&order=desc&select=title,volume,issue,published,DOI,container-title")


def journal_issue(item):
    """Require an issue announcement and a specific edition, never just a journal name."""
    title = item["title"].casefold()
    if item.get("category") not in {"publication", "announcement"} or re.search(
            r"\b(review|interview|call for|cfp|article|lecture|papers|deadline|submission)\b", title):
        return None
    match = re.search(r"\b(?:new|latest|current) issue of (?:the )?(.+?)"
                      r"(?=\s*(?:$|[(,–—:]|\bvol(?:ume)?\b|\d+\.\d+\b))", title)
    if not match:
        return None
    name = " ".join(words(match[1]))
    details = title[match.end():] + " " + item.get("description", "").casefold()
    numbers = set(re.findall(r"\bvol(?:ume)?\.? +(\d{1,3}),? +(?:number|no\.?|issue) +(\d{1,3})\b", details))
    if not numbers:
        numbers = set(re.findall(r"^\s*[(,–—:]?\s*(\d{1,3})\.(\d{1,3})\b", details))
    # JLA began with 1.1 in spring 2008 and publishes a fall number each year.
    # Use only explicit issue labels. A post's own date tells us nothing here.
    if name == JLA:
        for season, year in re.findall(r"\b(spring|fall|autumn) (20\d\d)\b", details):
            if int(year) >= 2008:
                numbers.add((str(int(year) - 2007), "1" if season == "spring" else "2"))
    if name and len(numbers) == 1:
        return name, *numbers.pop()


def issue_contents(fetcher, item):
    """When MUSE is unavailable, use titles from the matching publisher deposit."""
    issue = journal_issue(item)
    if not issue or issue[0] != JLA:
        return ""
    rows = json.loads(fetcher.get(JLA_METADATA))["message"]["items"]
    titles = []
    for row in rows:
        if (row.get("volume") != issue[1] or row.get("issue") != issue[2]
                or not row.get("DOI", "").startswith("10.1353/jla.")
                or JLA not in [name.casefold() for name in row.get("container-title", [])]):
            continue
        title = (row.get("title") or [""])[0].strip()
        if len(words(title)) >= 4 and title not in titles:
            titles.append(title)
    titles.sort(key=lambda t: not t.casefold().startswith("introduction"))
    return "Article titles in this issue (Crossref): " + " / ".join(titles) if titles else ""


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
