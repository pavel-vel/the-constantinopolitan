import json
from datetime import datetime
from functools import partial
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from .archive import Entry, canonical, plain
from .transport import CollectionError, NoRedirect


ACCOUNT_ID = "17841467294392058"
SOURCES = (
    ("byzantine-painting", "byzantinepainting"),
    ("byzantine-painting", "contemporarybyzantinepainting"),
)


def fetch_posts(token, username):
    if not token:
        raise CollectionError("Missing INSTAGRAM_ACCESS_TOKEN.")
    fields = f"business_discovery.username({username}){{username,media.limit(3){{permalink,caption,timestamp}}}}"
    query = urlencode({"fields": fields})
    request = Request(f"https://graph.facebook.com/v27.0/{ACCOUNT_ID}?{query}", headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            return response.read(512_001)
    except HTTPError as error:
        detail = ""
        with error:
            try:
                payload = json.loads(error.read(4096))
                meta_error = payload.get("error", {})
                codes = [meta_error.get(key) for key in ("code", "error_subcode")]
                detail = "".join(f"/{code}" for code in codes if type(code) is int)
            except (ValueError, AttributeError, OSError):
                pass
        raise CollectionError(f"Instagram Graph API returned HTTP {error.code}{detail}") from None
    except (URLError, OSError):
        raise CollectionError("Instagram Graph API request failed") from None


def parse_posts(body, username, source, evidence=None):
    if len(body) > 512_000:
        raise CollectionError("Instagram Graph API response exceeded 512 KB")
    account = json.loads(body)["business_discovery"]
    if account["username"].casefold() != username:
        raise CollectionError("Instagram Graph API returned a different account")
    posts = account["media"]["data"]
    if not isinstance(posts, list):
        raise CollectionError("Instagram Graph API returned an invalid media list")
    for post in posts:
        url = post["permalink"]
        if urlsplit(url).hostname not in {"www.instagram.com", "instagram.com"}:
            raise CollectionError("Instagram Graph API returned an unexpected permalink")
        date = datetime.fromisoformat(post["timestamp"]).date().isoformat()
        caption = (post.get("caption") or "").strip()
        if caption and evidence is not None:
            evidence[canonical(url)] = plain(caption)[:6500]
            # The two painting accounts share a directory entry. Keep the
            # verified handle with the temporary caption for attribution.
            evidence.setdefault("_instagram", {})[canonical(url)] = username
        title = plain(caption.splitlines()[0]) if caption else f"Instagram post by @{username}"
        description = plain(caption) or f"Original Instagram post by @{username}."
        yield Entry(source, title[:159].rstrip() + "…" if len(title) > 160 else title,
                    "announcement", url,
                    description[:399].rstrip() + "…" if len(description) > 400 else description, date)


def instagram_routes(token, evidence=None):
    return tuple(
        (source, f"Instagram @{username}", partial(fetch_posts, token, username),
         partial(parse_posts, username=username, source=source, evidence=evidence))
        for source, username in SOURCES
    )
