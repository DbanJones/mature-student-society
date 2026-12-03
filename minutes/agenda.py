"""Putting an agenda together, and finding things in old ones.

Typed agenda lines
------------------
Wherever an agenda is typed (the standing agenda, the "add items" box) it
is one item per line, with optional parts after bars::

    Budget for the Bridgemas Formal | Jess | 15

A part that is only a number is the minutes allotted; any other part is
who leads the item. The person is matched to a member's account when the
name is unmistakable, and kept as plain text otherwise.

Where a new item goes
---------------------
An agenda ends with its closing items (any other business, the date of
the next meeting): the standing items after the "..." line, marked
``closes``. New business goes above those, not below.
"""

import datetime
import re

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone
from django.utils.html import escape
from django.utils.safestring import mark_safe

from .models import BUSINESS_MARK, Action, AgendaItem, Meeting, MinutesSettings

MAX_LINES = 40
PICKED_RE = re.compile(r"\(([^()\s]+)\)\s*$")


# --- people -------------------------------------------------------------------

def people():
    """Members who can be named on an item or an action."""
    return get_user_model().objects.filter(is_active=True, is_banned=False)


def person_label(user):
    """How a member is written in the pick-list: "Jess Smith (js123)"."""
    return f"{user.get_full_name() or user.username} ({user.username})"


def resolve_person(text):
    """(account or None, name to show) for a typed or picked name.

    A pick from the list ends "(username)". A typed name is matched to an
    account only when exactly one person fits: by full name among all
    members, or by first name among the committee's admins.
    """
    text = " ".join(str(text or "").split()).lstrip("@")[:120]
    if not text:
        return None, ""
    picked = PICKED_RE.search(text)
    if picked:
        user = people().filter(username__iexact=picked.group(1)).first()
        if user:
            return user, user.get_full_name() or user.username
    first, _, last = text.partition(" ")
    if last:
        found = list(people().filter(first_name__iexact=first, last_name__iexact=last)[:2])
    else:
        found = list(people().filter(is_portal_admin=True, first_name__iexact=first)[:2])
    if len(found) == 1:
        return found[0], found[0].get_full_name() or found[0].username
    return None, text


MENTION_RE = re.compile(r"(?<![\w@])@(?=[\w])")
WORD_RE = re.compile(r"[\w.'’-]*\w")


def split_mentions(text):
    """Take the @-tags out of a typed action.

    "@Jess Jones and @mo to book the room" gives
    ("Book the room", [(Jess's account, "Jess Jones"), (Mo's, "Mo Member")]).
    After an @ comes a member's full name (the page's pick-list writes
    that), their username, or one word: a committee admin's first name if
    it is unmistakable, otherwise a name kept as text for someone with no
    account. Each person is listed once.
    """
    text = " ".join(str(text or "").split())
    if "@" not in text:
        return text, []
    by_name = {}
    for user in people():
        full = (user.get_full_name() or "").lower()
        if full:
            by_name.setdefault(full, user)
    names = sorted(by_name, key=len, reverse=True)
    found, pieces, at = [], [], 0
    for mention in MENTION_RE.finditer(text):
        if mention.start() < at:
            continue
        rest = text[mention.end():]
        lowered = rest.lower()
        full = next(
            (name for name in names
             if lowered.startswith(name) and not lowered[len(name):len(name) + 1].isalnum()), None,
        )
        if full:
            person, length = (by_name[full], by_name[full].get_full_name()), len(full)
        else:
            word = WORD_RE.match(rest).group(0)
            user = people().filter(username__iexact=word).first()
            person = (user, user.get_full_name() or user.username) if user else resolve_person(word)
            length = len(word)
        if person not in found:
            found.append(person)
        pieces.append(text[at:mention.start()])
        at = mention.end() + length
    pieces.append(text[at:])
    words = " ".join("".join(pieces).split())
    # What is left often starts or ends with the glue: "and", "to", a colon.
    words = re.sub(r"^(?:(?:and|&|,|to|will|:|-|–)\s*)+", "", words, flags=re.I)
    words = re.sub(r"\s*(?:and|&|,|:|-|–)+$", "", words, flags=re.I).strip()
    # With the name gone the action starts mid-sentence: "to book" is now "Book".
    return (words[:1].upper() + words[1:])[:300], found


# --- typed agenda lines ---------------------------------------------------------

def parse_lines(text):
    """Typed lines as dicts: title, lead text, minutes allotted. The
    business mark comes back as ``None`` so callers can see where it was."""
    rows = []
    for line in str(text or "").splitlines()[:MAX_LINES * 2]:
        line = line.strip()
        if line == BUSINESS_MARK:
            rows.append(None)
            continue
        line = line.lstrip("-*•").strip()  # a pasted bullet list
        if not line:
            continue
        parts = [part.strip() for part in line.split("|")]
        title = re.sub(r"^\d+[.)]\s+", "", parts[0])[:200]
        if not title:
            continue
        row = {"title": title, "lead": "", "minutes": None}
        for part in parts[1:]:
            number = re.fullmatch(r"(\d{1,3})\s*(?:m|min|mins|minutes)?", part, re.I)
            if number:
                row["minutes"] = min(int(number.group(1)), 600)
            elif part:
                row["lead"] = part
        rows.append(row)
    return rows[:MAX_LINES]


def _make(meeting, row, kind, closes=False):
    lead, lead_name = resolve_person(row["lead"])
    return AgendaItem(
        meeting=meeting, title=row["title"], kind=kind, closes=closes,
        lead=lead, lead_name=lead_name, minutes_allotted=row["minutes"],
    )


def _renumber(items):
    for position, item in enumerate(items, start=1):
        if item.position != position:
            item.position = position
            item.save(update_fields=["position"])


def closing_start(items):
    """Index of the first of the items that close the agenda (the run of
    ``closes`` items at its end); ``len(items)`` when there is none."""
    index = len(items)
    while index > 0 and items[index - 1].closes:
        index -= 1
    return index


@transaction.atomic
def add_lines(meeting, text):
    """Add typed items above the closing standing items. Returns how many."""
    rows = [row for row in parse_lines(text) if row]
    if not rows:
        return 0
    items = list(meeting.items.all())
    at = closing_start(items)
    new = [_make(meeting, row, AgendaItem.Kind.DISCUSSION) for row in rows]
    for item in new:
        item.save()
    _renumber(items[:at] + new + items[at:])
    return len(new)


# --- a new meeting's agenda -----------------------------------------------------

def carried_items(meeting):
    """Items the meeting before this one asked to see again."""
    previous = meeting.previous()
    if previous is None:
        return []
    return list(previous.items.filter(carry_over=True))


@transaction.atomic
def build_agenda(meeting, start_from="standing"):
    """Fill a new meeting's agenda.

    ``standing``: the standing agenda, with the items brought back from
    the last meeting in the middle. ``copy``: the last meeting's agenda,
    titles and leads only. ``blank``: nothing.
    """
    if meeting.items.exists() or start_from == "blank":
        return
    items = []
    if start_from == "copy" and meeting.previous() is not None:
        for old in meeting.previous().items.all():
            items.append(AgendaItem(
                meeting=meeting, title=old.title, kind=old.kind, closes=old.closes, lead=old.lead,
                lead_name=old.lead_name, minutes_allotted=old.minutes_allotted,
                notes=old.notes if old.carry_over else "", confidential=old.confidential,
                carried_from=old if old.carry_over else None,
            ))
    else:
        rows = parse_lines(MinutesSettings.get().standing_items)
        if None not in rows:
            rows.append(None)
        closing = False
        for row in rows:
            if row is not None:
                items.append(_make(meeting, row, AgendaItem.Kind.STANDING, closes=closing))
                continue
            closing = True
            for old in carried_items(meeting):
                items.append(AgendaItem(
                    meeting=meeting, title=old.title, kind=old.kind, lead=old.lead,
                    lead_name=old.lead_name, minutes_allotted=old.minutes_allotted,
                    notes=old.notes, carried_from=old, confidential=old.confidential,
                ))
    for position, item in enumerate(items, start=1):
        item.position = position
    AgendaItem.objects.bulk_create(items)


@transaction.atomic
def move(item, direction):
    """Swap an item with its neighbour above ("up") or below ("down")."""
    items = list(item.meeting.items.all())
    index = next(i for i, other in enumerate(items) if other.pk == item.pk)
    other = index - 1 if direction == "up" else index + 1
    if 0 <= other < len(items):
        items[index], items[other] = items[other], items[index]
    _renumber(items)


def append_position(meeting):
    return (meeting.items.aggregate(top=Max("position"))["top"] or 0) + 1


def total_minutes(items):
    return sum(item.minutes_allotted or 0 for item in items)


def open_actions_before(meeting):
    """Actions still open from earlier meetings: the "matters arising"."""
    return (
        Action.objects.open().filter(meeting__start__lt=meeting.start)
        .select_related("meeting", "owner").order_by("due", "pk")
    )


# --- finding things ---------------------------------------------------------------

def local_midnight(day):
    """Start of a day as an aware datetime. Used instead of ``__date`` and
    ``__year`` lookups, which need timezone tables the SRCF's MySQL lacks."""
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


def academic_year_of(day):
    """The year an academic year starts in: 1 October to 30 September."""
    return day.year if day.month >= 10 else day.year - 1


def year_bounds(year):
    return local_midnight(datetime.date(year, 10, 1)), local_midnight(datetime.date(year + 1, 10, 1))


def meeting_years():
    """Academic years that have a meeting, newest first."""
    starts = Meeting.objects.values_list("start", flat=True)
    return sorted({academic_year_of(timezone.localtime(start).date()) for start in starts}, reverse=True)


def words_of(query):
    return [word for word in str(query or "").split()[:8] if word]


def snippet(text, words, width=90):
    """A short stretch of ``text`` around the first word found, as safe
    HTML with every found word marked; "" when no word is in it."""
    text = " ".join(str(text or "").split())
    lowered = text.lower()
    places = [lowered.find(word.lower()) for word in words]
    places = [place for place in places if place >= 0]
    if not text or not places:
        return ""
    start = max(0, min(places) - width // 2)
    piece = text[start:start + width * 2]
    piece = ("…" if start else "") + piece + ("…" if start + width * 2 < len(text) else "")
    pattern = re.compile("|".join(re.escape(escape(word)) for word in words), re.I)
    return mark_safe(pattern.sub(lambda found: f"<mark>{found.group(0)}</mark>", escape(piece)))


def search(*, q="", person="", what="all", status="", kind="", year=None):
    """Agenda items and actions matching every filter given.

    ``q``: every word must appear somewhere in the item (title, notes,
    minutes, decision) or in the action's text. ``person``: leads the item
    or owns the action. ``what``: "items", "decisions", "actions" or "all".
    ``status``: of actions ("open", "overdue", "done", "dropped").
    Returns (items, actions), each a list with ``.snippets`` set.
    """
    words = words_of(q)
    user, name = resolve_person(person)
    items = AgendaItem.objects.select_related("meeting", "lead")
    actions = Action.objects.select_related("meeting", "item", "owner")
    for word in words:
        items = items.filter(
            Q(title__icontains=word) | Q(notes__icontains=word)
            | Q(minutes__icontains=word) | Q(decision__icontains=word)
        )
        actions = actions.filter(Q(text__icontains=word) | Q(done_note__icontains=word))
    if user:
        items = items.filter(lead=user)
        actions = actions.filter(owner=user)
    elif name:
        items = items.filter(lead_name__icontains=name)
        actions = actions.filter(owner_name__icontains=name)
    if kind:
        items = items.filter(meeting__kind=kind)
        actions = actions.filter(meeting__kind=kind)
    if year:
        first, after = year_bounds(year)
        items = items.filter(meeting__start__gte=first, meeting__start__lt=after)
        actions = actions.filter(meeting__start__gte=first, meeting__start__lt=after)
    if what == "decisions":
        items = items.exclude(decision="")
    if status == "overdue":
        actions = actions.overdue()
    elif status in Action.Status.values:
        actions = actions.filter(status=status)
    items = [] if what == "actions" or status else list(items.order_by("-meeting__start", "position")[:200])
    actions = [] if what in ("items", "decisions") else list(actions.order_by("-meeting__start", "pk")[:200])
    from .html import plain_text

    matched = []
    for item in items:
        fields = (("Notes", plain_text(item.notes)), ("Minutes", plain_text(item.minutes)),
                  ("Decision", plain_text(item.decision)))
        # The database matched the stored HTML; keep only items whose words match.
        words_in = " ".join([item.title] + [text for _label, text in fields]).lower()
        if not all(word.lower() in words_in for word in words):
            continue
        item.snippets = [(label, found) for label, found in ((l, snippet(t, words)) for l, t in fields) if found]
        matched.append(item)
    return matched, actions
