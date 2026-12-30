"""Publish the evening digest only after the production reader confirms the release."""
import argparse
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen
from uuid import uuid4
from zoneinfo import ZoneInfo

from .archive import DATA, read_json, write_json
from .slack_channels import classify_stories

WINDOW = DATA / "news-window.json"
API = "https://api.onesignal.com/notifications"
SITE = "https://theconstantinopolitan.com"
SOFIA = ZoneInfo("Europe/Sofia")


def window(previous, slot, before, approved):
    # A single stored UUID covers both windows, retries and reruns on the same Sofia day.
    same_day = previous.get("slot", "")[:10] == slot[:10]
    carry = set(previous["items"]) if same_day else set()
    return {"slot": slot, "id": previous["id"] if same_day else str(uuid4()),
            "items": sorted((carry | (set(approved) - set(before))) & set(approved))}


def visits():
    # Aggregate only. A reporting outage must never hold up publication.
    if not os.getenv("CLOUDFLARE_ANALYTICS_API_TOKEN"):
        return None
    until = datetime.now(timezone.utc).replace(microsecond=0)
    # Web Analytics samples long ranges much more heavily. Add disjoint
    # 24-hour windows in small batches. Never publish a partial total.
    try:
        account = os.environ["CLOUDFLARE_ANALYTICS_ACCOUNT_ID"]
        site = os.environ["CLOUDFLARE_ANALYTICS_SITE_TAG"]
        values = []
        for offset in range(0, 30, 5):
            dates = [(until - timedelta(days=offset + i)).strftime("%Y-%m-%dT%H:%M:%SZ")
                     for i in range(6)]
            groups = "\n".join(
                f'day{i}: rumPageloadEventsAdaptiveGroups(filter: {{siteTag: $site, '
                f'datetime_geq: "{dates[i+1]}", datetime_lt: "{dates[i]}"}} '
                'limit: 1) { sum { visits } }' for i in range(5))
            query = """query Visits($account: String!, $site: String!) {
              viewer { accounts(filter: {accountTag: $account}) {
            """ + groups + " } } }"
            req = Request("https://api.cloudflare.com/client/v4/graphql",
                          data=json.dumps({"query": query, "variables": {"account": account, "site": site}}).encode(),
                          headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_ANALYTICS_API_TOKEN"],
                                   "Content-Type": "application/json"})
            with urlopen(req, timeout=8) as response:
                result = json.load(response)
            if result.get("errors"):
                raise ValueError("Analytics error")
            days = result["data"]["viewer"]["accounts"][0]
            for i in range(5):
                group = days[f"day{i}"]
                if group == []:
                    continue
                value = group[0]["sum"]["visits"]
                if type(value) is not int or value < 0:
                    raise ValueError("Invalid analytics count")
                values.append(value)
        if values:
            return sum(values)
    except (OSError, KeyError, ValueError, TypeError, IndexError):
        pass
    print("::warning::Cloudflare rolling visit count unavailable.")
    return None


def send(batch, app_id, api_key, site_url):
    count = len(batch["items"])
    label = "story" if count == 1 else "stories"
    url = urljoin(site_url.rstrip("/") + "/", "news/")
    payload = {
        "app_id": app_id,
        "filters": [{"field": "tag", "key": "production_news", "relation": "=", "value": "daily"}],
        "ttl": 14400,
        "target_channel": "push",
        "isAnyWeb": True,
        "headings": {"en": "The Constantinopolitan"},
        "contents": {"en": f"{count} new {label} in News"},
        "url": url,
        "idempotency_key": batch["id"],
    }
    request = Request(API, data=json.dumps(payload).encode(), headers={
        "Authorization": f"Key {api_key}",
        "Content-Type": "application/json",
    })
    try:
        with urlopen(request, timeout=30) as response:
            result = json.load(response)
    except HTTPError as error:
        raise SystemExit(f"Browser notification {batch['id']} failed with HTTP {error.code}.") from None
    except (URLError, TimeoutError, ValueError):
        raise SystemExit(f"Browser notification {batch['id']} could not be confirmed.") from None
    if not result.get("id"):
        if "not subscribed" in str(result.get("errors", "")).lower() or result.get("recipients") == 0:
            print("No subscribed production browsers.")
        else:
            raise SystemExit("OneSignal did not confirm the digest.")
    else:
        print(f"OneSignal accepted browser notification for batch {batch['id']}.")



def follower_count(app_id, api_key):
    request = Request(f"https://api.onesignal.com/apps/{app_id}", headers={
        "Authorization": f"Key {api_key}",
    })
    with urlopen(request, timeout=15) as response:
        count = json.load(response)["messageable_players"]
    if type(count) is not int or count < 0:
        raise ValueError("Invalid browser subscription count")
    return count

def public_news():
    request = Request(SITE + "/api/news.json", headers={"User-Agent": "Constantinopolitan-Health/1.0"})
    return urlopen(request, timeout=10)


def digest(batch, now, fetch=public_news, sleep=time.sleep):
    if batch["slot"] != now.strftime("%Y-%m-%dT18:30") or now.hour != 18 or now.minute < 30:
        return None
    if not batch["items"]:
        return None
    for _ in range(32):
        try:
            with fetch() as response:
                if response.headers.get("X-News-Window") == batch["slot"]:
                    # Use the final approved copy, including any desk edits, just as
                    # the public reader does. Keep the whole release in the archive.
                    wanted = set(batch["items"])
                    rows = [row for row in json.load(response) if row["id"] in wanted]
                    if not rows:
                        return None
                    choices = classify_stories([
                        {"title": row["title"], "summary": row.get("summary", ""),
                         "category": row.get("category", "announcement")}
                        for row in rows
                    ])
                    if choices is None:
                        raise SystemExit("Cannot distinguish News from Opportunities. Digest withheld.")
                    ids = sorted(row["id"] for row, choice in zip(rows, choices) if choice["kind"] == "news")
                    return {**batch, "items": ids} if ids else None
        except (OSError, ValueError, KeyError):
            pass
        sleep(8)
    raise SystemExit("No confirmed evening release on production. Digest withheld.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["reserve", "send", "count", "check"])
    args = parser.parse_args()
    if args.action == "check":
        with public_news() as response:
            rows = json.load(response)
            if not isinstance(rows, list) or not rows or not all(r.get("id") for r in rows):
                raise SystemExit("Cannot read production News.")
        print(f"Verified {len(rows)} public stories. Rolling visits: {visits()}.")
    elif args.action == "count":
        print(follower_count(os.environ["PUBLIC_ONESIGNAL_APP_ID"], os.environ["ONESIGNAL_REST_API_KEY"]))
    elif args.action == "reserve":
        before = json.loads(subprocess.check_output(["git", "show", "HEAD:data/slack-review.json"]))
        previous = read_json(WINDOW) if WINDOW.exists() else {}
        batch = window(previous, os.environ["NEWS_SLOT"], before, read_json(DATA / "slack-review.json"))
        batch["visits"] = visits()
        write_json(WINDOW, batch)
    else:
        batch = digest(read_json(WINDOW), datetime.now(SOFIA))
        if batch and datetime.now(SOFIA).hour == 18:
            send(batch, os.environ["PUBLIC_ONESIGNAL_APP_ID"], os.environ["ONESIGNAL_REST_API_KEY"], SITE)
        else:
            print("No new public stories eligible for a digest.")


if __name__ == "__main__":
    main()
