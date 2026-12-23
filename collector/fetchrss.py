"""Read only the publication's subscribed Facebook XML feeds."""

import json
import os
import re
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from .transport import CollectionError, NoRedirect, USER_AGENT


def subscription(source):
    try:
        if source == "doaks" and os.environ.get("FETCHRSS_DOAKS_URL"):
            feed = {"url": os.environ["FETCHRSS_DOAKS_URL"], "page_id": "1176888198441677"}
        else:
            feed = json.loads(os.environ["FETCHRSS_FEEDS"])[source]
        url, page_id = feed["url"], feed["page_id"]
    except (ValueError, KeyError, TypeError):
        raise CollectionError("Missing or invalid FETCHRSS_FEEDS subscription.") from None
    if not (isinstance(url, str) and re.fullmatch(
            r"https://fetchrss\.com/feed/[a-zA-Z0-9_-]{10,100}\.rss", url)
            and isinstance(page_id, str) and re.fullmatch(r"[0-9]{5,22}", page_id)):
        raise CollectionError("Invalid FetchRSS feed address or Facebook page ID.")
    return url, page_id


def read_subscription(source):
    url, page_id = subscription(source)
    request = Request(url, headers={
        "User-Agent": f"{USER_AGENT}/1.0 (+https://theconstantinopolitan.com)",
        "Accept": "application/rss+xml, application/xml, text/xml",
    })
    # Feed URLs belong to the subscriber. Never follow redirects or log the URL.
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            data = response.read(4_000_001)
            if len(data) > 4_000_000:
                raise CollectionError("FetchRSS response is too large.")
            if response.headers.get_content_type() == "text/html":
                raise CollectionError("FetchRSS returned a web page. Check the subscription.")
            return data, page_id
    except HTTPError as exc:
        raise CollectionError(f"FetchRSS HTTP {exc.code}. Check the subscription.") from None
    except (HTTPException, OSError, URLError):
        raise CollectionError("Could not read the FetchRSS subscription.") from None
