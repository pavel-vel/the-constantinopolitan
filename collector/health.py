"""Non-editorial channel telemetry. Never persist feed URLs, captions or errors."""
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import re

from .archive import read_json, write_json

# Free Facebook snapshots normally update daily. Allow one overnight gap.
MAX_SNAPSHOT_AGE = timedelta(hours=36)
FIX = {
    "stale": "FetchRSS snapshot over 36 hours old. Check My Feeds for a paused subscription.",
    "clock": "No reliable snapshot time. Check the feed’s channel date.",
    "partial": "Some posts had unrecognized links, authors, dates or captions. Check the provider format.",
    "unavailable": "Could not read the listing. Check availability and the collector log.",
    "empty": "No usable entries. Check the source format.",
    "credentials": "Check the feed subscription or account credentials in Actions.",
    "changed": "The listing format or origin did not match. Check the source.",
}


def failure(exc):
    reason = str(exc)
    if any(key in reason for key in ("FETCHRSS_", "ACCESS_TOKEN", "API returned HTTP 40", "HTTP 401")):
        return "credentials"
    if "No usable entries" in reason:
        return "empty"
    if any(key in reason for key in ("HTTP ", "request failed", "Request failed", "Could not read", "robots.txt")):
        return "unavailable"
    return "changed"


def result(stats, entries, now, error=None):
    row = dict(stats)
    issues = []
    if error is not None:
        issues.append(failure(error))
    elif 'snapshot' in row:
        stamp = row['snapshot']
        if not stamp or datetime.fromisoformat(stamp) > now + timedelta(minutes=10):
            issues.append("clock")
        elif now - datetime.fromisoformat(stamp) > MAX_SNAPSHOT_AGE:
            issues.append("stale")
        if row.get('skipped'):
            issues.append("partial")
    row.update(issues=issues, count=len(entries), checked=now.isoformat(),
               latest=max((item.published for item in entries if item.published), default=None))
    return row


def summary(rows):
    failures = sum(bool(r['issues']) for r in rows.values())
    lines = [f"### Collection · {len(rows)-failures}/{len(rows)} channels clear",
             "Counts include previously reviewed items. Times are UTC. A quiet page can still be healthy.", "",
             "| Source | Channel | Items | Newest publication | Feed snapshot | Result |",
             "|---|---|---:|---|---|---|"]
    for key, row in rows.items():
        name, channel = key.split(' / ', 1)
        status = ', '.join(row['issues']) or 'OK'
        if row.get('fallback'):
            status += ' via ' + row['fallback']
        if row.get('skipped'):
            status += f" ({row['skipped']} skipped)"
        stamp = (row.get('snapshot') or '—')[:16].replace('T', ' ')
        lines.append(f"| {name} | {channel} | {row['count']} | {row.get('latest') or '—'} | {stamp} | {status} |")
    return '\n'.join(lines) + '\n'


def report(rows):
    if path := os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(path, 'a', encoding='utf-8') as out:
            out.write(summary(rows))
    if path := os.environ.get('SOURCE_REPORT'):
        write_json(Path(path), rows)


def reconcile(rows, previous, send):
    """Report each change once, including recovery. Persist only after delivery."""
    alerts, cleared = [], []
    for key, row in rows.items():
        old = previous.get(key, {})
        if row['issues']:
            row['last_clear'] = old.get('last_clear')
        else:
            row['last_clear'] = row['checked']
        if row['issues'] == old.get('issues', []):
            continue
        if row['issues']:
            alerts.append(f"• {key} — " + " ".join(FIX[i] for i in row['issues']))
        else:
            cleared.append(f"• {key}")
    if alerts or cleared:
        parts = []
        if alerts:
            parts.extend(["*News collection needs attention*", *alerts])
        if cleared:
            parts.extend(["*Collection restored*", *cleared])
        run = os.environ.get("GITHUB_RUN_ID", "")
        if re.fullmatch(r'\d+', run):
            parts.append(f"<https://github.com/pavel-vel/the-constantinopolitan/actions/runs/{run}|View source report>")
        send('\n'.join(parts))
    return rows


def receipt():
    """A small status line on the existing Slack receipt, even on quiet days."""
    path = os.environ.get("SOURCE_REPORT")
    if not path:
        return ""
    try:
        rows = read_json(Path(path))
    except (OSError, ValueError):
        return "\nSource report unavailable."
    ok = sum(not r['issues'] for r in rows.values())
    text = f"\n{ok}/{len(rows)} source checks clear."
    stamps = [r["snapshot"] for r in rows.values() if r.get("snapshot")]
    if stamps:
        from zoneinfo import ZoneInfo
        oldest = datetime.fromisoformat(min(stamps)).astimezone(ZoneInfo("Europe/Sofia"))
        text += f" Oldest Facebook snapshot {oldest:%d %b, %H:%M} Sofia."
    run = os.environ.get("GITHUB_RUN_ID", "")
    if re.fullmatch(r'\d+', run):
        text += f" <https://github.com/pavel-vel/the-constantinopolitan/actions/runs/{run}|Source report>"
    return text


def main():
    from .slack_review import Slack
    report_path = Path(os.environ["SOURCE_REPORT"])
    state = Path(os.environ['REVIEW_FILE']).with_name('source-health.json')
    if state.is_symlink() or state.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Source history must be in private review storage.")
    rows = read_json(report_path)
    if not rows:
        raise ValueError("Missing source report.")
    previous = read_json(state) if state.exists() else {}
    updated = reconcile(rows, previous, lambda message: Slack().post(message))
    write_json(state, updated)
    logging.info("Recorded source health without changing editorial decisions.")


if __name__ == '__main__':
    main()
