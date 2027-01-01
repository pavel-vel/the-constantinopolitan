"""Hold newly fetched News links for per-item review in Slack."""

import argparse
from copy import copy as clone
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import escape, unescape
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from . import health
from .adapters import PODCASTS
from .archive import DATA, Entry, canonical, dated_title, merge, plain, read_json, url_key, write_json
from .expanded import CHANNELS, listing_key
from .references import allowed_page, article_day, episode_title, journal_issue, matching_book
from .news_editor import BACKLOG_CALLS, MAX_CALLS, configured_editor, social_platform
from .news_dates import calendar_text, parse_calendar, CHOICES
from .slack import slack_link
from .slack_channels import SlackError, check_access, classify, destination

# The file in data/ is an approved-only export. It cannot restore review decisions.
QUEUE = Path(os.environ["REVIEW_FILE"]) if os.environ.get("REVIEW_FILE") else None
ARCHIVE = DATA / "archive.json"

APPROVE = {"white_check_mark", "heavy_check_mark"}
REJECT = {"x", "negative_squared_cross_mark", "cross_mark"}


def draft_hash(item, draft):
    # The repository is public. Keep pending copy in Slack and bind the reviewed
    # text to the original item and destination before accepting a reaction.
    fields = [item["id"], item["url"], draft["headline"], draft["summary"]]
    if preview := calendar_text(draft):
        fields.append(preview)
    return sha256(json.dumps(fields).encode()).hexdigest()


def read_draft(item, blocks, expected):
    """Reconstruct the displayed copy, including dates, before binding any vote."""
    texts = [block["text"]["text"] for block in blocks]
    # Slack can echo HTML entities even in plain-text blocks.
    for decode in (lambda value: value, unescape):
        title, body, *dates = map(decode, texts)
        draft = {"headline": title, "summary": body}
        if dates:
            draft.update(parse_calendar(dates[0]))
        if expected is None or draft_hash(item, draft) == expected:
            return draft
    raise ValueError("Review draft changed")


class Slack:
    def __init__(self):
        self.token = os.environ.get("SLACK_BOT_TOKEN")
        self.channel = os.environ.get("SLACK_CHANNEL_ID")
        self.editor = os.environ.get("SLACK_EDITOR_USER_ID")
        if not (self.token and self.channel and self.editor):
            raise SlackError("The Slack bot token, News channel ID, and editor member ID are required.")
        self.next_post = 0
        self.channels = {}

    def in_channel(self, channel):
        if not channel or channel == self.channel:
            return self
        if channel not in self.channels:
            client = clone(self)
            client.channel = channel
            self.channels[channel] = client
        return self.channels[channel]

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
            except (OSError, HTTPException, ValueError):
                raise SlackError(f"{method} did not return a usable response") from None
            if not isinstance(result, dict):
                raise SlackError(f"{method} did not return a usable response")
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
        timestamp = self.request("chat.postMessage", fields, post=True).get("ts")
        if not timestamp:
            raise SlackError("chat.postMessage returned no timestamp")
        return timestamp

    def review_replies(self, thread):
        """Only a complete thread from the original channel can establish absence."""
        fields = {"channel": self.channel, "ts": thread, "limit": 100}
        messages = []
        seen = set()
        while True:
            page = self.request("conversations.replies", fields)
            rows = page.get("messages")
            if not isinstance(rows, list) or not all(isinstance(m, dict) and m.get("ts") for m in rows):
                raise SlackError("Invalid Slack thread response")
            messages.extend(rows)
            cursor = (page.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                if (page.get("has_more") or not messages or messages[0]["ts"] != thread
                        or messages[0].get("reply_count", 0) > len(messages) - 1):
                    raise SlackError("Incomplete Slack thread")
                return messages[1:]
            if cursor in seen:
                raise SlackError("Repeated Slack thread cursor")
            seen.add(cursor)
            fields["cursor"] = cursor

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
            draft = read_draft(record["item"], message["blocks"][:count], record["draft_hash"])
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


def inbox(slack, record):
    # Old private reviews have no channel field. They always belong to News.
    return slack.in_channel(record["channel_id"]) if record.get("channel_id") else slack


def opportunities_channel(slack):
    try:
        channel = destination(slack)
        if channel:
            check_access(slack, channel)
        return channel
    except SlackError as error:
        logging.warning("Opportunities channel unavailable. New items stay in News: %s", error)
        return None


def review_submissions(slack, queue, published, channel=None):
    """Treat the editor's approved top-level link posts as manual News submissions."""
    submissions = [record for record in queue.values()
                   if record.get("submitted") and record.get("channel_id") == channel]
    known_messages = {record["message"] for record in submissions}
    sources = read_json(DATA / "sources.json")
    try:
        for record in submissions:
            if record["state"] not in {"approved", "removed"}:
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
                queue_key = f"submission:{channel}:{timestamp}" if channel else f"submission:{timestamp}"
            else:
                queue_key = key
            queue[queue_key] = {
                "item": item, "state": state, "thread": timestamp, "message": timestamp, "submitted": True,
                **({"channel_id": channel} if channel else {}),
                **({"conflict": True} if decision == "conflict" else {}),
            }
            if state == "approved":
                published[key] = item
                published_urls.add(address)
    except SlackError as error:
        logging.warning("Slack link submissions deferred: %s", error)


def remember_draft(record, draft):
    record["draft_checked"] = True
    record["draft_hash"] = draft_hash(record["item"], draft)
    if calendar_text(draft):
        record["calendar_preview"] = True


def recover_reply(record, messages, identity):
    """Bind a lost receipt to one original review, never to a decision or a user's reply."""
    item = record["item"]
    # Several opportunities can share a newsletter. Keep its full text fragment.
    link = slack_link(item).split("|", 1)[0] + "|"
    matches = []
    for msg in messages:
        if msg.get("thread_ts") != record["thread"]:
            continue
        if not (msg.get("user") == identity["user_id"] or
                (identity.get("bot_id") and msg.get("bot_id") == identity["bot_id"])):
            continue
        blocks = msg.get("blocks") or []
        formatted = blocks and blocks[0].get("type") == "section"
        line = blocks[-1]["text"]["text"] if formatted else msg.get("text", "")
        if link in line and f" · Added {item['first_seen']}" in line:
            matches.append((msg, blocks if formatted else []))
    if not matches:
        return False
    if len(matches) != 1 or matches[0][0].get("edited"):
        raise SlackError("Multiple or edited review replies")
    msg, blocks = matches[0]
    if blocks:
        if (len(blocks) not in (3, 4) or blocks[-1]["text"]["type"] != "mrkdwn"
                or any(b["text"]["type"] != "plain_text" for b in blocks[:-1])):
            raise SlackError("Unexpected review draft format")
        # Older undelivered records only have draft_checked. For those, bind the
        # bot's exact displayed copy here. Approval still requires a matching hash.
        remember_draft(record, read_draft(item, blocks[:-1], record.get("draft_hash")))
    elif record.get("draft_hash") or record.get("draft_checked"):
        raise SlackError("Missing review draft")
    record["message"] = msg["ts"]
    return True


def reconcile(slack, records):
    """Recheck each uncertain thread once. Hold unreadable items without blocking other reviews."""
    groups = {}
    for record in records:
        if record["state"] == "pending" and record.get("thread") and not record.get("message"):
            groups.setdefault((record.get("channel_id"), record["thread"]), []).append(record)
    held = []
    if not groups:
        return held
    try:
        identity = slack.request("auth.test", {})
        if not identity.get("user_id"):
            raise SlackError("Missing Slack bot identity")
    except SlackError:
        logging.warning("Could not verify editorial bot identity. Holding uncertain deliveries.")
        return [r for group in groups.values() for r in group]
    for (_, thread), group in groups.items():
        try:
            replies = inbox(slack, group[0]).review_replies(thread)
        except (SlackError, AttributeError, TypeError):
            logging.warning("Could not read the full review thread. Deferring retries.")
            held.extend(group)
            continue
        for record in group:
            try:
                recover_reply(record, replies, identity)
            except (SlackError, ValueError, KeyError, TypeError, AttributeError):
                logging.warning("Review reply could not be matched safely. Deferring retry.")
                held.append(record)
    return held


def accept_draft(copy, record, draft):
    key = record["item"]["id"]
    edit = copy.setdefault(key, {})
    for field in ("headline", "summary"):
        if not edit.get(field, "").strip():
            edit[field] = draft[field]
    if draft.get("dates"):
        # Pending text stays in Slack. Only exact, approved rows reach the private importer.
        record["calendar"] = draft["dates"]


def edit_command(record):
    return "Edit " + record["item"]["id"][:10]


def edit_help(record):
    return (f"Reply in this thread with `{edit_command(record)}` on line 1, a headline on line 2 "
            "(160 characters max) and a summary on line 3 (400 max). Use plain text without links. "
            "✅ your reply to publish, or ❌ this item to decline. A tick here alone cannot publish it.")


def approved_edit(client, record, threads):
    """Only the editor's explicitly approved reply in this channel and thread is copy."""
    thread = record.get("thread")
    if not thread:
        return None
    key = (client.channel, thread)
    if key not in threads:
        try:
            threads[key] = client.review_replies(thread)
        except SlackError:
            logging.warning("Could not read the full thread. Holding edits for a later sweep.")
            threads[key] = []
    for msg in reversed(threads[key]):
        if (msg.get("thread_ts") != thread or msg.get("user") != client.editor
                or msg.get("bot_id") or msg.get("subtype")):
            continue
        lines = [unescape(line.strip()) for line in msg.get("text", "").splitlines() if line.strip()]
        if not lines or lines[0].strip("`").casefold() != edit_command(record).casefold():
            continue
        # A newer edit supersedes an older one, even while awaiting its tick.
        if len(lines) < 3:
            return None
        try:
            reply = client.reaction_message(msg["ts"])
        except SlackError:
            logging.warning("Could not confirm an edit. Leaving the original item on hold.")
            return None
        if (reply.get("user") != client.editor or reply.get("text") != msg["text"]
                or client.vote(reply) != "approved"):
            return None
        title, summary = plain(lines[1]), plain(" ".join(lines[2:]))
        if (0 < len(title) <= 160 and 0 < len(summary) <= 400 and title.casefold() != summary.casefold()
                and not re.search(r"[<>]|https?://|www\.|@(channel|everyone|here)\b", title + " " + summary, re.I)):
            return {"headline": title, "summary": summary}
        return None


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


def notice_key(item):
    """Match specific, dated notices across runs, without merging recurring events."""
    if item.get("source") == "among-the-ruins":
        return listing_key(item["source"], item["url"], item["title"])
    if not (item.get("event") or item.get("published")) or item.get("category") == "publication":
        return None
    words, day = dated_title({"event": None, "published": None, **item})
    if len(day) == 10 and len(words) >= 8:
        return words, day
    return None


def unsent_lead(record):
    protected = ("thread", "message", "submitted", "draft_checked", "reference")
    return record["state"] == "pending" and not any(record.get(field) for field in protected)


def check_unsent(queue, rows, originals, previous):
    """Revisit older leads even when the listing no longer emits them.

    Compare against previously reviewed and published material first, then
    prefer direct announcements to digests. Leave Slack receipts intact.
    """
    waiting = {key: record for key, record in queue.items() if unsent_lead(record)}
    destinations = {url_key(item["url"]) for item in rows}
    destinations.update(url_key(record["item"]["url"]) for record in queue.values())
    issues = {issue for key, record in queue.items() if key not in waiting and record["state"] != "duplicate"
              and (issue := journal_issue(record["item"]))}
    issues.update(issue for item in rows if item["id"] not in queue and (issue := journal_issue(item)))

    def from_digest(key):
        record = waiting[key]
        return bool(record.get("via") or record["item"]["url"] in originals
                    or record["item"].get("source") in {"byzantio-explained", "among-the-ruins"})

    for key in sorted(waiting, key=from_digest):
        record = waiting[key]
        item = record["item"]
        issue = journal_issue(item)
        duplicate = issue in issues
        original = originals.get(item["url"])
        if not duplicate and original and not record.get("via") and allowed_page(urlsplit(original)):
            day = article_day(original)
            if (url_key(original) in destinations or
                    (day and item.get("published") and day[:7] < item["published"][:7])):
                duplicate = True
            else:
                # Preserve the discovery ID without inheriting the digest date.
                destinations.add(url_key(original))
                record["via"] = item["url"]
                record["item"] = {**item, "url": original, "published": day}
        if duplicate:
            if key in previous:
                record["state"] = "duplicate"
            else:
                del queue[key]
        elif issue:
            issues.add(issue)


def review(slack, *, stage_only=False):
    """Stage newly found items and allow only editor-approved items into News."""
    queue = load_queue()
    copy_path = DATA / "news-copy.json"
    copy = read_json(copy_path) if copy_path.exists() else {}
    old = json.loads(subprocess.check_output(["git", "show", "HEAD:data/archive.json"]))["items"]
    existing = {item["id"] for item in old}
    manual_urls = {url_key(canonical(item["url"])) for item in read_json(DATA / "manual.json")}
    published = {}
    previous = set(queue)
    notices = {key for row in queue.values() if (key := notice_key(row["item"]))}
    expanded = {source for source, _ in CHANNELS}
    rows = read_json(ARCHIVE)["items"]
    originals = {}
    if stage_only and (path := os.getenv("NEWS_EVIDENCE_FILE")) and Path(path).is_file():
        originals = read_json(Path(path)).get("_originals", {})
    # Match the entire batch before sorting. The primary may arrive after its repost.
    known = [r["item"] for r in queue.values()]
    episodes = [item for item in rows + known if item.get("source") in PODCASTS and item.get("category") == "podcast"]
    titles = {tuple(episode_title(item["title"])) for item in episodes}
    for item in rows:
        key = item["id"]
        if key in existing or url_key(item["url"]) in manual_urls:
            published[key] = item
        else:
            record = queue.get(key)
            if record is None:
                if item.get("source") == "medievalists" and tuple(episode_title(item["title"])) in titles:
                    continue
                if (item.get("source") in {"byzantio-explained", "among-the-ruins"}
                        and any(matching_book(item["title"], item.get("description", ""), ep, PODCASTS[ep["source"]][3])
                                for ep in episodes)):
                    continue
                notice = notice_key(item)
                if photo_alias(item, queue) or (item.get("source") in expanded and notice in notices):
                    continue
                if notice:
                    notices.add(notice)
                queue[key] = {"item": item, "state": "pending"}
            elif unsent_lead(record) and not record.get("via"):
                record["item"] = {**item, "first_seen": record["item"]["first_seen"]}

    if stage_only:
        # Discovery never consumes approvals. The public checkout is disposable.
        check_unsent(queue, old + rows, originals, previous)
        write_json(QUEUE, queue)
        print(f"Slack review staged {len(queue.keys() - previous)} new links.")
        return

    # A reply may have reached Slack even though the last collector lost
    # the response. Honour the editor's reaction in this very sweep.
    reconcile(slack, queue.values())
    deferred = set()
    threads = {}
    for record in queue.values():
        key = record["item"]["id"]
        if record.get("channel_id") in deferred:
            continue
        if key in published or record["state"] != "pending" or not record.get("message"):
            continue
        draft = None
        try:
            if record.get("draft_hash"):
                decision, draft = inbox(slack, record).draft_decision(record)
            else:
                client = inbox(slack, record)
                decision = client.decision(record["message"])
                if (not record.get("submitted") and not copy.get(key, {}).get("summary", "").strip()
                        and decision not in ("rejected", "conflict")):
                    # A check mark on an unedited link never authorises publication.
                    # Also cover older pending links whose original prompt lacked instructions.
                    if not record.get("needs_copy") and decision == "approved":
                        record["needs_copy"] = True
                    decision = None
                    if record.get("needs_copy"):
                        draft = approved_edit(client, record, threads)
                        if draft:
                            decision = "approved"
        except SlackError as error:
            if str(error) == "reactions.get: message_not_found":
                record.pop("draft_hash", None)
                record.pop("calendar_preview", None)
                record.pop("message", None)
                record.pop("thread", None)
                record.pop("channel_id", None)
                continue
            logging.warning("Slack review deferred for one channel: %s", error)
            deferred.add(record.get("channel_id"))
            continue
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
    if channel := opportunities_channel(slack):
        review_submissions(slack.in_channel(channel), queue, published, channel)
    # An editor-submitted episode keeps its original approval/removal workflow.
    # A reply can add reviewed copy later without publishing a second link.
    for record in queue.values():
        if not record.get("edit_message") or record["state"] != "approved":
            continue
        key = record["item"]["id"]
        try:
            state, draft = inbox(slack, record).draft_decision(record)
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
    print(f"Slack review staged {len(queue.keys() - previous)} new links.")


def review_batch(unsent, limit):
    """Interleave fresh stories and long waits, even if drafting stops early."""
    def freshness(record):
        item = record["item"]
        added = item["first_seen"]
        # A future issue date must not jump the queue. Event dates are unrelated.
        return min(item.get("published") or added, added), added

    fresh = iter(sorted(unsent, key=freshness, reverse=True))
    oldest = iter(sorted(unsent, key=lambda record: record["item"]["first_seen"]))
    chosen = set()
    batch = []
    for slot in range(1, min(len(unsent), limit) + 1):
        # Each queue is keyed by unique item ID. A pick from either list
        # consumes that item from both, so an unused slot always rolls over.
        pool = oldest if slot % 5 == 0 else fresh
        record = next(r for r in pool if r["item"]["id"] not in chosen)
        chosen.add(record["item"]["id"])
        batch.append(record)
    return batch


def track_backlog(slack, unsent):
    """Warn once per uninterrupted backlog, across collection runs only."""
    path = QUEUE.with_name("review-backlog.json")
    if path.is_symlink():
        raise ValueError("Invalid private backlog file")
    previous = read_json(path)["streak"] if path.exists() else 0
    streak = min(previous + 1, 2) if unsent else 0
    if streak == previous:
        return
    if streak == 2:
        oldest = min(record["item"]["first_seen"] for record in unsent)
        slack.post("⚠️ *Review backlog* · The queue has carried over for two consecutive collections. "
                   f"{len(unsent)} still waiting for Slack. Oldest added {oldest}. "
                   "The collector will keep working through them automatically.")
    write_json(path, {"streak": streak})


def review_limit(waiting):
    # A busy first run still uses 15. Only a previous collection's undelivered
    # links can trigger catch-up. Waiting for the editor's decision never does.
    path = QUEUE.with_name("review-backlog.json")
    if path.is_symlink():
        raise ValueError("Invalid private backlog file")
    if waiting > MAX_CALLS and path.exists() and read_json(path)["streak"] > 0:
        return BACKLOG_CALLS
    return MAX_CALLS


def report_delivery(pending, held, extra):
    """Expose counts only. The health monitor reads the final workflow step name."""
    total = len(pending) + len(held)
    confirmed = sum(bool(record.get("message")) for record, *_ in pending)
    if confirmed < total and (path := os.getenv("GITHUB_OUTPUT")):
        with open(path, "a") as out:
            print(f"review={confirmed} of {total} confirmed, {extra} queued", file=out)


def notify(slack, *, receipt, decisions_only=False):
    queue = load_queue()
    unsent = [] if decisions_only else [record for record in queue.values() if record["state"] == "pending" and not record.get("message")]
    held = reconcile(slack, unsent)
    recovered = [r for r in unsent if r.get("message")]
    if recovered:
        write_json(QUEUE, queue)
    unsent = [r for r in unsent if not r.get("message") and r not in held]
    waiting = len(unsent)
    outstanding = waiting + len(held)
    collecting = receipt and not decisions_only
    limit = review_limit(waiting) if collecting else MAX_CALLS
    editor = None if decisions_only else configured_editor(limit)
    copy_path = DATA / "news-copy.json"
    existing = read_json(copy_path) if copy_path.exists() else {}

    def propose(record):
        item = record["item"]
        if not editor or item["id"] in existing or (record.get("message") and record.get("draft_checked")):
            return None
        if (item["first_seen"] < "2026-12"
                or (item.get("published") or item.get("event") or item["first_seen"]) < "2026-12"):
            return None
        reference = record.get("reference")
        if reference:
            # Editor-checked facts can supplement sparse public captions. Do not fetch
            # arbitrary URLs or send the editor's Slack comments to the model.
            caption = editor.evidence.get(item["url"], "")
            editor.evidence[item["url"]] = (caption + " " + reference["facts"]).strip()
        return editor.draft(item)

    def attribution(item, edited=False):
        host = urlsplit(item["url"]).hostname or ""
        platform = social_platform(item["url"]) or {
            "byzantiumandfriends.podbean.com": "Podbean",
            "shows.acast.com": "Acast",
        }.get(host.removeprefix("www.").removeprefix("m."), "Web")
        if edited:
            name = editor.sources[item["source"]]["name"]
            if platform == "Instagram" and (username := editor.evidence.get("_instagram", {}).get(item["url"])):
                name = "@" + username
            item = {**item, "title": name}
        published = f" · Published {item['published']}" if item.get("published") else ""
        return f"*{platform}* · {slack_link(item)}{published} · Added {item['first_seen']}"

    # Share a single budget across News and Opportunities. Keep overflow private.
    pending = []
    for record in review_batch(unsent, editor.remaining if editor else limit):
        if editor and (not editor.remaining or time.monotonic() >= editor.deadline):
            logging.warning("Deferring remaining links until the next editorial run.")
            break
        draft = propose(record)
        if record.get("draft_checked") and not draft:
            # Never downgrade a previously drafted proposal to a bare link.
            held.append(record)
            continue
        pending.append((record, draft, editor.reason if editor else ""))
    extra = outstanding - len(held) - len(pending)
    channel = opportunities_channel(slack) if pending or collecting else None
    choices = classify(pending) if channel and pending else [None] * len(pending)
    batches = {}
    for (record, draft, reason), choice in zip(pending, choices):
        if record.get("thread"):
            target = record.get("channel_id")
        else:
            target = channel if choice and choice["kind"] != "news" else None
        batches.setdefault(target, []).append((record, draft, reason, choice))

    warning = ""
    if collecting and not channel and os.environ.get("SLACK_OPPORTUNITIES_CHANNEL_ID", "").strip():
        warning = "\n⚠️ Could not verify access to #opportunities. Check the bot’s channel membership."
    if collecting and not waiting and not held and not recovered:
        slack.post("No new links in the available feeds." + warning + health.receipt())

    # Complete the regular inbox first. A failed secondary post cannot prevent News.
    for target in sorted(batches, key=bool):
        batch = batches[target]
        client = slack.in_channel(target) if target else slack
        new = [record for record, *_ in batch if not record.get("thread")]
        if new:
            noun = "item" if len(new) == 1 else "items"
            instructions = "✅ to publish a draft or ❌ to decline. Items marked ✏️ need an edit first."
            if editor:
                instructions += " Approving a draft also approves its headline and summary."
            if extra and (not target or None not in batches):
                instructions += f" {extra} more queued for later collections."
            info = "" if target and None in batches else health.receipt()
            header = f"{len(new)} {noun} ready for review. {instructions}" + warning + info
            try:
                thread = client.post(header)
            except SlackError as error:
                # A definite refusal on a new thread is safe to retry elsewhere.
                # Never resend on an ambiguous timeout or move existing replies.
                if not target or str(error) not in {
                    "chat.postMessage: not_in_channel", "chat.postMessage: channel_not_found",
                    "chat.postMessage: is_archived", "chat.postMessage: restricted_action",
                }:
                    report_delivery(pending, held, extra)
                    raise
                logging.warning("Opportunities posting unavailable. Routing new notices to News.")
                target = None
                thread = slack.post(header + "\n⚠️ Slack refused delivery to #opportunities. Review these items here.")
            for record in new:
                record["thread"] = thread
                if target:
                    record["channel_id"] = target
            write_json(QUEUE, queue)
        for record, draft, reason, choice in batch:
            client = inbox(slack, record)
            text = attribution(record["item"], bool(draft))
            if record.get("via"):
                text += " · " + slack_link({"url": record["via"], "title": "Found in newsletter"})
            if choice and (choice["kind"] != "news" or choice["review"]):
                text = f"*{choice['label']}* · " + text
                if choice["review"]:
                    text += " · " + choice["review"]
            if draft:
                record.pop("needs_copy", None)
                record.pop("edit_help_sent", None)
                record.pop("calendar_preview", None)
                remember_draft(record, draft)
            elif not existing.get(record["item"]["id"], {}).get("summary", "").strip():
                record["needs_copy"] = True
                record["edit_help_sent"] = True
                text = ("✏️ *Needs editing* · " + text + "\n" +
                        (reason or "No verified summary is available.") + " " + edit_help(record))
            try:
                record["message"] = client.post(text, record["thread"], draft=draft)
            except SlackError:
                # Read back once. Never submit the same reply a second time in this run.
                reconcile(slack, [record])
                if not record.get("message"):
                    write_json(QUEUE, queue)
                    report_delivery(pending, held, extra)
                    raise
            write_json(QUEUE, queue)

    if held:
        report_delivery(pending, held, extra)
        raise SlackError("Unconfirmed review messages held for a safe retry")
    if collecting:
        track_backlog(slack, [record for record in unsent if not record.get("message")])

    for record in queue.values():
        if not record.get("thread"):
            continue
        client = inbox(slack, record)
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
                timestamp = client.post(f"Updated draft · {credit}\n{instruction}", record["thread"], draft=draft)
                # Reactions on the old plain link must never approve unseen copy.
                record["edit_message" if approved else "message"] = timestamp
                remember_draft(record, draft)
                record.pop("request_edit")
            else:
                logging.warning("Requested edit not available for %s. %s", item["id"], editor.reason)
                record.pop("request_edit")
            write_json(QUEUE, queue)
        if record.get("conflict") and not record.get("conflict_sent"):
            client.post(f"Conflicting reactions were registered for {slack_link(record['item'])}. Leave one reaction to decide.", record["thread"])
            record["conflict_sent"] = True
        elif record["state"] == "pending" and record.get("needs_copy") and not record.get("edit_help_sent"):
            client.post("✏️ *Needs editing* · " + slack_link(record["item"]) + "\n" + edit_help(record), record["thread"])
            record["edit_help_sent"] = True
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
                    record["edit_message"] = client.post(
                        "Spotify · Link approved. ✅ to use this copy or ❌ to keep the original link.",
                        record["thread"], draft=draft)
                    remember_draft(record, draft)
                    record["receipt_sent"] = True
                    write_json(QUEUE, queue)
                    continue
            if state == "duplicate":
                text = f"Already published: {slack_link(record['item'])}."
            elif state == "removed":
                text = f"Removed: {slack_link(record['item'])}."
            else:
                explanation = "Queued for publication." if state == "approved" else "It will stay unpublished."
                text = f"{state.capitalize()} {slack_link(record['item'])}. {explanation}"
            if state == "approved" and record.get("calendar"):
                text += f" {len(record['calendar'])} calendar entries queued for duplicate checks."
            client.post(text, record["thread"])
            record["receipt_sent"] = True
        else:
            continue
        write_json(QUEUE, queue)

    # A review thread already serves as a receipt. Keep status posts out of the
    # queue and send them last so a Slack error cannot interrupt review delivery.
    if collecting and channel and channel not in batches and not any(r.get("channel_id") == channel for r in recovered):
        if any(choice is None for choice in choices):
            message = "⚠️ Collection ran, but sorting failed. Check #newsfeed for possible opportunities."
        elif any(choice["kind"] != "news" for choice in choices):
            message = "Collection complete. Check existing #newsfeed threads for opportunities."
        elif waiting > len(pending):
            message = "Collection complete. No opportunities in this batch."
        else:
            message = "Collection complete. No new opportunities for review."
        if waiting > len(pending):
            message += f" {waiting - len(pending)} still queued for later collections."
        slack.in_channel(channel).post(message + health.receipt(compact=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("stage", "review", "notify", "decisions", "check-channel", "check-delivery"))
    parser.add_argument("--receipt", action="store_true", help="Send a receipt even when no new links are found.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        slack = Slack()
        if args.phase == "check-delivery":
            # In-memory probe only. No queue writes, drafts, votes or Slack posts.
            pending = [r for r in load_queue().values() if r["state"] == "pending"
                       and r.get("thread") and not r.get("message")]
            held = reconcile(slack, pending)
            found = sum(bool(r.get("message")) for r in pending)
            print(f"Unconfirmed reviews checked: {len(pending)}. Found: {found}. "
                  f"Absent: {len(pending)-found-len(held)}. Inconclusive: {len(held)}.")
            if held:
                return 1
        elif args.phase == "check-channel":
            channel = destination(slack)
            if not channel:
                raise SlackError("No Opportunities channel configured")
            check_access(slack, channel)
            print("Editorial bot can read the Opportunities channel. Nothing was posted.")
        elif args.phase in {"review", "stage"}:
            review(slack, stage_only=args.phase == "stage")
        else:
            notify(slack, receipt=args.receipt, decisions_only=args.phase == "decisions")
    except SlackError as error:
        logging.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
