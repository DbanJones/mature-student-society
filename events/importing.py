"""A spreadsheet of events in, draft events out, and drafts onto the calendar.

How it is used
--------------
The committee plans a term in a spreadsheet (a term card: one row per
event, in Excel or Google Sheets), and an admin uploads it on Admin ->
Events -> Import. Every row becomes a draft. Nothing is on the calendar,
in the What's On mailer or in anyone's calendar feed until it is added.
The admin checks the drafts, fixes what the sheet didn't say clearly (a
missing tag, a date the site couldn't read), and adds them all at once,
or a few at a time as each is confirmed. Uploading the same sheet twice
is caught: its rows are flagged as duplicates of the first upload's.

Reading the sheet
-----------------
The first row (of the first ten) that names a title column and at least
one other known column is the heading row, so a title line above it is
fine. Columns are matched by their headings, in any order, under the
usual names (see COLUMNS); others are ignored. Rows with no title and no
date, and lines with one cell and no date (a "Week 3" heading, say), are
passed over and listed.

Dates are read day first, as in Britain (3/4/2027 is 3 April) unless that
can't be right (4/13/2027 is 13 April); "12 Dec", "Sat 12 December 2026",
2026-12-12 and Excel's own dates all work, and a date without a year is
the next one to come. Times can be 19:30, 7.30pm, 7pm, 1930 or a range
(7-9pm). A bare hour from 1 to 7 is read as the evening, and says so.
"""

import csv
import datetime
import difflib
import io
import re

from django.db import transaction
from django.utils import timezone

from core.richtext import richtext_problem

from .models import Category, DraftEvent, Event, EventImport

MAX_ROWS = 300  # events in one upload: a busy term card is fifty
MAX_BYTES = 5 * 1024 * 1024
DEFAULT_LENGTH = datetime.timedelta(hours=2)  # as on the event form
FORMAL_SLUG = "formal-exchange"  # formals are listed by members, not imported

# Each field and the headings it goes by, compared without case, spaces or
# punctuation: "Start time", "start-time" and "STARTTIME" are the same.
COLUMNS = {
    "title": ("title", "event", "eventname", "eventtitle", "name", "what", "activity"),
    "date": ("date", "day", "eventdate", "startdate", "when"),
    "start": ("starttime", "start", "time", "times", "from", "starts", "begins", "kickoff"),
    "end": ("endtime", "end", "finish", "finishtime", "until", "to", "ends", "enddate"),
    "location": ("location", "venue", "where", "place", "address"),
    "tag": ("tag", "category", "group", "type", "club"),
    "description": ("description", "details", "info", "information", "about", "blurb", "notes"),
    "capacity": ("capacity", "places", "spaces", "limit", "max", "maximum", "maxattendees", "tickets"),
    "members_only": ("membersonly", "private", "hidden", "hidefrompublic"),
    "official": ("official", "officialevent", "tagged"),
    "host": ("host", "hostedby", "organiser", "organizer", "runby", "lead", "contact"),
}
LABELS = {
    "title": "Title", "date": "Date", "start": "Start time", "end": "End time", "location": "Location",
    "tag": "Tag", "description": "Description", "capacity": "Capacity", "members_only": "Members only",
    "official": "Official", "host": "Host",
}
HEADING_KEYS = {name: key for key, names in COLUMNS.items() for name in names}

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9,
    "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
WEEKDAY = r"(?:mon|tue|tues|wed|weds|thu|thur|thurs|fri|sat|sun)[a-z]*\.?,?\s+"
ISO_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?=$|[T\s])")
NUM_DATE = re.compile(rf"(?:{WEEKDAY})?(\d{{1,2}})[/.\-](\d{{1,2}})(?:[/.\-](\d{{2,4}}))?(?=$|[\s,])")
DAY_MONTH = re.compile(rf"(?:{WEEKDAY})?(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]{{3,9}})\.?,?(?:\s+(\d{{4}}))?(?=$|[\s,])")
MONTH_DAY = re.compile(rf"(?:{WEEKDAY})?([a-z]{{3,9}})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?(?:\s+(\d{{4}}))?(?=$|[\s,])")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
CLOCK = re.compile(r"(\d{1,2})(?:[:.h](\d{2}))?(?::\d{2})?\s*([ap])?\.?m?\.?")
RANGE = re.compile(r"\s*(?:-|–|—|\bto\b|\buntil\b|\btill\b)\s*")
EXCEL_EPOCH = datetime.datetime(1899, 12, 30)
YES = {"yes", "y", "true", "1", "x", "✓", "✔", "members", "membersonly", "private", "official"}
NO = {"no", "n", "false", "0", "public", "everyone", "open"}


class ImportProblem(ValueError):
    """The upload can't be read as a sheet of events; the message says why."""


def norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


# --- dates and times ---------------------------------------------------------

def _with_year(day, month, year, today):
    """The date, with a missing year filled in as the next one to come
    (anything up to three months back still counts as this year)."""
    if year is None:
        year = today.year
        candidate = datetime.date(year, month, day)
        if candidate < today - datetime.timedelta(days=90):
            year += 1
    elif year < 100:
        year += 2000
    return datetime.date(year, month, day)


def _excel(value):
    """An Excel date or time (days since 30 December 1899) as a datetime, to the minute."""
    moment = EXCEL_EPOCH + datetime.timedelta(days=value)
    return (moment + datetime.timedelta(seconds=30)).replace(second=0, microsecond=0)


def read_date(text, today):
    """``(date, rest, problem)``: the date at the start of ``text``, the text
    after it (a time, perhaps) and why it couldn't be read, if it couldn't."""
    text = " ".join(str(text or "").split())
    lowered = text.lower()
    if not text:
        return None, "", None
    if NUMBER.fullmatch(text):
        value = float(text)
        if 20000 <= value < 80000:  # Excel's dates: 1954 to 2119
            moment = _excel(value)
            rest = moment.strftime("%H:%M") if value % 1 else ""
            return moment.date(), rest, None
        return None, text, None
    try:
        found = ISO_DATE.match(lowered)
        if found:
            year, month, day = (int(part) for part in found.groups())
            return datetime.date(year, month, day), text[found.end():], None
        found = NUM_DATE.match(lowered)
        if found:
            first, second = int(found.group(1)), int(found.group(2))
            day, month = (second, first) if second > 12 and first <= 12 else (first, second)
            year = int(found.group(3)) if found.group(3) else None
            return _with_year(day, month, year, today), text[found.end():], None
        for pattern, day_at, month_at in ((DAY_MONTH, 1, 2), (MONTH_DAY, 2, 1)):
            found = pattern.match(lowered)
            if found and found.group(month_at) in MONTHS:
                year = int(found.group(3)) if found.group(3) else None
                day = int(found.group(day_at))
                return _with_year(day, MONTHS[found.group(month_at)], year, today), text[found.end():], None
    except ValueError:
        return None, "", f"There is no such date as “{text}”"
    return None, text, None


def read_time(text):
    """``(time, guessed)`` for one time of day, or ``(None, False)``.
    ``guessed`` is true when a bare hour from 1 to 7 was read as the evening."""
    text = " ".join(str(text or "").split()).lower().strip(" ,;@")
    if text.startswith("at "):
        text = text[3:]
    if text in ("noon", "midday", "12 noon"):
        return datetime.time(12, 0), False
    if text == "midnight":
        return datetime.time(0, 0), False
    if NUMBER.fullmatch(text) and float(text) < 1:  # Excel's own times: a fraction of a day
        moment = _excel(float(text))
        return moment.time(), False
    if re.fullmatch(r"\d{3,4}", text):  # 1930, 930
        text = text[:-2] + ":" + text[-2:]
    found = CLOCK.fullmatch(text)
    if not found:
        return None, False
    hour, minute, half = int(found.group(1)), int(found.group(2) or 0), found.group(3)
    if minute > 59 or hour > 23 or (half and not 1 <= hour <= 12):
        return None, False
    guessed = False
    if half == "p" and hour < 12:
        hour += 12
    elif half == "a" and hour == 12:
        hour = 0
    elif not half and 1 <= hour <= 7:
        hour, guessed = hour + 12, True
    return datetime.time(hour, minute), guessed


def read_times(text):
    """``(start, end, guessed)`` from a time or a range such as "7-9pm"."""
    parts = RANGE.split(" ".join(str(text or "").split()).lower(), maxsplit=1)
    start, guessed = read_time(parts[0])
    if len(parts) == 1:
        return start, None, guessed
    end, end_guessed = read_time(parts[1])
    # "7-9pm": the pm on the end belongs to the start too (but not in "11-1pm").
    if start and end and re.search(r"p\.?m", parts[1]) and not re.search(r"[ap]\.?m", parts[0]):
        as_pm, _ = read_time(parts[0] + "pm")
        if as_pm and as_pm <= end:
            start, guessed = as_pm, False
    return start, end, guessed or end_guessed


# --- the sheet -----------------------------------------------------------------

def find_headings(rows):
    """``(row index, {column index: field}, {field: the sheet's heading})``
    for the heading row, or (None, {}, {})."""
    for index, row in enumerate(rows[:10]):
        columns, headings = {}, {}
        for col, cell in enumerate(row):
            key = HEADING_KEYS.get(norm(cell))
            if key and key not in headings:
                columns[col], headings[key] = key, str(cell).strip()
        if "title" in headings and len(headings) >= 2:
            return index, columns, headings
    return None, {}, {}


def match_tag(text, tags):
    """The tag a cell names, by name or address, without minding case,
    emoji or a trailing s ("Pub night" is "Pub Nights")."""
    wanted = norm(text)
    if not wanted:
        return None
    for tag in tags:
        for name in (norm(tag.name), norm(tag.slug)):
            if wanted in (name, name.rstrip("s")) or wanted.rstrip("s") == name.rstrip("s"):
                return tag
    return None


def read_yes_no(text):
    value = norm(text) or str(text or "").strip()
    if not value:
        return None
    if value in YES:
        return True
    if value in NO:
        return False
    return "?"


def read_row(cells, columns, row_number, *, tags, today, defaults):
    """One spreadsheet row as an unsaved DraftEvent, or None for a row that
    isn't an event: no title and no date, or one cell alone with no date
    (a heading such as "Week 3")."""
    from accounts.flairs import find_member

    values = {}
    for col, key in columns.items():
        raw = str(cells[col]) if col < len(cells) else ""
        # A description keeps its line breaks; every other cell is one line.
        values[key] = raw.strip() if key == "description" else " ".join(raw.split())
    if not any(values.values()):
        return None
    when = values.get("date") or values.get("start")
    if not when and (not values.get("title") or sum(1 for value in values.values() if value) == 1):
        return None
    draft = DraftEvent(row=row_number, issues={}, remarks=[], given=[])
    issues, remarks, given = draft.issues, draft.remarks, draft.given

    title = values.get("title", "")
    if len(title) > 140:
        remarks.append("The title was cut to 140 characters.")
    draft.title = title[:140]
    location = values.get("location", "")
    if len(location) > 200:
        remarks.append("The location was cut to 200 characters.")
    draft.location = location[:200]

    # When: a date column, or a start column holding the date and time.
    day, after_date, problem = read_date(values.get("date", ""), today)
    start_time = end_time = None
    guessed = False
    start_text = values.get("start", "")
    if start_text:
        start_day, rest, start_problem = read_date(start_text, today)
        if start_day:
            day = day or start_day
            start_text = rest
        problem = problem or start_problem
    time_text = start_text or after_date
    if time_text.strip(" ,;@-"):
        start_time, end_time, guessed = read_times(time_text)
        if start_time is None:
            issues["start"] = f"Couldn't read the start time “{time_text.strip()}”"
    if day is None:
        issues["start"] = problem or (
            f"Couldn't read the date “{values.get('date') or values.get('start')}”"
            if values.get("date") or values.get("start") else "No date"
        )
    elif start_time is None and "start" not in issues:
        issues["start"] = "No start time: the sheet gives only the date"
    if day is not None:
        draft.start = timezone.make_aware(datetime.datetime.combine(day, start_time or datetime.time(0, 0)))
    if guessed and start_time:
        remarks.append(f"Read “{time_text.strip()}” as the evening: add am if it's the morning.")

    end_text = values.get("end", "")
    if end_text and draft.start:
        end_day, rest, _problem = read_date(end_text, today)
        end_only, _end2, end_guessed = read_times(rest if end_day else end_text)
        if end_only is None:
            remarks.append(f"Couldn't read the end “{end_text}”: it is two hours after the start.")
        else:
            end_time = end_only
            if end_day and end_day != day:
                draft.end = timezone.make_aware(datetime.datetime.combine(end_day, end_only))
    if end_time and draft.start and draft.end is None:
        end = timezone.make_aware(datetime.datetime.combine(draft.start.date(), end_time))
        if end <= draft.start:
            end += datetime.timedelta(days=1)
            remarks.append("It ends after midnight, on the next day.")
        draft.end = end

    tag_text = values.get("tag", "")
    if tag_text:
        draft.category = match_tag(tag_text, tags)
        if draft.category is None:
            issues["category"] = f"No tag called “{tag_text}”: choose one"
    else:
        draft.category = defaults.get("category")

    description = values.get("description", "")
    trouble = richtext_problem(description)
    if trouble:
        issues["description"] = f"The description can't be shown: {trouble}"
    draft.description = description

    capacity = values.get("capacity", "")
    if capacity:
        digits = re.search(r"\d+", capacity)
        if digits and int(digits.group(0)) > 0:
            draft.capacity = int(digits.group(0))
        elif norm(capacity) not in ("unlimited", "nolimit", "none", "na", "any", "open"):
            remarks.append(f"Couldn't read the capacity “{capacity}”: no limit is set.")

    for field, key, default in (("members_only", "members_only", defaults.get("members_only", False)),
                                ("is_official", "official", defaults.get("official", False))):
        answer = read_yes_no(values.get(key, ""))
        if answer == "?":
            remarks.append(f"Couldn't read “{values[key]}” as yes or no for {LABELS[key].lower()}: "
                           f"it is {'yes' if default else 'no'}.")
            answer = None
        setattr(draft, field, default if answer is None else answer)
        if answer is not None:
            given.append(field)

    host_text = values.get("host", "")
    if host_text:
        draft.host = find_member(host_text)
        if draft.host is None:
            remarks.append(f"No member called “{host_text}”: whoever adds it will be the host.")

    # What the sheet said, for overwriting an event already on the calendar
    # (an upload's default tag, members-only or official setting doesn't count).
    for field, filled in (("title", draft.title), ("start", draft.start and "start" not in issues),
                          ("end", draft.end), ("location", values.get("location")),
                          ("category", tag_text and draft.category), ("description", description),
                          ("capacity", draft.capacity), ("host", draft.host)):
        if filled:
            given.append(field)
    return draft


def read_upload(upload):
    """The rows of an uploaded .xlsx or .csv file."""
    from panel.sheets import SheetError, read_rows

    if upload.size > MAX_BYTES:
        raise ImportProblem("That file is too big: a sheet of events is well under 5 MB.")
    try:
        return read_rows(upload)
    except SheetError as exc:
        raise ImportProblem(str(exc)) from exc


def create_import(rows, *, file_name, user, defaults, today=None):
    """Save an EventImport and a DraftEvent for each event row."""
    today = today or timezone.localdate()
    header_at, columns, headings = find_headings(rows)
    if header_at is None:
        raise ImportProblem(
            "Couldn't find the headings. The first row should name the columns: Title, Date, "
            "Start time and so on. Download the template to see the layout."
        )
    if "date" not in headings and "start" not in headings:
        raise ImportProblem("There's no Date column, so the site can't tell when the events are.")
    tags = list(Category.objects.exclude(slug=FORMAL_SLUG))
    drafts, skipped = [], []
    for index in range(header_at + 1, len(rows)):
        cells = rows[index]
        draft = read_row(cells, columns, index + 1, tags=tags, today=today, defaults=defaults)
        if draft is None:
            if any(str(cell).strip() for cell in cells):
                text = next(str(cell).strip() for cell in cells if str(cell).strip())
                skipped.append({"row": index + 1, "text": text[:80]})
            continue
        if len(drafts) >= MAX_ROWS:
            raise ImportProblem(f"That sheet has more than {MAX_ROWS} events: split it into smaller sheets.")
        drafts.append(draft)
    if not drafts:
        raise ImportProblem("There are no events under the headings: each needs at least a title or a date.")
    with transaction.atomic():
        batch = EventImport.objects.create(
            file_name=file_name[:200], uploaded_by=user, columns=headings, skipped=skipped,
        )
        for draft in drafts:
            draft.batch = batch
        DraftEvent.objects.bulk_create(drafts)
    return batch


# --- checking and adding ---------------------------------------------------------

SIMILAR = 0.8  # how alike two titles must be to look like the same event
TAG_PROBLEM = "No tag: choose one"
FIELDS_FROM_KEYS = {
    "title": "title", "date": "start", "start": "start", "end": "end", "location": "location",
    "tag": "category", "description": "description", "capacity": "capacity",
    "members_only": "members_only", "official": "is_official", "host": "host",
}


def is_pending(draft):
    """Not dealt with yet: not on the calendar (or its event was deleted
    since), and not dropped in favour of an event already there."""
    return not draft.event_id and draft.outcome != DraftEvent.Outcome.KEPT


def _title_words(title):
    return " ".join(re.sub(r"[^\w\s]", " ", str(title or "").lower()).split())


def title_likeness(one, other):
    """1.0 for the same title (ignoring case and punctuation), 0.9 when one
    holds the other ("Pub night" and "Pub night at The Eagle"), otherwise
    how alike the letters are."""
    one, other = _title_words(one), _title_words(other)
    if not one or not other:
        return 0.0
    if one == other:
        return 1.0
    if min(len(one), len(other)) >= 4 and (one in other or other in one):
        return 0.9
    return difflib.SequenceMatcher(None, one, other).ratio()


def _local_midnight(day):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


def calendar_matches(drafts):
    """For each pending draft with a title and a start, the event already
    on the calendar it looks like: the same day, and the same or a similar
    title. The closest wins, the same start time first. Cancelled events
    and formals don't count, nor an event someone said it differs from.
    Returns {draft: (event, why)}."""
    candidates = [d for d in drafts if is_pending(d) and d.start and d.title.strip()]
    if not candidates:
        return {}
    days = {timezone.localtime(d.start).date() for d in candidates}
    # Aware bounds, not __date: the SRCF's MySQL has no time zone tables.
    events = (Event.objects.filter(
        start__gte=_local_midnight(min(days)), start__lt=_local_midnight(max(days) + datetime.timedelta(days=1)),
        is_cancelled=False, formal_listing__isnull=True,
    ).exclude(category__slug=FORMAL_SLUG).select_related("category", "host"))
    by_day = {}
    for event in events:
        by_day.setdefault(timezone.localtime(event.start).date(), []).append(event)
    found = {}
    for draft in candidates:
        best = None
        for event in by_day.get(timezone.localtime(draft.start).date(), []):
            if event.pk == draft.different_from_id:
                continue
            likeness = title_likeness(draft.title, event.title)
            if likeness < SIMILAR:
                continue
            rank = (event.start == draft.start, likeness)
            if best is None or rank > best[0]:
                best = (rank, event)
        if best:
            (same_time, likeness), event = best
            at = timezone.localtime(event.start).strftime("%H:%M")
            if same_time:
                why = "The same title and time" if likeness == 1.0 else "A similar title at the same time"
            else:
                why = (f"The same title on the same day, at {at}" if likeness == 1.0
                       else f"A similar title on the same day, at {at}")
            found[draft] = (event, why)
    return found


def review(drafts, now=None):
    """Set on each draft ``.problems`` (what stops it going on the calendar
    as a new event), ``.duplicate_of`` and ``.duplicate_why`` (an event
    already on the calendar that it looks like) and ``.status``: "ready",
    "attention", "duplicate" (waiting for someone to choose), "added",
    "updated" (it overwrote an event) or "kept" (the calendar's event stays)."""
    now = now or timezone.now()
    matches = calendar_matches(drafts)
    pending = [draft for draft in drafts if is_pending(draft)]
    starts = {draft.start for draft in pending if draft.start}

    def key(title, start):
        return (_title_words(title), start)

    elsewhere = {}
    if starts:
        others = (DraftEvent.objects.filter(event__isnull=True, start__in=starts)
                  .exclude(outcome=DraftEvent.Outcome.KEPT)
                  .exclude(pk__in=[draft.pk for draft in drafts if draft.pk]).select_related("batch"))
        for other in others:
            elsewhere.setdefault(key(other.title, other.start), other)
    seen = {}
    for draft in drafts:
        draft.duplicate_of, draft.duplicate_why = matches.get(draft, (None, ""))
        if not is_pending(draft):
            draft.problems = []
            draft.status = draft.outcome if draft.outcome else "added"
            continue
        problems = list(draft.issues.values())
        if not draft.title.strip():
            problems.append("No title")
        if not draft.start and "start" not in draft.issues:
            problems.append("No date")
        if not draft.category_id and "category" not in draft.issues:
            problems.append(TAG_PROBLEM)
        if draft.start and draft.end and draft.end <= draft.start:
            problems.append("It ends before it starts")
        if draft.start and draft.start < now:
            problems.append("The start is in the past")
        if draft.start and draft.title.strip():
            found = key(draft.title, draft.start)
            if found in seen:
                problems.append(f"The same as row {seen[found].row}: delete one of them")
            elif found in elsewhere:
                other = elsewhere[found]
                problems.append(f"Also in “{other.batch.file_name}”, row {other.row}: delete one of them")
            seen.setdefault(found, draft)
        draft.problems = problems
        draft.status = "duplicate" if draft.duplicate_of else ("attention" if problems else "ready")
    return drafts


def _lock(draft):
    return DraftEvent.objects.select_for_update().select_related("category", "batch", "host").get(pk=draft.pk)


def add_to_calendar(draft, user):
    """Make the draft's event. Returns it, or None when the draft isn't
    ready: it needs attention, looks like an event already on the calendar,
    or was dealt with already (two admins pressing at once)."""
    with transaction.atomic():
        draft = _lock(draft)
        if not is_pending(draft):
            return None
        review([draft])
        if draft.problems or draft.duplicate_of:
            return None
        event = Event.objects.create(
            title=" ".join(draft.title.split()), description=draft.description, category=draft.category,
            location=draft.location, start=draft.start, end=draft.end or draft.start + DEFAULT_LENGTH,
            created_by=user, host=draft.host or user, capacity=draft.capacity,
            members_only=draft.members_only, is_official=draft.is_official,
        )
        draft.event, draft.outcome, draft.added_by, draft.added_at = event, DraftEvent.Outcome.ADDED, user, timezone.now()
        draft.save(update_fields=["event", "outcome", "added_by", "added_at"])
    return event


class Refused(ValueError):
    """The choice can't be carried out; the message says why."""


def _checked_match(draft, event_id):
    """The draft (locked) and the event it looks like, which must still be
    the one the page showed: the calendar may have changed since."""
    draft = _lock(draft)
    if not is_pending(draft):
        raise Refused(f"Row {draft.row} has been dealt with already.")
    review([draft])
    if draft.duplicate_of is None or draft.duplicate_of.pk != int(event_id or 0):
        raise Refused(f"The calendar has changed since the page was shown: look at row {draft.row} again.")
    return draft, draft.duplicate_of


def keep_existing(draft, event_id, user):
    """Drop the row: the event already on the calendar stays as it is."""
    with transaction.atomic():
        draft, event = _checked_match(draft, event_id)
        draft.outcome, draft.matched_event = DraftEvent.Outcome.KEPT, event
        draft.added_by, draft.added_at = user, timezone.now()
        draft.save(update_fields=["outcome", "matched_event", "added_by", "added_at"])
    return event


def overwrite_problems(draft):
    """What stops the row overwriting an event: anything that needs
    attention except the tag, which the event already has."""
    tag_issue = draft.issues.get("category")
    return [p for p in draft.problems if p not in (TAG_PROBLEM, tag_issue)]


def overwrite(draft, event_id, user):
    """Copy what the sheet filled in onto the event already on the calendar,
    as an edit on the event page would: everyone going stays on the list,
    capacity never drops below them, the waiting list moves up if there is
    room, and the people going are told if the time changes. Returns
    ``(event, notes)``: notes say what was left as it was, and why."""
    from .services import _promote_locked, tell_promoted
    from .views import tell_attendees_moved

    notes = []
    with transaction.atomic():
        draft, event = _checked_match(draft, event_id)
        blocking = overwrite_problems(draft)
        if blocking:
            raise Refused(f"Row {draft.row} can't overwrite the event yet: {blocking[0]}.")
        event = Event.objects.select_for_update().get(pk=event.pk)
        old_start, old_location = event.start, event.location
        given = set(draft.given)
        if "title" in given and draft.title.strip():
            event.title = " ".join(draft.title.split())
        if "start" in given and draft.start and "start" not in draft.issues:
            length = (event.end - event.start) if event.end else DEFAULT_LENGTH
            event.start = draft.start
            event.end = draft.end or event.start + length  # without an end, it keeps its length
        elif "end" in given and draft.end:
            event.end = draft.end
        if "location" in given:
            event.location = draft.location
        if "category" in given and draft.category_id:
            event.category = draft.category
        if "description" in given:
            event.description = draft.description
        if "capacity" in given and draft.capacity:
            going = event.going_count
            if draft.capacity < going:
                notes.append(f"its capacity stays at {event.capacity or 'no limit'}: {going} are already going, "
                             f"more than the sheet's {draft.capacity}")
            else:
                event.capacity = draft.capacity
        if "members_only" in given:
            event.members_only = draft.members_only
        if "is_official" in given:
            event.is_official = draft.is_official
        if "host" in given and draft.host_id:
            event.host = draft.host
        if event.location != old_location:
            event.latitude = event.longitude = event.geocoded_at = None  # look the new venue up again
        event.save()
        tell_promoted(event, _promote_locked(event))
        draft.event, draft.matched_event, draft.outcome = event, event, DraftEvent.Outcome.UPDATED
        draft.added_by, draft.added_at = user, timezone.now()
        draft.save(update_fields=["event", "matched_event", "outcome", "added_by", "added_at"])
    if event.start != old_start and event.start > timezone.now():
        tell_attendees_moved(event, old_start, actor=user)
    return event, notes


def add_as_different(draft, event_id, user):
    """The row is a different event from the one it looks like: say so,
    then add it as a new event if it is ready. Returns the new event, or
    None when the row still needs attention."""
    with transaction.atomic():
        draft, event = _checked_match(draft, event_id)
        draft.different_from = event
        draft.save(update_fields=["different_from"])
    return add_to_calendar(draft, user)


def reconsider(draft):
    """Undo "keep the calendar's event": the row waits for a choice again."""
    with transaction.atomic():
        draft = _lock(draft)
        if draft.outcome != DraftEvent.Outcome.KEPT:
            return False
        draft.outcome, draft.matched_event, draft.added_by, draft.added_at = "", None, None, None
        draft.save(update_fields=["outcome", "matched_event", "added_by", "added_at"])
    return True


def _when(start, end, given_end=True):
    if not start:
        return "—"
    start = timezone.localtime(start)
    text = start.strftime("%a %d %b %Y, %H:%M").replace(" 0", " ")
    if end:
        end = timezone.localtime(end)
        text += "–" + (end.strftime("%H:%M") if end.date() == start.date() else end.strftime("%a %d %b, %H:%M"))
    elif not given_end:
        text += " (no end given: overwriting keeps the event's length)"
    return text


def compare(draft, event):
    """The row beside the event, field by field, for the duplicates page:
    dicts of label, the sheet's value, the calendar's, whether they differ
    and whether the sheet filled the field in (if not, overwriting leaves
    the calendar's)."""
    from django.utils.html import strip_tags

    def person(user):
        return (user.get_full_name() or user.username) if user else "—"

    def yes(value):
        return "Yes" if value else "No"

    def words(text, limit=160):
        text = " ".join(strip_tags(text or "").split())
        return (text[:limit] + "…") if len(text) > limit else (text or "—")

    given = set(draft.given)
    rows = [
        ("Title", "title", draft.title or "—", event.title),
        ("When", "start", _when(draft.start, draft.end, given_end="end" in given), _when(event.start, event.end)),
        ("Where", "location", draft.location or "—", event.location or "—"),
        ("Tag", "category", f"{draft.category.emoji} {draft.category.name}".strip() if draft.category else "—",
         f"{event.category.emoji} {event.category.name}".strip()),
        ("Description", "description", words(draft.description), words(event.description)),
        ("Capacity", "capacity", str(draft.capacity) if draft.capacity else "No limit",
         str(event.capacity) if event.capacity else "No limit"),
        ("Members only", "members_only", yes(draft.members_only), yes(event.members_only)),
        ("Official", "is_official", yes(draft.is_official), yes(event.is_official)),
        ("Host", "host", person(draft.host), person(event.effective_host)),
    ]
    out = []
    for label, field, sheet, calendar in rows:
        filled = field in given or (field == "start" and "end" in given)
        out.append({"label": label, "sheet": sheet, "calendar": calendar,
                    "differs": filled and sheet != calendar, "filled": filled})
    return out


def template_csv(today=None):
    """A sheet to fill in: the headings and two example rows (using real
    tags), as a CSV Excel opens. Dates are two and three weeks ahead."""
    today = today or timezone.localdate()
    tags = list(Category.objects.exclude(slug=FORMAL_SLUG).values_list("name", flat=True)[:2]) or ["Socials"]
    first = today + datetime.timedelta(days=14)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Title", "Date", "Start time", "End time", "Location", "Tag", "Description",
                     "Capacity", "Members only", "Host"])
    writer.writerow(["Pub night", first.strftime("%d/%m/%Y"), "19:30", "22:30", "The Eagle, Bene't Street",
                     tags[0], "Our regular pub night: all welcome, partners too.", "", "no", ""])
    writer.writerow(["Supper Club", (first + datetime.timedelta(days=7)).strftime("%d/%m/%Y"), "7pm", "9pm",
                     "Mill Road", tags[-1], "Booking needed: places are limited.", "12", "yes", ""])
    return "﻿" + out.getvalue()
