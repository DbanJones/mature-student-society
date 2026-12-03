"""Importing events from a spreadsheet: Admin -> Events -> Import.

An upload becomes drafts (events/importing.py), shown on one page per
upload. From there an admin fixes rows, sets a tag on several at once,
deletes what isn't wanted, and adds the ready ones to the calendar. Rows
that look like events already on the calendar wait on a page of their
own, where each is shown beside that event: overwrite the event with the
sheet's details, keep the event as it is, or add the row as a different
event. Admins only, like the rest of the panel.
"""

from django.contrib import messages
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import portal_admin_required
from events import importing
from events.models import Category, DraftEvent, EventImport

from .forms import DraftEventForm, EventImportForm
from .models import AuditLog

PENDING = Q(event__isnull=True) & ~Q(outcome=DraftEvent.Outcome.KEPT)


def _panel(request, template, context):
    context.update({"nav_active": "panel", "panel_tab": "event_import"})
    return render(request, f"panel/{template}.html", context)


def _plural(count, word, plural=None):
    return f"{count} {word if count == 1 else (plural or word + 's')}"


@portal_admin_required
def event_import(request):
    """Upload a sheet; see earlier uploads."""
    form = EventImportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        try:
            rows = importing.read_upload(upload)
            batch = importing.create_import(rows, file_name=upload.name, user=request.user, defaults={
                "category": form.cleaned_data["category"],
                "members_only": form.cleaned_data["members_only"],
                "official": form.cleaned_data["official"],
            })
        except importing.ImportProblem as exc:
            form.add_error("file", str(exc))
        else:
            count = batch.drafts.count()
            AuditLog.record(request.user, "import_events", target=batch.file_name,
                            detail=_plural(count, "draft"))
            messages.success(request, f"Read {_plural(count, 'event')} from {batch.file_name}. "
                                      "Check them below, then add them to the calendar.")
            return redirect("panel:event_import_batch", batch.pk)
    batches = EventImport.objects.select_related("uploaded_by").annotate(
        total=Count("drafts"), added=Count("drafts", filter=Q(drafts__event__isnull=False)),
    )[:20]
    return _panel(request, "event_import", {
        "form": form, "batches": batches,
        "columns": [(importing.LABELS[key], names) for key, names in importing.COLUMNS.items()],
        "max_rows": importing.MAX_ROWS,
    })


@portal_admin_required
def event_import_template(request):
    response = HttpResponse(importing.template_csv(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="mss-events-template.csv"'
    return response


def _reviewed(batch):
    drafts = importing.review(list(batch.drafts.select_related(
        "category", "host", "event", "event__category", "matched_event")))
    counts = {status: 0 for status in ("ready", "attention", "duplicate", "added", "updated", "kept")}
    for draft in drafts:
        counts[draft.status] += 1
        draft.shown_end = draft.end or (draft.start + importing.DEFAULT_LENGTH if draft.start else None)
    counts["done"] = counts["added"] + counts["updated"] + counts["kept"]
    return drafts, counts


@portal_admin_required
def event_import_batch(request, pk):
    """Every row of one upload: ready, needing attention, looking like an
    event already on the calendar, or dealt with."""
    batch = get_object_or_404(EventImport.objects.select_related("uploaded_by"), pk=pk)
    drafts, counts = _reviewed(batch)
    return _panel(request, "event_import_batch", {
        "batch": batch, "drafts": drafts, "counts": counts,
        "tags": Category.objects.exclude(slug=importing.FORMAL_SLUG),
        "headings": [(importing.LABELS[key], heading) for key, heading in batch.columns.items()],
    })


@portal_admin_required
def event_import_duplicates(request, pk):
    """Each row that looks like an event already on the calendar, beside
    that event, with the three choices."""
    batch = get_object_or_404(EventImport, pk=pk)
    drafts, counts = _reviewed(batch)
    pairs = []
    for draft in drafts:
        if draft.status != "duplicate":
            continue
        event = draft.duplicate_of
        pairs.append({
            "draft": draft, "event": event, "why": draft.duplicate_why,
            "rows": importing.compare(draft, event),
            "going": event.going_count,
            "can_overwrite": not importing.overwrite_problems(draft),
            "blocking": importing.overwrite_problems(draft),
            "can_add": not draft.problems,
        })
    return _panel(request, "event_import_duplicates", {"batch": batch, "pairs": pairs, "counts": counts})


@portal_admin_required
@require_POST
def event_import_resolve(request, pk):
    """Carry out a choice for a row that looks like an event already on the
    calendar: overwrite it, keep it, or add the row as a different event.
    "overwrite_all" and "keep_all" apply to every pair the page showed."""
    batch = get_object_or_404(EventImport, pk=pk)
    choice = request.POST.get("choice", "")
    back = request.POST.get("back") == "batch"
    if choice in ("overwrite_all", "keep_all"):
        pairs = [value.split(":", 1) for value in request.POST.getlist("pair") if ":" in value]
        choice = choice.replace("_all", "")
    else:
        pairs = [(request.POST.get("draft", ""), request.POST.get("event", ""))]
    done, refused, notes = 0, [], []
    for draft_id, event_id in pairs:
        if not (draft_id.isdigit() and event_id.isdigit()):
            continue
        draft = batch.drafts.filter(pk=draft_id).first()
        if draft is None:
            continue
        try:
            if choice == "overwrite":
                event, left = importing.overwrite(draft, event_id, request.user)
                notes += [f"“{event.title}”: {note}" for note in left]
                AuditLog.record(request.user, "overwrite_event_from_import", target=event.title,
                                detail=f"{batch.file_name}, row {draft.row}")
            elif choice == "keep":
                event = importing.keep_existing(draft, event_id, request.user)
                AuditLog.record(request.user, "keep_event_over_import", target=event.title,
                                detail=f"{batch.file_name}, row {draft.row}")
            elif choice == "different":
                event = importing.add_as_different(draft, event_id, request.user)
                if event is None:
                    refused.append(f"Row {draft.row} is marked as a different event, but needs attention "
                                   "before it can go on the calendar.")
                    continue
                AuditLog.record(request.user, "add_imported_events", target=batch.file_name,
                                detail=f"row {draft.row}: {event.title}, not the same as the event it looked like")
            else:
                messages.error(request, "That isn't something this page can do.")
                break
            done += 1
        except importing.Refused as exc:
            refused.append(str(exc))
    what = _plural(done, "event")
    said = {
        "overwrite": f"Overwrote {what} on the calendar with the sheet's details.",
        "keep": f"Kept {what} on the calendar as {'it was' if done == 1 else 'they were'}.",
        "different": f"Added {what} as new.",
    }
    if done and choice in said:
        messages.success(request, said[choice])
    for note in notes:
        messages.info(request, f"Left as it was: {note}.")
    for message in refused:
        messages.warning(request, message)
    if back:
        return redirect("panel:event_import_batch", batch.pk)
    still = [d for d in importing.review(list(batch.drafts.filter(PENDING))) if d.status == "duplicate"]
    return redirect("panel:event_import_duplicates" if still else "panel:event_import_batch", batch.pk)


@portal_admin_required
@require_POST
def event_import_action(request, pk):
    """What the review page's buttons do to the ticked rows (or all the
    ready ones): add to the calendar, set a tag, delete; reconsider a row
    whose calendar event was kept; or delete the upload."""
    batch = get_object_or_404(EventImport, pk=pk)
    action = request.POST.get("action", "")
    back = redirect("panel:event_import_batch", batch.pk)
    if action == "delete_upload":
        left = batch.drafts.filter(PENDING).count()
        AuditLog.record(request.user, "delete_event_import", target=batch.file_name, detail=_plural(left, "draft"))
        batch.delete()
        messages.success(request, f"Deleted {batch.file_name} and its drafts. Events already on the calendar stay.")
        return redirect("panel:event_import")
    if action == "reconsider":
        draft = batch.drafts.filter(pk=request.POST.get("draft") or 0).first()
        if draft and importing.reconsider(draft):
            messages.success(request, f"Row {draft.row} is waiting for a choice again.")
        return back
    pending = batch.drafts.filter(PENDING)
    if action == "add_ready":
        chosen = list(pending)
    else:
        chosen = list(pending.filter(pk__in=[value for value in request.POST.getlist("ids") if value.isdigit()]))
        if not chosen:
            messages.error(request, "Tick the rows first.")
            return back
    if action in ("add", "add_ready"):
        added = [event for event in (importing.add_to_calendar(draft, request.user) for draft in chosen) if event]
        skipped = len(chosen) - len(added)
        if added:
            AuditLog.record(request.user, "add_imported_events", target=batch.file_name,
                            detail=f"{len(added)} added to the calendar")
            messages.success(request, f"Added {_plural(len(added), 'event')} to the calendar.")
        if skipped and action == "add":
            messages.warning(request, f"{_plural(skipped, 'row')} still need attention or a choice about a "
                                      "possible duplicate, so stayed as drafts.")
        if not added and action == "add_ready":
            messages.info(request, "Nothing is ready yet: fix the rows marked “Needs attention”, and choose "
                                   "what to do with any possible duplicates.")
    elif action == "tag":
        tag = Category.objects.exclude(slug=importing.FORMAL_SLUG).filter(pk=request.POST.get("tag") or 0).first()
        if tag is None:
            messages.error(request, "Choose the tag to set.")
            return back
        for draft in chosen:
            draft.category = tag
            draft.issues.pop("category", None)
            if "category" not in draft.given:
                draft.given.append("category")
            draft.save(update_fields=["category", "issues", "given"])
        messages.success(request, f"Set the tag of {_plural(len(chosen), 'row')} to {tag.emoji} {tag.name}.")
    elif action == "delete":
        DraftEvent.objects.filter(pk__in=[draft.pk for draft in chosen]).delete()
        AuditLog.record(request.user, "delete_drafts", target=batch.file_name, detail=f"{len(chosen)} deleted")
        messages.success(request, f"Deleted {_plural(len(chosen), 'draft')}.")
    else:
        messages.error(request, "That isn't something this page can do.")
    return back


@portal_admin_required
def draft_edit(request, pk):
    """Fix one row: everything the event form has that a sheet can say."""
    draft = get_object_or_404(DraftEvent.objects.select_related("batch", "event"), pk=pk)
    back = reverse("panel:event_import_batch", args=[draft.batch_id]) + f"#row-{draft.row}"
    if draft.event_id:
        messages.info(request, "That one is on the calendar now: change it on the event's own page.")
        return redirect(draft.event)
    if not importing.is_pending(draft):
        messages.info(request, "That row was dropped in favour of the event already on the calendar.")
        return redirect(back)
    form = DraftEventForm(request.POST or None, instance=draft)
    if request.method == "POST" and form.is_valid():
        draft = form.save()
        if request.POST.get("then") == "add":
            event = importing.add_to_calendar(draft, request.user)
            if event:
                AuditLog.record(request.user, "add_imported_events", target=draft.batch.file_name,
                                detail=f"row {draft.row}: {event.title}")
                messages.success(request, f"Saved, and “{event.title}” is on the calendar.")
                return redirect(back)
            messages.warning(request, "Saved, but it can't go on the calendar yet: see what it needs below.")
            return redirect("panel:draft_edit", draft.pk)
        messages.success(request, f"Saved row {draft.row}.")
        return redirect(back)
    importing.review([draft])
    return _panel(request, "draft_event_form", {"draft": draft, "form": form, "back": back})
