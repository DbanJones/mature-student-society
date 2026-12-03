"""Flairs: the little badges the committee gives members for their profile.

``give`` and ``take`` are the only ways a flair reaches or leaves a member;
the admin panel calls them (panel/flair_views.py). ``shown`` fetches the
flairs each member shows, in one query for a whole list of members.
"""

import re

from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.urls import reverse

from .models import MemberFlair, User

PICKED_RE = re.compile(r"\(([^()\s]+)\)\s*$")


def shown(users):
    """``users`` (a queryset) with ``.shown_flairs`` on each: the flairs the
    member shows, oldest first."""
    return users.prefetch_related(Prefetch(
        "flair_awards",
        queryset=MemberFlair.objects.filter(hidden=False).select_related("flair"),
        to_attr="shown_flairs",
    ))


def person_label(user):
    """How a member appears in the pick-list: "Jess Jones (js123)"."""
    return f"{user.get_full_name() or user.username} ({user.username})"


def find_member(text):
    """The member a typed or picked name means, or None.

    A pick from the list ends "(username)". Otherwise a username, a full
    name or an email address, when exactly one member has it.
    """
    text = " ".join(str(text or "").split())
    if not text:
        return None
    members = User.objects.filter(is_banned=False)
    picked = PICKED_RE.search(text)
    if picked:
        found = members.filter(username__iexact=picked.group(1)).first()
        if found:
            return found
    first, _, last = text.partition(" ")
    for query in (
        Q(username__iexact=text),
        Q(first_name__iexact=first, last_name__iexact=last) if last else None,
        Q(email__iexact=text),
    ):
        if query is None:
            continue
        found = list(members.filter(query)[:2])
        if len(found) == 1:
            return found[0]
    return None


def give(member, flair, by, note=""):
    """Give ``member`` the flair and tell them with a bell notification.
    Returns the new MemberFlair, or None when they already have it."""
    from notifications.models import Notification
    from notifications.services import notify

    try:
        with transaction.atomic():
            award, created = MemberFlair.objects.get_or_create(
                member=member, flair=flair,
                defaults={"given_by": by, "note": " ".join(note.split())[:160]},
            )
    except IntegrityError:  # given twice at once: the other one won
        return None
    if not created:
        return None
    if by is None or by.pk != member.pk:
        giver = (by.first_name or by.get_full_name() or "The committee") if by else "The committee"
        notify(
            [member], Notification.Kind.GENERAL,
            f"{giver} gave you the {flair.emoji} {flair.name} flair. It's on your profile now.",
            url=reverse("members:profile", args=[member.username]) + "#my-flairs",
        )
    return award


def take(award):
    """Take a flair back. Nothing is sent to the member."""
    award.delete()
