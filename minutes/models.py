"""Committee meetings: the agenda, the minutes taken under each agenda
item, and the actions people agree to take.

A ``Meeting`` has an ordered list of ``AgendaItem`` rows. Each item holds
its background notes, the minutes taken under it and the decision reached,
so the agenda and the minutes are one document seen at two moments. An
``Action`` belongs to a meeting (and usually to one item) and to the
person who agreed to do it.

People are held twice: a link to the member's account when there is one,
and their name as text. The name is what the record shows, so the minutes
still read correctly after an account is deleted, and someone without an
account can still be named.

Who sees what
-------------
The committee's admins see everything. Once minutes are approved they can
be published: every logged-in member can then read them, except the items
marked confidential and the actions under those items, which never leave
the committee (``Meeting.public_items``, ``Meeting.public_actions``).

Every change is written to ``Change``: who, when, and the words before
and after.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

# The agenda every new meeting starts from, one item per line as
# "title | minutes allotted". The line "..." marks where the business of
# the meeting goes: items brought back from last time, and anything added.
DEFAULT_STANDING_ITEMS = (
    "Apologies | 2\n"
    "Minutes of the last meeting | 5\n"
    "Matters arising and open actions | 10\n"
    "...\n"
    "Any other business | 5\n"
    "Date of the next meeting | 2"
)
BUSINESS_MARK = "..."


class MinutesSettings(models.Model):
    """Singleton: the standing agenda. Edited on the Meetings page."""

    standing_items = models.TextField(default=DEFAULT_STANDING_ITEMS, blank=True)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class Meeting(models.Model):
    class Kind(models.TextChoices):
        COMMITTEE = "committee", "Committee meeting"
        AGM = "agm", "Annual general meeting"
        EGM = "egm", "Extraordinary general meeting"
        SUBGROUP = "subgroup", "Sub-group or working party"

    class Status(models.TextChoices):
        AGENDA = "agenda", "Agenda"
        MINUTES = "minutes", "Minutes in progress"
        APPROVED = "approved", "Approved"

    title = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.COMMITTEE)
    start = models.DateTimeField()
    location = models.CharField(max_length=200, blank=True, help_text="A room, or the link for a call.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.AGENDA)
    chair = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    chair_name = models.CharField(max_length=120, blank=True)
    attendees = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="meetings_attended")
    also_present = models.CharField(
        max_length=300, blank=True, help_text="Anyone there who is not on the list above.",
    )
    apologies = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # Set while every logged-in member can read these minutes.
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    # Members are told once that the minutes are out, not at every republish.
    announced = models.BooleanField(default=False)

    class Meta:
        ordering = ["-start"]

    def __str__(self):
        return f"{self.title} ({timezone.localtime(self.start):%d %b %Y})"

    def get_absolute_url(self):
        return reverse("minutes:meeting", args=[self.pk])

    @property
    def is_locked(self):
        """Approved minutes are the record: nothing changes until reopened."""
        return self.status == self.Status.APPROVED

    @property
    def is_agenda(self):
        return self.status == self.Status.AGENDA

    @property
    def is_upcoming(self):
        return self.start >= timezone.now()

    @property
    def is_published(self):
        return self.published_at is not None and self.is_locked

    @property
    def stage(self):
        """1 agenda, 2 minutes, 3 approved, 4 published: for the progress strip."""
        if self.is_published:
            return 4
        return {"agenda": 1, "minutes": 2, "approved": 3}[self.status]

    def public_items(self):
        """What members may read: everything not marked confidential."""
        return self.items.filter(confidential=False)

    def public_actions(self):
        return self.actions.filter(Q(item__isnull=True) | Q(item__confidential=False))

    def previous(self):
        """The meeting before this one, whatever its kind."""
        return Meeting.objects.filter(start__lt=self.start).exclude(pk=self.pk).order_by("-start").first()


class AgendaItem(models.Model):
    class Kind(models.TextChoices):
        STANDING = "standing", "Standing item"
        DISCUSSION = "discussion", "Discussion"
        DECISION = "decision", "Decision needed"
        INFORMATION = "information", "For information"

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="items")
    position = models.PositiveSmallIntegerField(default=0)
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.DISCUSSION)
    lead = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    lead_name = models.CharField(max_length=120, blank=True)
    minutes_allotted = models.PositiveSmallIntegerField(null=True, blank=True)
    notes = models.TextField(blank=True, help_text="Background for the meeting: what is being asked, links, figures.")
    minutes = models.TextField(blank=True, help_text="What was said.")
    decision = models.TextField(blank=True, help_text="What was decided, in a sentence.")
    # One of the items that close the agenda (any other business, the date
    # of the next meeting): new business is added above these.
    closes = models.BooleanField(default=False)
    carry_over = models.BooleanField(
        default=False, help_text="Put this item on the next meeting's agenda.",
    )
    confidential = models.BooleanField(
        default=False,
        help_text="Committee only: left out of the minutes members can read, with its actions.",
    )
    carried_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="carried_to",
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    updated_by_name = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["position", "pk"]

    def __str__(self):
        return self.title


class ActionQuerySet(models.QuerySet):
    def open(self):
        return self.filter(status=Action.Status.OPEN)

    def overdue(self, today=None):
        return self.open().filter(due__lt=today or timezone.localdate())


class Action(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        DONE = "done", "Done"
        DROPPED = "dropped", "Dropped"

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="actions")
    item = models.ForeignKey(
        AgendaItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="actions",
    )
    text = models.CharField(max_length=300)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="committee_actions",
    )
    owner_name = models.CharField(max_length=120, blank=True)
    due = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    done_at = models.DateTimeField(null=True, blank=True)
    done_note = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ActionQuerySet.as_manager()

    class Meta:
        ordering = ["status", "due", "pk"]

    def __str__(self):
        return self.text

    @property
    def is_open(self):
        return self.status == self.Status.OPEN

    @property
    def is_overdue(self):
        return self.is_open and self.due is not None and self.due < timezone.localdate()

    def set_status(self, status, note=""):
        self.status = status
        self.done_at = None if status == self.Status.OPEN else timezone.now()
        self.done_note = "" if status == self.Status.OPEN else note[:300]
        self.save(update_fields=["status", "done_at", "done_note"])


class Change(models.Model):
    """One entry in a meeting's history: who changed what, and when.

    ``before`` and ``after`` hold the words either side of an edit. While
    one person keeps typing in the same box the page saves every second or
    so; those saves are folded into one entry (see ``minutes.history``).
    """

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="changes")
    item = models.ForeignKey(
        AgendaItem, null=True, blank=True, on_delete=models.SET_NULL, related_name="changes",
    )
    item_title = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    user_name = models.CharField(max_length=120, blank=True)
    what = models.CharField(max_length=120)
    field = models.CharField(max_length=20, blank=True)
    before = models.TextField(blank=True)
    after = models.TextField(blank=True)
    confidential = models.BooleanField(default=False)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-pk"]

    def __str__(self):
        return f"{self.user_name}: {self.what}"
