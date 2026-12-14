"""Hold newly fetched News links for per-item review in Slack."""

import argparse
import json
import logging
import os
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .archive import DATA, canonical, read_json, url_key, write_json
from .slack import slack_link

QUEUE = DATA / "slack-review.json"
ARCHIVE = DATA / "archive.json"

APPROVE = {"white_check_mark", "heavy_check_mark"}
REJECT = {"x", "negative_squared_cross_mark", "cross_mark"}


class SlackError(RuntimeError):
    pass


class Slack:
    def __init__(self):
        self.token = os.environ.get("SLACK_BOT_TOKEN")
        self.channel = os.environ.get("SLACK_CHANNEL_ID")
        self.editor = os.environ.get("SLACK_EDITOR_USER_ID")
        if not (self.token and self.channel and self.editor):
            raise SlackError("The Slack bot token, News channel ID, and editor member ID are required.")
        self.next_post = 0

    def request(self, method, fields, *, post=False):
        url = f"https://slack.com/api/{method}"
        headers = {"Authorization": f"Bearer {self.token}"}
        body = None
        if post:
            headers["Content-Type"] = "application/json"
            body = json.dumps(fields).encode()
        else:
            url += "?" + urlencode(fields)
        for attempt in range(2):
            try:
                with urlopen(Request(url, data=body, headers=headers), timeout=10) as response:
                    result = json.load(response)
            except HTTPError as error:
                if error.code == 429 and attempt == 0:
                    time.sleep(min(15, max(1, int(error.headers.get("Retry-After", "1")))))
                    continue
                raise SlackError(f"{method} returned HTTP {error.code}") from None
            except (URLError, TimeoutError, ValueError):
                raise SlackError(f"{method} did not return a usable response") from None
            if not result.get("ok"):
                raise SlackError(f"{method}: {result.get('error', 'unknown Slack error')}")
            return result
        raise SlackError(f"{method} was rate-limited")

    def post(self, text, thread=None):
        time.sleep(max(0, self.next_post - time.monotonic()))
        self.next_post = time.monotonic() + 1.1
        fields = {"channel": self.channel, "text": text, "unfurl_links": False, "unfurl_media": False}
        if thread:
            fields["thread_ts"] = thread
        return self.request("chat.postMessage", fields, post=True)["ts"]

    def decision(self, message):
        result = self.request("reactions.get", {"channel": self.channel, "timestamp": message, "full": "true"})
        votes = {reaction["name"] for reaction in result["message"].get("reactions", [])
                 if self.editor in reaction.get("users", [])}
        approve, reject = bool(votes & APPROVE), bool(votes & REJECT)
        if approve != reject:
            return "approved" if approve else "rejected"
        return "conflict" if approve else None


def load_queue():
    return read_json(QUEUE) if QUEUE.exists() else {}


def review(slack):
    """Stage newly found items and allow only editor-approved items into News."""
    queue = load_queue()
    old = json.loads(subprocess.check_output(["git", "show", "HEAD:data/archive.json"]))["items"]
    existing = {item["id"] for item in old}
    manual_urls = {url_key(canonical(item["url"])) for item in read_json(DATA / "manual.json")}
    published = {}
    new_count = 0
    for item in read_json(ARCHIVE)["items"]:
        key = item["id"]
        if key in existing or url_key(item["url"]) in manual_urls:
            published[key] = item
        else:
            record = queue.get(key)
            if record is None:
                queue[key] = {"item": item, "state": "pending"}
                new_count += 1
            elif record["state"] == "pending":
                record["item"] = {**item, "first_seen": record["item"]["first_seen"]}

    for key, record in queue.items():
        if key in published or record["state"] != "pending" or not record.get("message"):
            continue
        try:
            decision = slack.decision(record["message"])
        except SlackError as error:
            if str(error) == "reactions.get: message_not_found":
                record.pop("message", None)
                record.pop("thread", None)
                continue
            logging.warning("Slack review deferred: %s", error)
            break
        if decision == "conflict":
            record["conflict"] = True
        else:
            record.pop("conflict", None)
            record.pop("conflict_sent", None)
            if decision:
                record["state"] = decision
                if decision == "approved":
                    published[key] = record["item"]

    # Preserve previously approved entries if an earlier run recorded a review before publishing.
    published.update({key: record["item"] for key, record in queue.items()
                      if record["state"] == "approved" and key not in published})
    write_json(ARCHIVE, {"items": sorted(published.values(), key=lambda item: item["id"])})
    write_json(QUEUE, queue)
    print(f"Slack review staged {new_count} new links.")


def notify(slack, *, receipt):
    queue = load_queue()
    unsent = [record for record in queue.values() if record["state"] == "pending" and not record.get("message")]
    new = [record for record in unsent if not record.get("thread")]
    if new:
        noun = "item" if len(new) == 1 else "items"
        thread = slack.post(f"Found {len(new)} new {noun}. Review each link in this thread with ✅ to publish it in News or ❌ to decline.")
        for record in new:
            record["thread"] = thread
        write_json(QUEUE, queue)
    elif receipt and not unsent:
        slack.post("The Constantinopolitan collection check completed. 0 new links were found.")

    for record in unsent:
        record["message"] = slack.post(slack_link(record["item"]), record["thread"])
        write_json(QUEUE, queue)

    for record in queue.values():
        if not record.get("thread"):
            continue
        if record.get("conflict") and not record.get("conflict_sent"):
            slack.post(f"Both ✅ and ❌ were registered for {slack_link(record['item'])}. Leave one reaction to decide.", record["thread"])
            record["conflict_sent"] = True
        elif record["state"] != "pending" and not record.get("receipt_sent"):
            explanation = "Queued for News." if record["state"] == "approved" else "It will stay out of News."
            slack.post(f"{record['state'].capitalize()} {slack_link(record['item'])}. {explanation}", record["thread"])
            record["receipt_sent"] = True
        else:
            continue
        write_json(QUEUE, queue)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("review", "notify"))
    parser.add_argument("--receipt", action="store_true", help="Send a receipt even when no new links are found.")
    args = parser.parse_args()
    try:
        slack = Slack()
        if args.phase == "review":
            review(slack)
        else:
            notify(slack, receipt=args.receipt)
    except SlackError as error:
        logging.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
