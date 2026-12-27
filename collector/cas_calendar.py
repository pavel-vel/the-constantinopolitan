"""Read only CAS Sofia's public, subscribed calendar with an API key."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.client import HTTPException
import json
import logging
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from .archive import plain
from .transport import CollectionError, NoRedirect

SOFIA = ZoneInfo("Europe/Sofia")
MAX_SIZE = 2_000_000


@dataclass(frozen=True)
class Calendar:
    rows: list


def shortlink(number):
    # The same WordPress post number appears in the calendar UID and the
    # publisher's rel=shortlink. Calendar API responses omit the original URL.
    if not re.fullmatch(r"[1-9]\d{0,11}", str(number), re.ASCII):
        raise CollectionError("Invalid CAS event number")
    return f"https://cas.bg/en/?p={number}"


def from_uid(uid):
    match = re.fullmatch(r"(\d+)-\d+-\d+@cas\.bg", uid, re.ASCII)
    if not match:
        raise CollectionError("Unexpected CAS seminar UID")
    return shortlink(match[1])


def parse(data):
    if data.get("summary") != "CAS" or not isinstance(data.get("items"), list):
        raise CollectionError("Expected the public CAS events calendar")
    if data.get("nextPageToken"):
        raise CollectionError("Incomplete CAS calendar page")
    rows = []
    for item in data["items"]:
        if item.get("status") == "cancelled":
            continue
        link = from_uid(item["iCalUID"])
        title = plain(item["summary"])
        if not title:
            raise CollectionError("Missing CAS event title")
        start = item["start"]
        if "dateTime" in start:
            stamp = datetime.fromisoformat(start["dateTime"])
            if not stamp.tzinfo:
                raise CollectionError("Missing CAS event time zone")
            local = stamp.astimezone(SOFIA)
            when = local.strftime("%d %B %Y at %H:%M (Sofia time)")
        else:
            local = datetime.strptime(start["date"], "%Y-%m-%d")
            when = local.strftime("%d %B %Y")
        description = BeautifulSoup(item.get("description", ""), "html.parser").get_text(" ", strip=True)
        lead = plain(f"{title} · {when}. {item.get('location', '')} {description}")
        rows.append((title, link, lead, None, local.date().isoformat()))
    return Calendar(rows)


def fetch():
    calendar = os.environ.get("CAS_SOFIA_CALENDAR_ID", "").strip()
    key = os.environ.get("GOOGLE_CALENDAR_API_KEY", "").strip()
    if not re.fullmatch(r"[a-z0-9]+@import\.calendar\.google\.com", calendar) or not key:
        raise CollectionError("Check CAS calendar configuration")
    today = datetime.now(SOFIA).replace(hour=0, minute=0, second=0, microsecond=0)
    query = urlencode({
        "singleEvents": "true", "timeZone": SOFIA.key, "timeMin": today.isoformat(),
        "timeMax": (today + timedelta(days=366)).isoformat(), "maxResults": 250,
        "fields": "summary,nextPageToken,items(iCalUID,status,summary,start,description,location)",
    })
    url = "https://www.googleapis.com/calendar/v3/calendars/" + quote(calendar, safe="") + "/events?" + query
    try:
        # Only the public Calendar API sees the key. Never send it to source URLs.
        with build_opener(NoRedirect()).open(Request(url, headers={"X-Goog-Api-Key": key}), timeout=14) as res:
            body = res.read(MAX_SIZE + 1)
        if len(body) > MAX_SIZE:
            raise CollectionError("CAS calendar response too large")
        result = parse(json.loads(body))
    except HTTPError as exc:
        exc.close()
        raise CollectionError(f"Calendar API returned HTTP {exc.code}") from None
    except (URLError, OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise CollectionError(f"Could not read CAS subscription ({type(exc).__name__})") from None
    logging.info("CAS Sofia public calendar: %d upcoming listings before filtering", len(result.rows))
    return result
