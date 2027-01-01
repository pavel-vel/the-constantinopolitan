import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from protego import Protego

from .references import JLA_METADATA, PAGES, allowed_page


USER_AGENT = "ByzNews"
RESEARCH_HOSTS = {
    "byzantioexplained.substack.com",
    "jondellisola.substack.com",
    "liturgicabyzantinoslavica.substack.com",
}
HOSTS = {
    *RESEARCH_HOSTS,
    "aisees.org",
    "archaeology.org",
    "arkeofili.com",
    "cas.bg",
    "ejournals.uni-muenster.de",
    "ekbmm.gr",
    "visanu.rs",
    "www.agioritikiestia.gr",
    "www.anatolianarchaeology.net",
    "www.cambridge.org",
    "www.degruyterbrill.com",
    "www.eie.gr",
    "www.iae.org.tr",
    "www.mbp.gr",
    "www.medievalists.net",
    "www.northofbyzantium.org",
    "www.orient-mediterranee.com",
    "www.peramuseum.org",
    "aiebnet.gr",
    "byzantinestudies.bogazici.edu.tr",
    "oxfordbyzantinesociety.wordpress.com",
    "www.byzanz-mainz.de",
    "domedieval.org",
    "eastofbyzantium.org",
    "maryjahariscenter.org",
    "dopapers.org",
    "feed.podbean.com",
    "feeds.acast.com",
    "www.dopapers.org",
    "www.doaks.org",
    "public.api.bsky.app",
    "srsb.ro",
    "www.byzantium.ac.uk",
    "byzantium.ac.uk",
    "open.spotify.com",
}


class CollectionError(RuntimeError):
    pass


class VerificationRequired(CollectionError):
    """The publisher returned an interactive check instead of a listing."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def research_request(target, connection):
    # Never attach the credential to a publisher, a redirect or a URL supplied by a feed.
    host, _, token = connection.partition(" ")
    if (not re.fullmatch(r"constantinopolitan-research-rss\.[a-z0-9-]+\.workers\.dev", host)
            or not re.fullmatch(r"[a-f0-9]{64}", token)
            or target.netloc not in RESEARCH_HOSTS or target.path not in {"/robots.txt", "/feed"}
            or target.query or target.fragment):
        raise CollectionError("Invalid Independent Research reader configuration or request")
    name = target.netloc.split(".")[0]
    return Request(f"https://{host}/{name}{target.path}", headers={
        "User-Agent": USER_AGENT + "/1.0", "Authorization": "Bearer " + token,
    })


class Fetcher:
    def __init__(self):
        self.opener = build_opener(NoRedirect())
        self.policies = {}
        self.last_request = {}

    def _request(self, url, *, robots=False, redirects=3):
        target = urlsplit(url)
        # Only the public metadata search is needed. Keep archive.org out of
        # the general list of story hosts the editorial assistant can visit.
        archive_search = (target.netloc == "archive.org"
                          and target.path == ("/robots.txt" if robots else "/advancedsearch.php"))
        issue_metadata = (url == JLA_METADATA or (target.netloc == "api.crossref.org"
                          and target.path == ("/robots.txt" if robots else "/journals/1868-9027/works")))
        chapters = (target.netloc == "api.crossref.org" and target.path == "/works"
                    and re.fullmatch(r"filter=isbn:97[89]\d{10},type:book-chapter&rows=10&select=title,container-title,DOI", target.query))
        original = (target.netloc in PAGES and (allowed_page(target) or robots and target.path == "/robots.txt"))
        if target.scheme != "https" or not (target.netloc.lower() in HOSTS or archive_search or issue_metadata or chapters or original):
            raise CollectionError(f"Destination is outside the configured origins: {url}")

        origin = f"{target.scheme}://{target.netloc}"
        if not robots:
            policy = self._policy(origin)
            if not policy.can_fetch(url, USER_AGENT):
                raise CollectionError(f"robots.txt disallows {url}")
            delay = max(1, policy.crawl_delay(USER_AGENT) or 0)
            rate = policy.request_rate(USER_AGENT)
            if rate is not None and rate.requests:
                delay = max(delay, rate.seconds / rate.requests)
            time.sleep(max(0, delay - (time.monotonic() - self.last_request.get(origin, 0))))

        request = Request(url, headers={
            "User-Agent": f"{USER_AGENT}/1.0 (+https://github.com/pavel-vel/the-constantinopolitan)",
            "Accept": "application/json, application/rss+xml, text/html, text/plain, */*;q=0.1",
        })
        reader = os.environ.get("RESEARCH_READER") if target.netloc in RESEARCH_HOSTS else None
        if reader:
            request = research_request(target, reader)
            redirects = 0
        self.last_request[origin] = time.monotonic()
        limit = 512_000 if robots else 4_000_000
        try:
            with self.opener.open(request, timeout=15) as response:
                body = response.read(limit + 1)
                if len(body) > limit:
                    raise CollectionError(f"Response exceeds {limit:,} bytes at {url}")
                if robots and response.headers.get_content_type() == "text/html":
                    raise CollectionError(f"Expected robots.txt, received HTML at {url}")
                return body
        except HTTPError as error:
            location = error.headers.get("Location")
            if error.code in {301, 302, 303, 307, 308} and location and redirects:
                redirected = urljoin(url, location)
                return self._request(redirected, robots=robots, redirects=redirects - 1)
            if robots and not reader and error.code in {404, 410}:
                return b""
            raise CollectionError(f"HTTP {error.code} at {url}") from error
        except (URLError, OSError) as error:
            raise CollectionError(f"Request failed at {url}: {error}") from error

    def _policy(self, origin):
        if origin not in self.policies:
            self.policies[origin] = Protego.parse(
                self._request(f"{origin}/robots.txt", robots=True).decode("utf-8-sig", "replace")
            )
        return self.policies[origin]

    def get(self, url):
        return self._request(url)
