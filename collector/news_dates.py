"""Only publish source-backed calendar rows the editor actually saw in Slack."""
import calendar
from datetime import date
import re
import unicodedata

LABELS = ("Conference", "Congress", "Workshop", "Lecture", "Seminar", "Exhibition",
          "Course", "Symposium", "Event", "Registration opens", "Application deadline", "Registration deadline",
          "Submission deadline", "Proposal deadline", "Abstract deadline", "Reference deadline")
FIELDS = ("label", "title", "start", "end", "location", "quote")
SCHEMA = {
    "type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": list(FIELDS),
        "properties": {k: {"type": "string"} for k in FIELDS}
        | {"label": {"type": "string", "enum": list(LABELS)}},
    },
}
PROMPT = """
Also propose calendar dates supported directly by evidence. Return dates=[] when none.
Only include upcoming, explicitly dated public lectures, conferences, workshops, exhibitions,
courses, explicit registration openings and real submission, application or registration deadlines.
Use "Registration opens" for the first day of registration. Never label that as a deadline.
Include the lecture itself separately, even when the speaker is described as "will speak" or
"will discuss". Use the same event title for its opening, deadline and lecture. Never use publication dates,
historical anniversaries, funding periods, possible visit windows or a review start as a deadline.
A call can have BOTH a deadline and a later event. Give each a separate row with the same concise
official title, plus venue or city if stated (otherwise empty). Use YYYY-MM-DD with inclusive
end, equal to start for one day. Include separate deadlines for different rounds with the round
in each title. If a single heading covers two dates, reuse the full passage including that heading
in BOTH quotes. Copy a short verbatim quote with the date, year and purpose
for each row. Omit links, contact details, guest lists, joining details and access codes.
Include any stated time and time zone in the News summary. Use at most four dates. Set
check_dates=true for uncertain, incomplete, conflicting or additional dates. Never guess."""
CHECK = "Check dates in the source. Unconfirmed dates will stay off the calendar."
HEADING = "Suggested calendar entries"
CHOICES = "✅ News and dates   ·   📰 News only   ·   ❌ Decline"


def evidence_match(quote, evidence):
    # Compare contiguous words, preserving accents, word order and numeric punctuation.
    def normalized(value):
        value = unicodedata.normalize("NFC", value).casefold()
        value = re.sub(r"[‐‑–—−]", "-", value)
        return re.findall(r"\d+(?:[.,:/]\d+)*|[^\W\d_]+|[-+%€£$]", value)
    words, source = normalized(quote), normalized(evidence)
    return bool(words) and any(source[i:i+len(words)] == words for i in range(len(source)))


def date_in_quote(day, text, end):
    """Match the actual date, including English month-first and shared ranges."""
    if re.search(rf"(?<!\d){day}(?!\d)", text):
        return True
    month = rf"(?:{calendar.month_name[day.month]}|{calendar.month_abbr[day.month]}\.?)"
    number = rf"0?{day.day}(?:st|nd|rd|th)?"
    sep = r"\s*(?:[-–—]|to|through)\s*"
    before = after = ""
    if day < end and day.year == end.year:
        last = rf"0?{end.day}(?:st|nd|rd|th)?"
        other = rf"(?:{calendar.month_name[end.month]}|{calendar.month_abbr[end.month]}\.?)"
        if day.month == end.month:
            before = rf"(?:{sep}{last})?"
            after = before
        else:
            after = rf"(?:{sep}(?:{last} {other}|{other} {last}))?"
    lead = rf"(?:{number}{before} {month}|{month} {number})"
    # Accept the last day of a month-first range, e.g. April 15–16, 2027.
    if day == end:
        lead = rf"(?:{lead}|{month} \d{{1,2}}{sep}{number})"
    return bool(re.search(rf"\b{lead}{after},? {day.year}\b", text, re.I))


# Require a date directly attached to the opening, even if a quote also
# mentions a later deadline or lecture. Keep the date in the source language.
_MONTH = "|".join([*calendar.month_name[1:], *calendar.month_abbr[1:]])
_DAY = rf"(?:\d{{4}}-\d\d-\d\d|(?:\d{{1,2}} (?:{_MONTH})|(?:{_MONTH}) \d{{1,2}}),? \d{{4}})"
_OPENING = re.compile(
    rf"\bregistration(?: for [^.!?;\d]{{1,100}})? (?:will open|opens|begins)(?: on)?[: ]+({_DAY})\b"
    rf"|\b({_DAY}) (?:as |is )?(?:the )?opening of registration\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:cancelled|canceled|postponed|rescheduled|TBC|tentative)\b", re.I)
_UNSAFE = re.compile(r"[<>\n\r@|·]|https?:|www\.|zoom\.|meet\.google|passcode|password|meeting ID", re.I)
_SPEAKER = re.compile(rf"\bOn ({_DAY})\b[^.!?;]{{0,180}}?\bwill (?:speak|discuss|present)\b", re.I)
_DATE_FIELD = re.compile(rf"\bDate:\s*({_DAY})\b", re.I)


def opening_days(text):
    for match in _OPENING.finditer(text):
        value = match[1] or match[2]
        try:
            if "-" in value:
                yield date.fromisoformat(value)
            else:
                first, second, year = value.replace(",", "").split()
                day, month = (first, second) if first.isdigit() else (second, first)
                yield date(int(year), list(calendar.month_abbr).index(month[:3].title()), int(day))
        except ValueError:
            continue


def lecture_on(day, text):
    # A speaker sentence or a single dated lecture listing can corroborate
    # the date supplied by the collector, even when the quote lacks “lecture”.
    speakers = _SPEAKER.findall(text)
    fields = _DATE_FIELD.findall(text)
    return ((len(speakers) == 1 and date_in_quote(day, speakers[0], day))
            or (len(fields) == 1 and date_in_quote(day, fields[0], day)
                and re.search(r"\blecture\b", text, re.I)))


def supported(row, evidence, today):
    label, title, first, last, location, quote = (row[k] for k in FIELDS)
    if not all(isinstance(row[k], str) for k in FIELDS):
        return False
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    if not (label in LABELS and 3 <= len(title) <= 135 and len(location) <= 90
            and today <= start <= end and (end-start).days <= 365
            and first == str(start) and last == str(end) and 12 <= len(quote) <= 450
            and evidence_match(quote, evidence) and date_in_quote(start, quote, end) and date_in_quote(end, quote, end)):
        return False
    if _UNSAFE.search(title + " " + location):
        return False
    if _UNCERTAIN.search(quote) or re.search(r"\bpublished on\b", quote, re.I):
        return False
    if label == "Registration opens":
        return start == end and start in opening_days(quote)
    if start in opening_days(evidence):
        return False
    if label == "Lecture" and start == end and lecture_on(start, quote):
        return True
    if label.endswith("deadline"):
        return start == end and re.search(
            r"deadlin|due\b|clos(?:e|ing)|apply|applicat|submit|proposals?|abstracts?|register|submiss|references?", quote, re.I)
    return re.search(r"lecture|present|seminar|symposium|congress|conference|meeting|workshop|colloqu|"
                     r"course|school|exhibition|webinar|event|talk|take place|held|programme|roundtable", quote, re.I)


# If one explicit heading governs several rounds, the second quoted fragment
# may lack the word "deadline". Match only contiguous dated rows with named
# rounds. Parenthesised study periods are never themselves application dates.
_MONTHS = "|".join(calendar.month_name[1:])
_ROUND = re.compile(
    rf"(\d{{1,2}}) ({_MONTHS}) (\d{{4}}) for (?:the )?"
    r"((?:spring|summer|autumn|fall|winter|first|second|third|final)"
    r"(?: semester| term| session| round| intake| call)?(?: \d{4})?)"
    r"(?=\s|[.,;)]|$)(?: \([^()]{1,90}\))?(?:[,;.]?\s*(?:and )?)", re.I)


def complete_rounds(facts, validated):
    if not any(row["label"] == "Application deadline" for row in validated):
        return validated
    body = facts["evidence"]
    heading = re.search(r"\bapplication deadlines\s*:\s*", body, re.I)
    title = re.sub(r"^call for applications\s*:\s*", "", facts.get("original_title", ""), flags=re.I)
    if not heading or not title:
        return validated
    offset = heading.end()
    rounds = {}
    while match := _ROUND.match(body, offset):
        day, month, year, term = match.groups()
        try:
            when = date(int(year), list(calendar.month_name).index(month.title()), int(day)).isoformat()
        except ValueError:
            return validated
        if when in rounds or term.casefold() in rounds.values():
            return validated
        rounds[when] = term.casefold()
        offset = match.end()
    known = [row for row in validated if row["label"] == "Application deadline" and row["start"] in rounds]
    if not known or not 2 <= len(rounds) <= 4 or len(validated)-len(known)+len(rounds) > 4:
        return validated
    result = [row for row in validated if row not in known]
    for when, term in rounds.items():
        if when < facts["today_sofia"]:
            continue
        row = dict(label="Application deadline", start=when, end=when, location="", title=title+", "+term)
        if not supported(dict(row, quote=body[heading.start():offset].strip()), body,
                         date.fromisoformat(facts["today_sofia"])):
            return validated
        result.append(row)
    return result


def complete_lecture(facts, rows, today):
    """Offer an unambiguous single lecture and its sign-up date for Slack review."""
    if facts.get("category") != "lecture" or not facts.get("event_or_deadline"):
        return rows
    body = facts["evidence"]
    if _UNCERTAIN.search(body):
        return rows
    try:
        when = date.fromisoformat(facts["event_or_deadline"])
    except (TypeError, ValueError):
        return rows
    openings = set(opening_days(body))
    if when < today or when in openings:
        return rows
    events = [r for r in rows if not r["label"].endswith("deadline") and r["label"] != "Registration opens"]
    if len(events) > 1 or any(r["start"] != str(when) or r["end"] != str(when) for r in events):
        return rows
    if events:
        event = events[0]
    else:
        title = facts.get("original_title", "")
        if not (lecture_on(when, body) and 3 <= len(title) <= 135 and not _UNSAFE.search(title)):
            return rows
        location = "Zoom" if re.search(r"\b(?:on|via|location:)\s+Zoom\b", body, re.I) else ""
        event = dict(label="Lecture", title=title, start=str(when), end=str(when), location=location)
        rows = [*rows, event]
    if len(openings) == 1:
        opening, = openings
        if today <= opening < when:
            # One title links the dates in the reader, even if the draft used a
            # shorter title for the registration reminder.
            rows = [r for r in rows if r["label"] != "Registration opens"]
            rows.append(dict(event, label="Registration opens", start=str(opening), end=str(opening)))
    return rows


def suggestions(result, facts):
    rows = result.get("dates", [])
    check = result.get("check_dates", False)
    out = []
    if not isinstance(rows, list) or len(rows) > 4:
        return {"check_dates": True}
    today = date.fromisoformat(facts["today_sofia"])
    for row in rows:
        try:
            if supported(row, facts["evidence"], today):
                public = {k: row[k] for k in FIELDS if k != "quote"}
                if public not in out:
                    out.append(public)
                continue
        except (TypeError, ValueError, KeyError):
            pass
        check = True
    out = complete_rounds(facts, out)
    completed = complete_lecture(facts, out, today)
    if len(completed) > 4:
        check = True
    elif completed != out:
        out = sorted(completed, key=lambda row: row["start"])
    return ({"dates": out} if out else {}) | ({"check_dates": True} if check else {})


def calendar_text(draft):
    lines = []
    if draft.get("dates"):
        lines.append(HEADING)
        for row in draft["dates"]:
            span = row["start"]
            if row["end"] != span:
                span += " to " + row["end"]
            lines.append(" · ".join(filter(None, (span, row["label"], row["title"], row["location"]))))
    if draft.get("check_dates"):
        lines.append(CHECK)
    return "\n".join(lines)


def parse_calendar(text):
    """Parse only the canonical display format. Caller checks its recorded hash."""
    lines = text.splitlines()
    result = {}
    if lines and lines[-1] == CHECK:
        lines.pop()
        result["check_dates"] = True
    if lines:
        if not (2 <= len(lines) <= 5 and lines[0] == HEADING):
            raise ValueError("Invalid calendar preview")
        result["dates"] = []
        for line in lines[1:]:
            span, label, title, *location = line.split(" · ")
            first, _, last = span.partition(" to ")
            result["dates"].append(dict(label=label, title=title, start=first, end=last or first,
                                        location=location[0] if location else ""))
    if calendar_text(result) != text:
        raise ValueError("Calendar preview changed")
    return result
