"""Reserve and send one browser alert for a batch of newly collected links."""

import argparse
import json
import os
import subprocess
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from .archive import DATA, read_json, write_json

BATCHES = DATA / "push-batches.json"
API = "https://api.onesignal.com/notifications"
DAILY_LIMIT = 2


def reserve(batches, old_items, new_items, day, run_id):
    if any(batch["run"] == run_id for batch in batches):
        return batches
    if sum(batch["day"] == day for batch in batches) >= DAILY_LIMIT:
        return batches
    old_ids = {item["id"] for item in old_items}
    ids = []
    for item in new_items:
        if item["id"] in old_ids or (item["published"] or item["first_seen"]) < "2026":
            continue
        host = urlsplit(item.get("url", "")).hostname or ""
        if host in {"bsky.app", "bsky.social"} or host.endswith((".bsky.app", ".bsky.social")):
            continue
        ids.append(item["id"])
    if not ids:
        return batches
    return [*batches, {"id": str(uuid4()), "day": day, "run": run_id, "items": ids}]


def send(batch, app_id, api_key, site_url):
    count = len(batch["items"])
    label = "link" if count == 1 else "links"
    url = urljoin(site_url.rstrip("/") + "/", "magazine/news/")
    payload = {
        "app_id": app_id,
        "included_segments": ["Subscribed Users"],
        "target_channel": "push",
        "isAnyWeb": True,
        "headings": {"en": "The Constantinopolitan"},
        "contents": {"en": f"{count} new {label} in News"},
        "url": f"{url}?{urlencode({'update': batch['id']})}",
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
        print(f"OneSignal returned no notification ID for batch {batch['id']}.")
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

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["reserve", "send", "count"])
    args = parser.parse_args()
    if args.action == "count":
        try:
            print(follower_count(os.environ["PUBLIC_ONESIGNAL_APP_ID"], os.environ["ONESIGNAL_REST_API_KEY"]))
        except (URLError, TimeoutError, ValueError, KeyError):
            raise SystemExit("OneSignal follower count is unavailable.") from None
        return

    batches = read_json(BATCHES)
    run_id = os.environ["GITHUB_RUN_ID"]
    if args.action == "reserve":
        old_items = json.loads(subprocess.check_output(
            ["git", "show", "HEAD:data/archive.json"], text=True
        ))["items"]
        new_items = read_json(DATA / "archive.json")["items"]
        day = datetime.now(timezone.utc).date().isoformat()
        write_json(BATCHES, reserve(batches, old_items, new_items, day, run_id))
        return

    day = datetime.now(timezone.utc).date().isoformat()
    pending = [batch for batch in batches if batch["run"] == run_id and batch["day"] == day]
    if not pending:
        return

    app_id = os.environ["PUBLIC_ONESIGNAL_APP_ID"]
    api_key = os.environ["ONESIGNAL_REST_API_KEY"]
    site_url = os.environ["PUBLISHED_SITE_URL"]
    if not (app_id and api_key and site_url):
        raise SystemExit("Browser notification settings are incomplete.")
    for batch in pending:
        send(batch, app_id, api_key, site_url)


if __name__ == "__main__":
    main()
