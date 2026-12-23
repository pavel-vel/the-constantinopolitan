"""Hold newly fetched News links for per-item review in Slack."""

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import escape, unescape
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from . import health
from .archive import DATA, Entry, canonical, merge, plain, read_json, url_key, write_json
from .news_editor import configured_editor
from .news_dates import calendar_text, parse_calendar, CHOICES
from .slack import slack_link

# The file in data/ is an approved-only export. It cannot restore review decisions.
QUEUE = Path(os.environ["REVIEW_FILE"]) if os.environ.get("REVIEW_FILE") else None
ARCHIVE = DATA / "archive.json"

APPROVE = {"white_check_mark", "heavy_check_mark"}
REJECT = {"x", "negative_squared_cross_mark", "cross_mark"}


class SlackError(RuntimeError):
    pass


def draft_hash(item, draft):
    # The repository is public. Keep pending copy in Slack and bind the reviewed
    # text to the original item and destination before accepting a reaction.
    fields = [item["id"], item["url"], draft["headline"], draft["summary"]]
    if preview := calendar_text(draft):
        fields.append(preview)
    return sha256(json.dumps(fields).encode()).hexdigest()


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

    def post(self, text, thread=None, *, draft=None):
        time.sleep(max(0, self.next_post - time.monotonic()))
        self.next_post = time.monotonic() + 1.1
        fields = {"channel": self.channel, "text": text, "unfurl_links": False, "unfurl_media": False}
        if draft:
            # Notifications and screen readers use text rather than the visual blocks.
            paragraphs = [draft["headline"], draft["summary"]]
            if preview := calendar_text(draft):
                paragraphs.append(preview)
            if draft.get("dates"):
                text += "\n" + CHOICES
            fields["text"] = "\n".join([escape(line, quote=False) for line in paragraphs] + [text])
            fields["blocks"] = [
                {"type": "section", "text": {"type": "plain_text", "text": line, "emoji": False}}
                for line in paragraphs
            ] + [{"type": "section", "text": {"type": "mrkdwn", "text": text, "verbatim": True}}]
        if thread:
            fields["thread_ts"] = thread
        return self.request("chat.postMessage", fields, post=True)["ts"]

    def editor_posts(self):
        oldest = (datetime.now(timezone.utc) - timedelta(days=45)).timestamp()
        fields = {"channel": self.channel, "oldest": oldest, "limit": 100}
        while True:
            result = self.request("conversations.history", fields)
            for message in result.get("messages", []):
                if message.get("user") == self.editor and not message.get("subtype") and not message.get("bot_id"):
                    yield message
            cursor = result.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                return
            fields["cursor"] = cursor

    def reaction_message(self, timestamp):
        result = self.request("reactions.get", {"channel": self.channel, "timestamp": timestamp, "full": "true"})
        return result["message"]

    def decision(self, message):
        return self.vote(self.reaction_message(message))

    def draft_decision(self, record):
        message = self.reaction_message(record.get("edit_message") or record["message"])
        state = self.vote(message, news_only=record.get("calendar_preview", False))
        if state not in ("approved", "news-only"):
            return state, None
        try:
            count = 3 if record.get("calendar_preview") else 2
            texts = [block["text"]["text"] for block in message["blocks"][:count]]
            # Slack can echo HTML entities even in plain-text blocks.
            for decode in (lambda value: value, unescape):
                title, body, *dates = map(decode, texts)
                draft = {"headline": title, "summary": body}
                if dates:
                    draft.update(parse_calendar(dates[0]))
                if draft_hash(record["item"], draft) == record["draft_hash"]:
                    if state == "news-only":
                        draft.pop("dates", None)
                    return "approved", draft
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        logging.warning("Draft missing or changed for %s. Approval deferred.", record["item"]["id"])
        return None, None

    def vote(self, message, *, news_only=False):
        votes = {reaction["name"] for reaction in message.get("reactions", [])
                 if self.editor in reaction.get("users", [])}
        approve, reject = bool(votes & APPROVE), bool(votes & REJECT)
        if news_only and votes & {"newspaper", "rolled_up_newspaper"}:
            return "conflict" if approve or reject else "news-only"
        if approve != reject:
            return "approved" if approve else "rejected"
        return "conflict" if approve else None


def load_queue():
    if QUEUE is None or QUEUE.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Set REVIEW_FILE to a private queue outside this checkout")
    if not QUEUE.is_file() or QUEUE.is_symlink():
        raise ValueError("Private review history unavailable")
    return read_json(QUEUE)


def submitted_entry(message):
    text = message.get("text", "")
    match = re.search(r"<(https://[^|>]+)(?:\|([^>]+))?>|(https://[^\s<>]+)", text)
    if not match:
        return None

    bracket_url, label, plain_url = match.groups()
    raw_url = bracket_url or plain_url.rstrip(".,;:!?)]")
    try:
        url = canonical(unescape(raw_url))
    except ValueError:
        return None
    address = urlsplit(url)
    label = plain(unescape(label or ""))
    if label.startswith(("https://", "http://")):
        label = ""
    if not label:
        title = next((attachment.get("title") for attachment in message.get("attachments", [])
                      if attachment.get("original_url") == raw_url and attachment.get("title")), "")
        slug = plain(re.sub(r"[-_]+", " ", unquote(address.path.rstrip("/").rsplit("/", 1)[-1])))
        label = plain(title) or (slug if len(slug) > 5 else address.hostname)
    return Entry("editorial", label[:400], "announcement", url, f"Source: {address.hostname}")


def review_submissions(slack, queue, published):
    """Treat the editor's approved top-level link posts as manual News submissions."""
    known_messages = {record["message"] for record in queue.values() if record.get("submitted")}
    sources = read_json(DATA / "sources.json")
    try:
        for record in queue.values():
            if not record.get("submitted") or record["state"] not in {"approved", "removed"}:
                continue
            try:
                decision = slack.decision(record["message"])
            except SlackError as error:
                if str(error) == "reactions.get: message_not_found":
                    continue
                raise

            item = record["item"]
            if decision == "rejected" and record["state"] == "approved":
                published.pop(item["id"], None)
                record["state"] = "removed"
                record.pop("receipt_sent", None)
            elif decision == "approved" and record["state"] == "removed":
                if any(url_key(other["url"]) == url_key(item["url"]) for other in published.values()):
                    continue
                published[item["id"]] = item
                record["state"] = "approved"
                record.pop("receipt_sent", None)

        published_urls = {url_key(item["url"]) for item in published.values()}
        for message in slack.editor_posts():
            timestamp = message["ts"]
            if timestamp in known_messages:
                continue
            reactions = {reaction["name"] for reaction in message.get("reactions", [])}
            if not reactions & (APPROVE | REJECT):
                continue
            entry = submitted_entry(message)
            if entry is None:
                continue
            decision = slack.decision(timestamp)
            if not decision:
                continue

            day = datetime.fromtimestamp(float(timestamp), ZoneInfo("Europe/Sofia")).date().isoformat()
            item = merge([], [entry], sources, day)[0]
            key = item["id"]
            address = url_key(item["url"])
            state = "pending" if decision == "conflict" else decision
            if decision == "approved" and address in published_urls:
                state = "duplicate"

            record = queue.get(key)
            if record and record["state"] == "approved":
                queue_key = f"submission:{timestamp}"
            else:
                queue_key = key
            queue[queue_key] = {
                "item": item, "state": state, "thread": timestamp, "message": timestamp, "submitted": True,
                **({"conflict": True} if decision == "conflict" else {}),
            }
            if state == "approved":
                published[key] = item
                published_urls.add(address)
    except SlackError as error:
        logging.warning("Slack link submissions deferred: %s", error)


def remember_draft(record, draft):
    record["draft_hash"] = draft_hash(record["item"], draft)
    if calendar_text(draft):
        record["calendar_preview"] = True


def accept_draft(copy, record, draft):
    key = record["item"]["id"]
    copy.setdefault(key, {k: draft[k] for k in ("headline", "summary")})
    if draft.get("dates"):
        # Pending text stays in Slack. Only exact, approved rows reach the private importer.
        record["calendar"] = draft["dates"]


def photo_alias(item, queue):
    """Match a reviewed Facebook photo to its later post using its caption."""
    parts = urlsplit(item["url"])
    if parts.hostname != "www.facebook.com" or not item.get("published"):
        return False
    def words(title):
        return re.findall(r"\w+", title.casefold())
    title = words(item["title"])
    for row in queue.values():
        other = row["item"]
        link = urlsplit(other["url"])
        if (link.hostname != parts.hostname or other.get("source") != item.get("source")
                or other.get("published") != item["published"]):
            continue
        paths = (parts.path, link.path)
        if not (any(p.rstrip("/") in {"/photo", "/photo.php"} for p in paths)
                and any("/posts/" in p for p in paths)):
            continue
        prior = words(other['title'])
        n = min(len(title), len(prior))
        if n >= 10 and title[:n] == prior[:n]:
            return True
    return False


def review(slack, *, stage_only=False):
    """Stage newly found items and allow only editor-approved items into News."""
    queue = load_queue()
    copy_path = DATA / "news-copy.json"
    copy = read_json(copy_path) if copy_path.exists() else {}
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
                if photo_alias(item, queue):
                    continue
                queue[key] = {"item": item, "state": "pending"}
                new_count += 1
            elif record["state"] == "pending" and not record.get("draft_hash"):
                record["item"] = {**item, "first_seen": record["item"]["first_seen"]}

    if stage_only:
        # Discovery never consumes approvals. The public checkout is disposable.
        write_json(QUEUE, queue)
        print(f"Slack review staged {new_count} new links.")
        return

    for record in queue.values():
        key = record["item"]["id"]
        if key in published or record["state"] != "pending" or not record.get("message"):
            continue
        draft = None
        try:
            if record.get("draft_hash"):
                decision, draft = slack.draft_decision(record)
            else:
                decision = slack.decision(record["message"])
        except SlackError as error:
            if str(error) == "reactions.get: message_not_found":
                record.pop("draft_hash", None)
                record.pop("calendar_preview", None)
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
                    address = url_key(record["item"]["url"])
                    if any(url_key(item["url"]) == address for item in published.values()):
                        record["state"] = "duplicate"
                    else:
                        published[key] = record["item"]
                        if draft:
                            accept_draft(copy, record, draft)

    # Preserve previously approved entries if an earlier run recorded a review before publishing.
    published.update({record["item"]["id"]: record["item"] for record in queue.values()
                      if record["state"] == "approved" and record["item"]["id"] not in published})
    review_submissions(slack, queue, published)
    # An editor-submitted episode keeps its original approval/removal workflow.
    # A reply can add reviewed copy later without publishing a second link.
    for record in queue.values():
        if not record.get("edit_message") or record["state"] != "approved":
            continue
        key = record["item"]["id"]
        try:
            state, draft = slack.draft_decision(record)
        except SlackError as error:
            if str(error) != "reactions.get: message_not_found":
                logging.warning("News draft review deferred.")
                continue
            state, draft = "rejected", None
        if state in {"approved", "rejected"}:
            if draft and key in published:
                accept_draft(copy, record, draft)
            record.pop("edit_message")
            record.pop("calendar_preview", None)
            record.pop("draft_hash", None)
    if copy:
        write_json(copy_path, copy)
    write_json(ARCHIVE, {"items": sorted(published.values(), key=lambda item: item["id"])})
    write_json(QUEUE, queue)
    print(f"Slack review staged {new_count} new links.")


def notify(slack, *, receipt, decisions_only=False):
    queue = load_queue()
    editor = None if decisions_only else configured_editor()
    copy_path = DATA / "news-copy.json"
    existing = read_json(copy_path) if copy_path.exists() else {}

    def propose(record):
        item = record["item"]
        if not editor or item["id"] in existing or record.get("draft_checked"):
            return None
        if (item["first_seen"] < "2026-12"
                or (item.get("published") or item.get("event") or item["first_seen"]) < "2026-12"
                or urlsplit(item["url"]).hostname in {"bsky.app", "bsky.social"}):
            return None
        record["draft_checked"] = True
        reference = record.get("reference")
        if reference:
            # Editor-checked facts can supplement sparse public captions. Do not fetch
            # arbitrary URLs or send the editor's Slack comments to the model.
            caption = editor.evidence.get(item["url"], "")
            editor.evidence[item["url"]] = (caption + " " + reference["facts"]).strip()
        draft = editor.draft(item)
        if not draft:
            record.pop("draft_checked", None)
        return draft

    def attribution(item, edited=False):
        host = urlsplit(item["url"]).hostname or ""
        platform = {
            "byzantiumandfriends.podbean.com": "Podbean",
            "shows.acast.com": "Acast",
            "facebook.com": "Facebook",
            "instagram.com": "Instagram",
            "bsky.app": "Bluesky",
        }.get(host.removeprefix("www.").removeprefix("m."), "Web")
        if edited:
            credit = editor.sources[item["source"]]["name"]
            link = slack_link({**item, "title": credit})
            return f"*{platform}* · {link} · Added {item['first_seen']}"
        return f"*{platform}* · {slack_link(item)}"

    unsent = [] if decisions_only else [record for record in queue.values() if record["state"] == "pending" and not record.get("message")]
    waiting = len(unsent)
    if editor:
        # Leave overflow for the next receipt instead of permanently posting unedited links.
        unsent = unsent[:editor.remaining]
    new = [record for record in unsent if not record.get("thread")]
    if new:
        noun = "item" if len(new) == 1 else "items"
        instructions = "Review each link in this thread with ✅ to publish it in News or ❌ to decline."
        if editor:
            instructions += " Approving a draft also approves its headline and summary."
        extra = waiting - len(unsent)
        if extra:
            instructions += f" {extra} more queued for later collections."
        thread = slack.post(f"Found {len(new)} new {noun}. {instructions}" + health.receipt())
        for record in new:
            record["thread"] = thread
        write_json(QUEUE, queue)
    elif receipt and not unsent:
        slack.post("No new links in the available feeds." + health.receipt())

    for record in unsent:
        if editor and (not editor.remaining or time.monotonic() >= editor.deadline):
            logging.warning("Deferring remaining links until the next editorial run.")
            break
        item = record["item"]
        text = attribution(item)
        draft = propose(record)
        if draft:
            record["message"] = slack.post(attribution(item, True), record["thread"], draft=draft)
            remember_draft(record, draft)
        else:
            if editor:
                text += " · No draft. " + (editor.reason or "Outside the editorial coverage window.")
            record["message"] = slack.post(text, record["thread"])
        write_json(QUEUE, queue)

    for record in queue.values():
        if not record.get("thread"):
            continue
        if (record.get("request_edit") and record["state"] in {"approved", "pending"} and editor
                and editor.remaining and not record.get("draft_hash") and record.get("message")
                and not record.get("conflict")):
            item = record["item"]
            if item["id"] in existing:
                record.pop("request_edit")
            elif draft := propose(record):
                approved = record["state"] == "approved"
                instruction = ("✅ Use this copy or ❌ keep the existing story." if approved else
                               "Please review this draft in place of the earlier link. ✅ Publish or ❌ decline.")
                credit = attribution(item, True)
                if reference := record.get("reference"):
                    credit += " · " + slack_link({"url": reference["url"], "title": "Supporting source"})
                timestamp = slack.post(f"Updated draft · {credit}\n{instruction}", record["thread"], draft=draft)
                # Reactions on the old plain link must never approve unseen copy.
                record["edit_message" if approved else "message"] = timestamp
                remember_draft(record, draft)
                record.pop("request_edit")
            else:
                logging.warning("Requested edit not available for %s. %s", item["id"], editor.reason)
                record.pop("request_edit")
            write_json(QUEUE, queue)
        if record.get("conflict") and not record.get("conflict_sent"):
            slack.post(f"Conflicting reactions were registered for {slack_link(record['item'])}. Leave one reaction to decide.", record["thread"])
            record["conflict_sent"] = True
        elif record["state"] != "pending" and not record.get("receipt_sent"):
            state = record["state"]
            item = record["item"]
            if (state == "approved" and record.get("submitted")
                    and re.match(r"^https://open[.]spotify[.]com/episode/[A-Za-z0-9]{22}(?:[/?#]|$)", item["url"])):
                if decisions_only and not record.get("draft_hash"):
                    # Let the next collection offer editorial copy for approved episodes.
                    record["request_edit"] = True
                draft = propose(record)
                if draft:
                    record["edit_message"] = slack.post(
                        "Spotify · Link approved. ✅ to use this copy or ❌ to keep the original link.",
                        record["thread"], draft=draft)
                    remember_draft(record, draft)
                    record["receipt_sent"] = True
                    write_json(QUEUE, queue)
                    continue
            if state == "duplicate":
                text = f"Already in News: {slack_link(record['item'])}."
            elif state == "removed":
                text = f"Removed from News: {slack_link(record['item'])}."
            else:
                explanation = "Queued for News." if state == "approved" else "It will stay out of News."
                text = f"{state.capitalize()} {slack_link(record['item'])}. {explanation}"
            if state == "approved" and record.get("calendar"):
                text += f" {len(record['calendar'])} calendar entries queued for duplicate checks."
            slack.post(text, record["thread"])
            record["receipt_sent"] = True
        else:
            continue
        write_json(QUEUE, queue)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("stage", "review", "notify", "decisions"))
    parser.add_argument("--receipt", action="store_true", help="Send a receipt even when no new links are found.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        slack = Slack()
        if args.phase in {"review", "stage"}:
            review(slack, stage_only=args.phase == "stage")
        else:
            notify(slack, receipt=args.receipt, decisions_only=args.phase == "decisions")
    except SlackError as error:
        logging.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
