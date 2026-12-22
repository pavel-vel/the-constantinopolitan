"""Publish only the references the News and Events importers actually need."""
import os
from pathlib import Path
import re

from .archive import DATA, read_json, write_json

PUBLIC = DATA / "slack-review.json"
DATE_FIELDS = ("title", "location", "start", "end", "label")


def approved_records(queue, archive):
    if not isinstance(queue, dict) or not queue:
        raise ValueError("Missing review history. Refusing to start a new queue.")
    published = {entry["id"]: entry["url"] for entry in archive["items"]}
    result = {}
    for record in queue.values():
        if record["state"] != "approved":
            continue
        item = record["item"]
        key = item["id"]
        if not re.fullmatch(r"[a-f0-9]{20}", key) or published.get(key) != item["url"]:
            continue
        row = {"state": "approved", "item": {"id": key, "url": published[key]}}
        dates = record.get("calendar")
        if dates:
            if not isinstance(dates, list) or len(dates) > 4:
                raise ValueError("Unexpected calendar rows")
            row["calendar"] = [{k: date[k] for k in DATE_FIELDS} for date in dates]
            if any(not isinstance(value, str) for date in row["calendar"] for value in date.values()):
                raise ValueError("Calendar fields must be text")
        result[key] = row
    return result


def main():
    source = Path(os.environ["REVIEW_FILE"])
    if source.resolve().is_relative_to(DATA.parent.resolve()) or source.is_symlink():
        raise ValueError("Private history must be outside the site repository")
    queue = read_json(source)
    write_json(PUBLIC, approved_records(queue, read_json(DATA / "archive.json")))


if __name__ == "__main__":
    main()
