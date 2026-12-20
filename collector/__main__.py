import argparse
import logging
import os
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

from .adapters import checked, routes
from .archive import DATA, Entry, merge, read_json, write_json
from .instagram import instagram_routes
from .transport import CollectionError, Fetcher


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
    entries, failures = [], 0
    # Longer captions and RSS bodies are only for this run, never the tracked archive.
    path = os.environ.get("NEWS_EVIDENCE_FILE")
    evidence = {} if path and os.environ.get("OPENAI_NEWS_ENABLED") == "true" else None
    inputs = routes(today, evidence) + instagram_routes(os.environ.get("INSTAGRAM_ACCESS_TOKEN"), evidence)
    for source, channel, request, parse in inputs:
        try:
            results = parse(request() if callable(request) else fetcher.get(request))
            found = list(islice(results, 4)) if channel.endswith("volumes") or channel.endswith("catalog") else list(results)
            checked(found, channel)
            entries.extend([entry.clean(sources) for entry in found])
            logging.info("%s / %s: %d items", source, channel, len(found))
        except (CollectionError, ValueError, TypeError, KeyError) as error:
            failures += 1
            logging.warning("%s / %s: %s", source, channel, error)

    merged = merge(archive, [*manual, *entries], sources, today.isoformat())
    logging.info("%d items in archive (+%d); %d/%d channels healthy",
                 len(merged), len(merged) - len(archive), len(inputs) - failures, len(inputs))
    if failures == len(inputs) or args.strict and failures:
        return 1
    if not args.dry_run:
        write_json(archive_path, {"items": merged})
        if evidence is not None:
            write_json(Path(path), evidence)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
