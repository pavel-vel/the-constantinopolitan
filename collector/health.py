"""Non-editorial channel telemetry. Never persist feed URLs, captions or errors."""
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
from pathlib import Path
import re

from .archive import read_json, write_json
from .transport import VerificationRequired

# A timestamp can measure content age rather than the last successful fetch.
QUIET_AFTER = timedelta(hours=36)
FIX = {
    "regression": "A previously seen newer post is missing. Check the original page for deletions or a feed rollback.",
    "clock": "Missing or invalid feed timestamp. Check the source date.",
    "partial": "Some posts had unrecognized links, authors, dates or captions. Check the provider format.",
    "unavailable": "Could not read the listing. Check availability and the collector log.",
    "verification": "The publisher requires browser verification. Check its events page directly.",
    "empty": "No usable entries. Check the source format.",
    "credentials": "Check the feed subscription or account credentials in Actions.",
    "changed": "The listing format or origin did not match. Check the source.",
}


def failure(exc):
    if isinstance(exc, VerificationRequired):
        return "verification"
    reason = str(exc)
    if any(key in reason for key in ("FETCHRSS_", "ACCESS_TOKEN", "API returned HTTP 40", "HTTP 401")):
        return "credentials"
    if "No usable entries" in reason:
        return "empty"
    if any(key in reason for key in ("HTTP ", "request failed", "Request failed", "Could not read", "robots.txt")):
        return "unavailable"
    return "changed"


def result(stats, entries, now, error=None, previous=None):
    row = dict(stats)
    issues = []
    quiet = not entries
    previous = previous or {}
    newest = row.get("newest_post")
    # Compare only original posts from the same feed. Never infer a missing
    # Facebook post from activity on a different platform or from age alone.
    known = previous.get("last_post")
    if error is not None:
        issues.append(failure(error))
    else:
        stamp = row.get("snapshot", newest)
        if stamp:
            observed = datetime.fromisoformat(stamp)
            if observed > now + timedelta(minutes=10):
                issues.append("clock")
            elif now - observed > QUIET_AFTER:
                quiet = True
        elif "snapshot" in row:
            issues.append("clock")
        if row.get("skipped"):
            issues.append("partial")
        if newest and not issues:
            if datetime.fromisoformat(newest) > now + timedelta(minutes=10):
                issues.append("clock")
            elif known and newest < known:
                issues.append("regression")
            else:
                known = newest
    if known:
        row["last_post"] = known
    # Some channels return a rolling list without a feed timestamp. Track
    # unchanged content regardless of order, retaining only an opaque digest.
    if not issues:
        content = sorted((item.url, item.title, item.description, item.published or "", item.event or "")
                         for item in entries)
        row["fingerprint"] = hashlib.sha256(repr(content).encode()).hexdigest()
        unchanged = previous.get("fingerprint") == row["fingerprint"]
        changed = previous.get("changed") if unchanged else None
        row["changed"] = changed or now.isoformat()
        if changed and now - datetime.fromisoformat(changed) > QUIET_AFTER:
            quiet = True
    row.update(status="broken" if issues else "quiet" if quiet else "healthy",
               issues=issues, count=len(entries), checked=now.isoformat(),
               latest=max((item.published for item in entries if item.published), default=None))
    return row


def totals(rows):
    checks = len(rows)
    sources = len({key.partition(" / ")[0] for key in rows})
    scope = (f"{checks} {'check' if checks == 1 else 'checks'} across "
             f"{sources} {'source' if sources == 1 else 'sources'}")
    counts = [f"{sum(r['status'] == status for r in rows.values())} {status}"
              for status in ("healthy", "quiet", "broken")]
    return " · ".join([scope, *counts])


def summary(rows):
    lines = [f"### Collection · {totals(rows)}",
             "Counts include reviewed items. Times are UTC. Quiet means readable with no eligible items "
             "or over 36 hours without a content change or recent social feed date.", "",
             "| Source | Channel | Items | Newest eligible date | RSS snapshot or latest original | Result |",
             "|---|---|---:|---|---|---|"]
    for key, row in rows.items():
        name, channel = key.split(' / ', 1)
        status = row["status"].capitalize()
        if row["issues"]:
            status += " · " + ", ".join(row["issues"])
        if row.get('fallback'):
            status += ' via ' + row['fallback']
        if row.get('skipped'):
            status += f" ({row['skipped']} skipped)"
        stamp = (row.get('snapshot') or row.get('newest_post') or '—')[:16].replace('T', ' ')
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
        # Old reports treated age alone as an error. Do not send a spurious
        # recovery on migration, or for any quiet/healthy transition.
        if row['issues'] == [i for i in old.get('issues', []) if i != "stale"]:
            continue
        if row['issues']:
            alerts.append(f"• {key} — " + " ".join(FIX[i] for i in row['issues']))
        else:
            cleared.append(f"• {key}" + (" (quiet)" if row["status"] == "quiet" else ""))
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


def receipt(*, compact=False):
    """A small status line on the existing Slack receipt, even on quiet days."""
    path = os.environ.get("SOURCE_REPORT")
    if not path:
        return ""
    try:
        rows = read_json(Path(path))
    except (OSError, ValueError):
        return "\nSource report unavailable."
    text = "\n" + totals(rows) + "."
    details = () if compact else ("quiet", "broken")
    for status in details:
        names = [name for name, row in rows.items() if row["status"] == status]
        if names:
            # Keep routine receipts small even when most institutions are quiet.
            limit = 3 if status == "quiet" else len(names)
            text += "\n" + status.capitalize() + " — " + ", ".join(names[:limit])
            if len(names) > limit:
                text += f" and {len(names) - limit} more"
    run = os.environ.get("GITHUB_RUN_ID", "")
    if re.fullmatch(r'\d+', run):
        text += f" <https://github.com/pavel-vel/the-constantinopolitan/actions/runs/{run}|Source report>"
    return text


def history_path():
    state = Path(os.environ['REVIEW_FILE']).with_name('source-health.json')
    if state.is_symlink() or state.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Source history must be in private review storage.")
    return state


def history():
    # Standalone diagnostics never open the private review store.
    if not os.environ.get("REVIEW_FILE"):
        return {}
    state = history_path()
    return read_json(state) if state.exists() else {}


def main():
    from .slack_review import Slack
    report_path = Path(os.environ["SOURCE_REPORT"])
    state = history_path()
    rows = read_json(report_path)
    if not rows:
        raise ValueError("Missing source report.")
    previous = history()
    updated = reconcile(rows, previous, lambda message: Slack().post(message))
    write_json(state, updated)
    logging.info("Recorded source health without changing editorial decisions.")


if __name__ == '__main__':
    main()
