"""The record of who changed what in a meeting.

``record`` writes one ``Change``. ``record_item_edits`` compares an agenda
item before and after a save and writes one entry per box that changed.

The meeting page saves as its user types, so a paragraph arrives as dozens
of saves. An edit by the same person to the same box of the same item
within ``FOLD`` of their last one is folded into that entry: its "before"
stays as it was when they started, its "after" and time move on. An edit
that ends up back where it began removes the entry.
"""

import datetime

from django.utils import timezone

from .models import Change

FOLD = datetime.timedelta(minutes=10)

# The boxes of an agenda item, as the history names them.
TEXT_FIELDS = {"notes": "background notes", "minutes": "minutes", "decision": "decision"}
LINE_FIELDS = {
    "title": "title", "lead_name": "lead", "minutes_allotted": "minutes allotted",
    "kind": "type", "carry_over": "“bring back next time”", "confidential": "confidential setting",
}


def name_of(user):
    return (user.get_full_name() or user.username) if user else ""


def record(meeting, user, what, *, item=None, field="", before="", after=""):
    return Change.objects.create(
        meeting=meeting, item=item, item_title=item.title if item else "",
        user=user, user_name=name_of(user), what=what[:120], field=field,
        before=before, after=after, confidential=bool(item and item.confidential),
    )


def _same(name, one, other):
    """Whether two versions of a box say the same: the formatted boxes are
    compared as the HTML they would be stored as."""
    if name in TEXT_FIELDS:
        from .html import clean

        return clean(one) == clean(other)
    return one == other


def snapshot(item):
    """An item's boxes as text, to compare after a save."""
    values = {name: getattr(item, name) or "" for name in TEXT_FIELDS}
    values.update({
        "title": item.title, "lead_name": item.lead_name,
        "minutes_allotted": "" if item.minutes_allotted is None else str(item.minutes_allotted),
        "kind": item.get_kind_display(),
        "carry_over": "yes" if item.carry_over else "no",
        "confidential": "yes" if item.confidential else "no",
    })
    return values


def record_item_edits(item, user, before):
    """Write the history for a saved item; ``before`` is its ``snapshot``
    from before the save. Returns how many boxes changed."""
    after = snapshot(item)
    changed = [name for name in after if after[name] != before[name]]
    now = timezone.now()
    for name in changed:
        label = TEXT_FIELDS.get(name) or LINE_FIELDS[name]
        recent = Change.objects.filter(
            meeting=item.meeting, item=item, user=user, field=name, at__gte=now - FOLD,
        ).first()
        if recent:
            if _same(name, recent.before, after[name]):
                recent.delete()  # typed, then put back
                continue
            recent.after, recent.at, recent.item_title = after[name], now, item.title
            recent.confidential = item.confidential or recent.confidential
            recent.save(update_fields=["after", "at", "item_title", "confidential"])
            continue
        record(item.meeting, user, f"Changed the {label}", item=item, field=name,
               before=before[name], after=after[name])
    return len(changed)
