"""Committee meetings.

Most of this is the Committee section of the admin panel, for society
admins: meetings, their agendas and minutes, the actions that come out of
them, a search across all of it, and each meeting's history of edits.

Three views are for every logged-in member: ``published`` and
``published_meeting`` show the minutes the committee has published,
without the confidential items; ``action_done`` lets the person an action
belongs to tick it off.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.decorators import portal_admin_required
from core.diff import line_diff
from notifications.models import Notification
from notifications.services import notify
from panel.models import AuditLog

from . import agenda, history
from .html import plain_text
from .forms import ActionForm, ItemForm, MeetingForm, NewMeetingForm
from .models import Action, AgendaItem, Meeting, MinutesSettings


def _panel(request, template, tab, context):
    context.update({"nav_active": "panel", "panel_tab": tab})
    return render(request, f"minutes/{template}.html", context)


def _wants_json(request):
    return request.headers.get("X-Requested-With") == "fetch"


def _open_meeting(pk):
    """A meeting that may still be changed; approved minutes are refused."""
    meeting = get_object_or_404(Meeting, pk=pk)
    if meeting.is_locked:
        raise PermissionDenied("These minutes are approved. Reopen the meeting to change them.")
    return meeting


def _back(request, meeting, anchor=""):
    return redirect(meeting.get_absolute_url() + (f"#{anchor}" if anchor else ""))


def _people_labels():
    return [agenda.person_label(user) for user in agenda.people().order_by("first_name", "last_name")]


# --- meetings ---------------------------------------------------------------------

@portal_admin_required
def meetings(request):
    """Every meeting, and the three-box form that starts a new one."""
    if request.method == "POST":
        form = NewMeetingForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            meeting = Meeting.objects.create(
                title=data["title"], start=data["start"], location=data["location"], created_by=request.user,
            )
            agenda.build_agenda(meeting, data["start_from"])
            history.record(meeting, request.user, "Started the agenda")
            AuditLog.record(request.user, "create_meeting", target=str(meeting))
            messages.success(request, "Agenda started. Add the business of the meeting below.")
            return redirect(meeting)
    else:
        form = NewMeetingForm()
    year = request.GET.get("year", "")
    rows = Meeting.objects.annotate(
        item_count=Count("items", distinct=True),
        open_actions=Count("actions", filter=Q(actions__status=Action.Status.OPEN), distinct=True),
    )
    if year.isdigit():
        first, after = agenda.year_bounds(int(year))
        rows = rows.filter(start__gte=first, start__lt=after)
    now = timezone.now()
    return _panel(request, "meetings", "meetings", {
        "form": form,
        "upcoming": [m for m in rows if m.start >= now][::-1],
        "past": [m for m in rows if m.start < now],
        "years": agenda.meeting_years(),
        "year": int(year) if year.isdigit() else None,
        "standing_items": MinutesSettings.get().standing_items,
        "open_count": Action.objects.open().count(),
        "overdue_count": Action.objects.overdue().count(),
    })


@portal_admin_required
@require_POST
def standing(request):
    """Save the standing agenda new meetings start from."""
    settings = MinutesSettings.get()
    settings.standing_items = request.POST.get("standing_items", "").replace("\r\n", "\n").strip()[:4000]
    settings.save()
    AuditLog.record(request.user, "update_standing_agenda")
    messages.success(request, "Standing agenda saved. New meetings will start from it.")
    return redirect("minutes:meetings")


@portal_admin_required
def meeting(request, pk):
    """One meeting on one page: the agenda to build, then the minutes to
    take under each item, with the actions beside them."""
    meeting = get_object_or_404(Meeting.objects.select_related("chair", "published_by"), pk=pk)
    items = list(meeting.items.select_related("lead").prefetch_related("actions"))
    for number, item in enumerate(items, start=1):
        item.number = number
        item.form = ItemForm(instance=item, prefix=f"i{item.pk}", auto_id=f"id_i{item.pk}_%s")
        item.action_list = list(item.actions.all())
        item.has_writing = bool(item.notes or item.minutes or item.decision)
    return _panel(request, "meeting", "meetings", {
        "meeting": meeting,
        "items": items,
        "loose_actions": meeting.actions.filter(item__isnull=True),
        "total_minutes": agenda.total_minutes(items),
        "confidential_count": sum(1 for item in items if item.confidential),
        "matters_arising": agenda.open_actions_before(meeting) if not meeting.is_locked else [],
        "people": [] if meeting.is_locked else _people_labels(),
        "attendees": list(meeting.attendees.all()),
        "last_change": meeting.changes.first(),
        "today": timezone.localdate(),
    })


@portal_admin_required
def meeting_print(request, pk):
    """The agenda or the minutes on a clean page, to print or save as a
    PDF. ``?copy=members`` leaves the confidential items out."""
    meeting = get_object_or_404(Meeting, pk=pk)
    for_members = request.GET.get("copy") == "members"
    items = meeting.public_items() if for_members else meeting.items.all()
    actions = meeting.public_actions() if for_members else meeting.actions.all()
    items = list(items.prefetch_related("actions"))
    return render(request, "minutes/print.html", {
        "meeting": meeting, "items": items,
        "total_minutes": agenda.total_minutes(items),
        "attendees": list(meeting.attendees.all()),
        "actions": actions.select_related("item"),
        "as_agenda": meeting.is_agenda or request.GET.get("as") == "agenda",
        "for_members": for_members,
        "has_confidential": meeting.items.filter(confidential=True).exists(),
    })


@portal_admin_required
def meeting_edit(request, pk):
    """The meeting's own details: when, where, who was there."""
    meeting = _open_meeting(pk)
    form = MeetingForm(request.POST or None, instance=meeting)
    if request.method == "POST" and form.is_valid():
        form.save()
        if form.changed_data:
            labels = [str(form.fields[name].label or name).lower() for name in form.changed_data]
            history.record(meeting, request.user, "Changed the meeting's " + ", ".join(labels))
        messages.success(request, "Meeting details saved.")
        return redirect(meeting)
    return _panel(request, "meeting_form", "meetings", {
        "meeting": meeting, "form": form, "people": _people_labels(),
    })


@portal_admin_required
@require_POST
def meeting_status(request, pk):
    """Move a meeting on: agenda, minutes in progress, approved (and back).
    Reopening approved minutes takes them back from the members."""
    meeting = get_object_or_404(Meeting, pk=pk)
    status = request.POST.get("status", "")
    if status not in Meeting.Status.values:
        raise PermissionDenied("No such status.")
    was_published = meeting.is_published
    meeting.status = status
    if status != Meeting.Status.APPROVED:
        meeting.published_at = meeting.published_by = None
    meeting.save(update_fields=["status", "published_at", "published_by", "updated_at"])
    said = {
        "agenda": "Went back to the agenda",
        "minutes": "Opened the minutes for writing",
        "approved": "Approved the minutes",
    }[status]
    history.record(meeting, request.user, said + (" (no longer published)" if was_published and status != "approved" else ""))
    AuditLog.record(request.user, "meeting_status", target=str(meeting), detail=status)
    messages.success(request, {
        "agenda": "Back to the agenda.",
        "minutes": "Minute-taking is open: write under each item."
                   + (" Members can no longer read these minutes." if was_published else ""),
        "approved": "Minutes approved and locked. Publish them when you are ready for members to read them.",
    }[status])
    return redirect(meeting)


@portal_admin_required
@require_POST
def meeting_publish(request, pk):
    """Let every logged-in member read approved minutes, or take them
    back. Confidential items are never part of what members see. Members
    get one bell notification the first time a meeting is published."""
    meeting = get_object_or_404(Meeting, pk=pk)
    if not meeting.is_locked:
        raise PermissionDenied("Approve the minutes before publishing them.")
    if request.POST.get("publish") == "0":
        meeting.published_at = meeting.published_by = None
        meeting.save(update_fields=["published_at", "published_by", "updated_at"])
        history.record(meeting, request.user, "Took the minutes back from members")
        AuditLog.record(request.user, "unpublish_minutes", target=str(meeting))
        messages.success(request, "Members can no longer read these minutes.")
        return redirect(meeting)
    first_time = not meeting.announced
    meeting.published_at, meeting.published_by, meeting.announced = timezone.now(), request.user, True
    meeting.save(update_fields=["published_at", "published_by", "announced", "updated_at"])
    hidden = meeting.items.filter(confidential=True).count()
    history.record(meeting, request.user, "Published the minutes to members"
                   + (f" ({hidden} confidential item{'s' if hidden != 1 else ''} left out)" if hidden else ""))
    AuditLog.record(request.user, "publish_minutes", target=str(meeting), detail=f"{hidden} confidential left out")
    if first_time:
        day = timezone.localtime(meeting.start).strftime("%d %b").lstrip("0")
        notify(
            agenda.people(), Notification.Kind.GENERAL,
            f"Committee minutes are out: {meeting.title}, {day}",
            url=reverse("minutes:published_meeting", args=[meeting.pk]),
        )
    messages.success(
        request,
        "Published. Every logged-in member can now read these minutes"
        + (f"; the {hidden} confidential item{'s' if hidden != 1 else ''} stay with the committee." if hidden else "."),
    )
    return redirect(meeting)


@portal_admin_required
@require_POST
def meeting_delete(request, pk):
    meeting = get_object_or_404(Meeting, pk=pk)
    AuditLog.record(request.user, "delete_meeting", target=str(meeting))
    meeting.delete()
    messages.success(request, "Meeting deleted.")
    return redirect("minutes:meetings")


@portal_admin_required
def meeting_history(request, pk):
    """Who changed what, newest first, with the words before and after."""
    meeting = get_object_or_404(Meeting, pk=pk)
    rows = meeting.changes.select_related("item")
    who = request.GET.get("who", "")
    if who:
        rows = rows.filter(user_name=who)
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    for change in page:
        change.is_text = change.field in history.TEXT_FIELDS
        if change.is_text:
            # Compared as words: a table shows as its rows, a cell at a time.
            before, after = plain_text(change.before), plain_text(change.after)
            change.diff = [row for row in line_diff(before, after) if row[0] != "same"]
            change.formatting_only = not change.diff and change.before != change.after
    return _panel(request, "history", "meetings", {
        "meeting": meeting, "page": page, "who": who,
        "editors": list(meeting.changes.order_by().values_list("user_name", flat=True).distinct()),
    })


# --- agenda items -----------------------------------------------------------------

@portal_admin_required
@require_POST
def items_add(request, pk):
    """Add the typed lines to the agenda, one item per line."""
    meeting = _open_meeting(pk)
    before = set(meeting.items.values_list("pk", flat=True))
    added = agenda.add_lines(meeting, request.POST.get("lines", ""))
    if added:
        for item in meeting.items.exclude(pk__in=before):
            history.record(meeting, request.user, "Added the item", item=item)
        messages.success(request, f"Added {added} item{'s' if added != 1 else ''}.")
    else:
        messages.error(request, "Type at least one item, one per line.")
    return _back(request, meeting, "add")


@portal_admin_required
@require_POST
def item_save(request, pk):
    """Save one item. The page's script posts here as the minute-taker
    types and gets a short JSON answer; without the script the Save
    button posts the same form and the page reloads."""
    item = get_object_or_404(AgendaItem.objects.select_related("meeting"), pk=pk)
    if item.meeting.is_locked:
        if _wants_json(request):
            return JsonResponse({"ok": False, "error": "These minutes are approved."}, status=403)
        raise PermissionDenied("These minutes are approved.")
    before = history.snapshot(item)
    form = ItemForm(request.POST, instance=item, prefix=f"i{item.pk}")
    if not form.is_valid():
        problem = "; ".join(f"{field}: {errors[0]}" for field, errors in form.errors.items())
        if _wants_json(request):
            return JsonResponse({"ok": False, "error": problem}, status=400)
        messages.error(request, f"Couldn't save “{item.title}”: {problem}")
        return _back(request, item.meeting, f"item-{item.pk}")
    item = form.save(commit=False)
    after = history.snapshot(item)
    if after != before:
        item.updated_by, item.updated_by_name = request.user, history.name_of(request.user)
        item.save()
        history.record_item_edits(item, request.user, before)
    if _wants_json(request):
        return JsonResponse({
            "ok": True, "saved_at": timezone.localtime().strftime("%H:%M:%S"),
            "confidential": item.confidential,
        })
    return _back(request, item.meeting, f"item-{item.pk}")


@portal_admin_required
@require_POST
def item_move(request, pk):
    item = get_object_or_404(AgendaItem.objects.select_related("meeting"), pk=pk)
    _open_meeting(item.meeting_id)
    direction = "up" if request.POST.get("direction") == "up" else "down"
    agenda.move(item, direction)
    history.record(item.meeting, request.user, f"Moved the item {direction}", item=item)
    return _back(request, item.meeting, f"item-{item.pk}")


@portal_admin_required
@require_POST
def item_delete(request, pk):
    item = get_object_or_404(AgendaItem.objects.select_related("meeting"), pk=pk)
    meeting = _open_meeting(item.meeting_id)
    # Keep what was written in the history: a removed item can be read back.
    kept = "\n\n".join(part for part in (item.notes, item.minutes, item.decision) if part)
    history.record(meeting, request.user, "Removed the item", item=item, field="minutes", before=kept)
    item.delete()
    messages.success(request, f"Removed “{item.title}”. Its actions stay with the meeting.")
    return _back(request, meeting)


# --- actions ----------------------------------------------------------------------

@portal_admin_required
@require_POST
def action_add(request, pk):
    """Add an action to a meeting, under an item when ``item`` is given.
    Whoever is tagged with an @ in the words gets it; two tags, two actions."""
    meeting = _open_meeting(pk)
    item = meeting.items.filter(pk=request.POST.get("item") or 0).first()
    form = ActionForm(request.POST)
    if form.is_valid():
        for action in form.create(meeting, item, request.user):
            history.record(meeting, request.user, "Added an action", item=item,
                           after=f"{action.text} ({action.owner_name or 'nobody yet'})")
    else:
        messages.error(request, "Say what the action is. Type @ and a name to say who will do it.")
    return _back(request, meeting, f"item-{item.pk}" if item else "actions")


def _next(request, fallback):
    target = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
        return redirect(target)
    return redirect(fallback)


@login_required
@require_POST
def action_done(request, pk):
    """Mark an action done, reopen it or drop it. Admins may do this to
    any action; a member only to their own, and only done or reopened."""
    action = get_object_or_404(Action.objects.select_related("meeting", "item"), pk=pk)
    status = request.POST.get("status", Action.Status.DONE)
    is_admin = request.user.is_portal_admin
    mine = action.owner_id == request.user.pk
    allowed = Action.Status.values if is_admin else [Action.Status.DONE, Action.Status.OPEN]
    if not (is_admin or mine) or status not in allowed:
        raise PermissionDenied("This action isn't yours to change.")
    if action.status != status:
        action.set_status(status, " ".join(request.POST.get("note", "").split()))
        said = {"done": "Marked an action done", "open": "Reopened an action", "dropped": "Dropped an action"}[status]
        history.record(action.meeting, request.user, said, item=action.item, after=action.text)
    if status == Action.Status.DONE:
        messages.success(request, f"Done: {action.text}")
    return _next(request, reverse("minutes:actions") if is_admin else reverse("dashboard:home"))


@portal_admin_required
@require_POST
def action_delete(request, pk):
    action = get_object_or_404(Action.objects.select_related("meeting", "item"), pk=pk)
    _open_meeting(action.meeting_id)
    history.record(action.meeting, request.user, "Removed an action", item=action.item,
                   before=f"{action.text} ({action.owner_name or 'nobody yet'})")
    action.delete()
    return _next(request, action.meeting.get_absolute_url())


@portal_admin_required
def actions(request):
    """Every action, by person: who owes what, and what is late."""
    status = request.GET.get("status", "open")
    person = request.GET.get("person", "")
    _items, rows = agenda.search(person=person, what="actions", status=status if status != "all" else "")
    rows.sort(key=lambda a: (a.owner_name.lower() or "~", a.due is None, a.due or timezone.localdate(), a.pk))
    return _panel(request, "actions", "minutes_actions", {
        "actions": rows, "status": status, "person": person,
        "people": _people_labels(), "today": timezone.localdate(),
        "overdue_count": Action.objects.overdue().count(),
    })


# --- search -----------------------------------------------------------------------

@portal_admin_required
def search(request):
    """Ask the record a question: a word, a person, a kind of thing, a year."""
    q = request.GET.get("q", "").strip()[:100]
    person = request.GET.get("person", "").strip()
    what = request.GET.get("what", "all")
    kind = request.GET.get("kind", "")
    year = request.GET.get("year", "")
    asked = bool(q or person or kind or year or what != "all")
    items, found_actions = ([], [])
    if asked:
        items, found_actions = agenda.search(
            q=q, person=person, what=what,
            kind=kind if kind in Meeting.Kind.values else "",
            year=int(year) if year.isdigit() else None,
        )
    return _panel(request, "search", "minutes_search", {
        "q": q, "person": person, "what": what, "kind": kind,
        "year": int(year) if year.isdigit() else None,
        "asked": asked, "items": items, "actions": found_actions,
        "years": agenda.meeting_years(), "kinds": Meeting.Kind.choices,
        "people": _people_labels(), "today": timezone.localdate(),
    })


# --- what members read --------------------------------------------------------------

def _published():
    return Meeting.objects.filter(status=Meeting.Status.APPROVED, published_at__isnull=False)


@login_required
def published(request):
    """The minutes the committee has published, newest first."""
    return render(request, "minutes/published.html", {
        "nav_active": "minutes",
        "meetings": Paginator(_published(), 20).get_page(request.GET.get("page")),
    })


@login_required
def published_meeting(request, pk):
    """One set of published minutes, as members read it: no confidential
    item, none of the actions under one, and no background notes."""
    meeting = _published().filter(pk=pk).first()
    if meeting is None:
        raise Http404("These minutes are not published.")
    items = list(meeting.public_items().prefetch_related("actions"))
    return render(request, "minutes/published_meeting.html", {
        "nav_active": "minutes",
        "meeting": meeting, "items": items,
        "attendees": list(meeting.attendees.all()),
        "actions": meeting.public_actions(),
        "left_out": meeting.items.filter(confidential=True).count(),
    })
