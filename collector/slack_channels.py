"""A second approval destination, using the existing Slack bot and collection budget."""
import json
import logging
import os
from pathlib import Path
import re
import subprocess


class SlackError(RuntimeError):
    pass


def destination(slack):
    """No destination means the original single-channel flow."""
    target = os.environ.get("SLACK_OPPORTUNITIES_CHANNEL_ID", "").strip()
    if not target:
        return None
    if target == slack.channel or not re.fullmatch(r"[CG][A-Z0-9]{8,14}", target):
        raise SlackError("Use a distinct Slack channel ID for Opportunities")
    return target


def check_access(slack, channel):
    """Confirm the bot can read the approval channel without posting or printing any messages."""
    try:
        info = slack.request("conversations.info", {"channel": channel})["channel"]
    except SlackError as error:
        # Some bot installations have history but not channel-metadata scope.
        if str(error) != "conversations.info: missing_scope":
            raise
    else:
        if (info.get("name") != "opportunities" or info.get("is_archived") or info.get("is_shared")
                or not info.get("is_member")):
            raise SlackError("Expected the editorial bot in the workspace's active #opportunities channel")
    slack.request("conversations.history", {"channel": channel, "limit": 1})


def classify(pending):
    """Classify already prepared copy in one batch. Only send story text over stdin."""
    stories = []
    for record, draft, _ in pending:
        item = record["item"]
        stories.append({
            "title": draft["headline"] if draft else item["title"],
            "summary": draft["summary"] if draft else "",
            "category": item.get("category", "announcement"),
        })
    choices = classify_stories(stories)
    if choices is not None:
        return choices
    logging.warning("Opportunities classifier unavailable. Keeping drafts in News for review.")
    return [None] * len(stories)


def classify_stories(stories):
    """Route a batch of headline, summary and category records for review or publication."""
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("classify.mjs"))],
            input=json.dumps(stories), text=True, capture_output=True, check=True, timeout=10,
            env={"PATH": os.environ.get("PATH", "")},
        )
        choices = json.loads(result.stdout)
        if len(choices) == len(stories) and all(choice["kind"] in {
                "news", "jobs", "funding", "papers", "courses", "other"} for choice in choices):
            return choices
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        pass
    return None
