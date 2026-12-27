import argparse
import logging
from http.client import HTTPException
import os
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit

from . import health
from .adapters import checked, routes
from .archive import DATA, Entry, merge, read_json, write_json
from .expanded import Baselines, CHANNELS
from .instagram import instagram_routes
from .transport import CollectionError, Fetcher, VerificationRequired


EXPANDED_LABELS = {label for _, label in CHANNELS}


def collect_channel(fetcher, channel, request, parse, stats=None):
    """Treat alternate locations for the same publication as a single channel."""
    locations = request if isinstance(request, tuple) else (request,)
    for index, location in enumerate(locations):
        try:
            body = location() if callable(location) else fetcher.get(location)
            social = channel == "Facebook RSS" or channel.endswith("Bluesky")
            results = parse(body, stats=stats) if social else parse(body)
            if channel.endswith(("volumes", "catalog")):
                results = islice(results, 4)
            # Social parsers verify the source before filtering old or unrelated posts.
            quiet_ok = social or channel in {"Podcast RSS", "East of Byzantium", "Center events"}
            entries = list(results) if quiet_ok or channel in EXPANDED_LABELS else checked(results, channel)
            if index and stats is not None:
                stats["fallback"] = urlsplit(location).hostname
            if index:
                logging.info("%s: recovered from %s", channel, urlsplit(location).hostname)
            return entries
        except VerificationRequired:
            raise
        except CollectionError as error:
            if index + 1 == len(locations):
                raise
            logging.info("%s: %s. Trying alternate source.", channel, error)


def main():
    parser = argparse.ArgumentParser(description="Refresh The Constantinopolitan archive.")
    parser.add_argument("--dry-run", action="store_true", help="Check all channels without writing the archive.")
    parser.add_argument("--strict", action="store_true", help="Exit with an error if any channel failed.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    sources = read_json(DATA / "sources.json")
    manual = [Entry(**item).clean(sources) for item in read_json(DATA / "manual.json")]
    archive_path = DATA / "archive.json"
    archive = read_json(archive_path)["items"]
    today = datetime.now(timezone.utc).date()
    fetcher = Fetcher()
    entries, failures, rows = [], 0, {}
    # Longer captions and RSS bodies are only for this run, never the tracked archive.
    path = os.environ.get("NEWS_EVIDENCE_FILE")
    evidence = {} if path and os.environ.get("OPENAI_NEWS_ENABLED") == "true" else None
    previous = {} if args.dry_run else health.history()
    baseline = Baselines() if not args.dry_run and os.environ.get("REVIEW_FILE") else None
    inputs = routes(today, evidence) + instagram_routes(os.environ.get("INSTAGRAM_ACCESS_TOKEN"), evidence)
    for source, channel, request, parse in inputs:
        stats, found, error = {}, [], None
        key = f"{source} / {channel}"
        try:
            raw = collect_channel(fetcher, channel, request, parse, stats)
            found = [entry.clean(sources) for entry in raw]
            if baseline and (source, channel) in CHANNELS:
                entries.extend(baseline.after_launch(key, found))
            else:
                entries.extend(found)
            logging.info("%s: %d items", key, len(found))
        except (CollectionError, ValueError, TypeError, KeyError, AttributeError,
                IndexError, OverflowError, HTTPException, OSError) as exc:
            error = exc
            # Public listing URLs are configured in code, unlike feed URLs.
            if isinstance(exc, CollectionError) and not callable(request):
                logging.warning("%s: %s", key, exc)
            else:
                logging.warning("%s: %s", key, type(exc).__name__)
            failures += 1
        row = rows[key] = health.result(stats, found, datetime.now(timezone.utc), error, previous.get(key))
        logging.info("%s: %s", key, row["status"])
        if row.get("snapshot"):
            logging.info("%s: snapshot %s, %d skipped", key, row["snapshot"], row["skipped"])
        for issue in row["issues"]:
            # Do not log bad URLs or raw responses from private subscriptions.
            logging.warning("%s: %s", key, health.FIX[issue])
    health.report(rows)
    merged = merge(archive, [*manual, *entries], sources, today.isoformat())
    broken = any(r["issues"] for r in rows.values())
    logging.info("%d items in archive (+%d); %s",
                 len(merged), len(merged) - len(archive), health.totals(rows))
    if failures == len(inputs) or args.strict and broken:
        return 1
    if not args.dry_run:
        write_json(archive_path, {"items": merged})
        if baseline:
            baseline.save()
        if evidence is not None:
            write_json(Path(path), evidence)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
