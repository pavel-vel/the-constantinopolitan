"""Send a digest of newly collected links to the Slack inbox."""

import argparse
import json
import logging
import os
import subprocess
from urllib.error import URLError
from urllib.request import Request, urlopen

from .archive import DATA, read_json


def new_links():
    previous = subprocess.check_output(["git", "show", "HEAD:data/archive.json"])
    old_ids = {item["id"] for item in json.loads(previous)["items"]}
    manual_urls = {item["url"] for item in read_json(DATA / "manual.json")}
    return [
        item for item in read_json(DATA / "archive.json")["items"]
        if item["id"] not in old_ids and item["url"] not in manual_urls
    ]


def slack_link(item):
    title = item["title"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "｜")
    url = item["url"].replace("|", "%7C").replace("<", "%3C").replace(">", "%3E").replace("&", "&amp;")
    return f"<{url}|{title}>"


def send(webhook, payload):
    request = Request(webhook, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=10) as response:
            if response.read().strip() == b"ok":
                return True
    except (URLError, TimeoutError, ValueError):
        pass
    logging.warning("Slack did not acknowledge the message.")
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="Send one labelled delivery test.")
    args = parser.parse_args()
    webhook = os.environ.get("SLACK_WEBHOOK_URL")
    if not webhook:
        if args.test:
            logging.error("SLACK_WEBHOOK_URL is missing.")
            return 1
        return 0
    if args.test:
        return 0 if send(webhook, {"text": "Slack delivery test from The Constantinopolitan’s Collect and publish workflow."}) else 1
    links = new_links()
    if not links:
        payload = {"text": "The Constantinopolitan collection check completed. 0 new links were found."}
        if not send(webhook, payload):
            return 1
        print("Slack accepted the collection receipt (0 new links).")
        return 0
    for start in range(0, len(links), 40):
        batch = links[start:start + 40]
        payload = {
            "text": f"{len(batch)} new links from The Constantinopolitan collector",
            "unfurl_links": False,
            "unfurl_media": False,
            "blocks": [
                {"type": "header", "text": {"type": "plain_text", "text": "New links from the collector"}},
                *[
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": slack_link(item), "verbatim": True},
                    }
                    for item in batch
                ],
            ],
        }
        if not send(webhook, payload):
            return 1
    print(f"Slack accepted the collection receipt ({len(links)} new links).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
