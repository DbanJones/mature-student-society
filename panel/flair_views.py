"""Flairs in the admin panel: Admin -> People -> Flairs, where admins make
flairs and see who has each, and the "Flairs" card on a member's page.
Giving and taking go through accounts.flairs."""

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts import flairs
from accounts.decorators import portal_admin_required
from accounts.models import Flair, MemberFlair, User

from .forms import FLAIR_EMOJI, FlairForm
from .models import AuditLog


def _back(request, fallback):
    target = request.POST.get("next", "")
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
        return redirect(target)
    return redirect(fallback)


def _people():
    members = User.objects.filter(is_banned=False, is_active=True).exclude(first_name="")
    return [flairs.person_label(user) for user in members.order_by("first_name", "last_name")]


@portal_admin_required
def flair_list(request):
    """Every flair with who has it, and the form to make a new one."""
    form = FlairForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        flair = form.save(commit=False)
        flair.created_by = request.user
        flair.save()
        AuditLog.record(request.user, "create_flair", target=str(flair))
        messages.success(request, f"Made the {flair} flair. Give it to someone below.")
        return redirect(reverse("panel:flairs") + f"#flair-{flair.pk}")
    rows = list(
        Flair.objects.annotate(holders=Count("awards"))
        .prefetch_related("awards__member")
    )
    return render(request, "panel/flairs.html", {
        "nav_active": "panel", "panel_tab": "flairs",
        "flairs": rows, "form": form, "emoji": FLAIR_EMOJI, "people": _people(),
    })


@portal_admin_required
def flair_edit(request, pk):
    flair = get_object_or_404(Flair, pk=pk)
    form = FlairForm(request.POST or None, instance=flair)
    if request.method == "POST" and form.is_valid():
        form.save()
        AuditLog.record(request.user, "edit_flair", target=str(flair))
        messages.success(request, f"Saved the {flair} flair.")
        return redirect(reverse("panel:flairs") + f"#flair-{flair.pk}")
    return render(request, "panel/flair_form.html", {
        "nav_active": "panel", "panel_tab": "flairs",
        "flair": flair, "form": form, "emoji": FLAIR_EMOJI,
        "holders": flair.awards.select_related("member").count(),
    })


@portal_admin_required
@require_POST
def flair_delete(request, pk):
    flair = get_object_or_404(Flair, pk=pk)
    holders = flair.awards.count()
    AuditLog.record(request.user, "delete_flair", target=str(flair), detail=f"taken from {holders}")
    flair.delete()
    took = f", and took it from {holders} member{'s' if holders != 1 else ''}" if holders else ""
    messages.success(request, f"Deleted the {flair} flair{took}.")
    return redirect("panel:flairs")


@portal_admin_required
@require_POST
def flair_give(request):
    """Give a flair to a member: from the Flairs page (a name typed or picked
    from the list) or from the member's own page (their id)."""
    flair = Flair.objects.filter(pk=request.POST.get("flair") or 0).first()
    member_id = request.POST.get("member", "")
    if member_id.isdigit():
        member = User.objects.filter(pk=member_id, is_banned=False).first()
    else:
        member = flairs.find_member(request.POST.get("member_text", ""))
    fallback = reverse("panel:flairs") + (f"#flair-{flair.pk}" if flair else "")
    if flair is None:
        messages.error(request, "Choose a flair to give.")
        return _back(request, fallback)
    if member is None:
        messages.error(request, "Choose the member from the list as you type their name.")
        return _back(request, fallback)
    name = member.get_full_name() or member.username
    award = flairs.give(member, flair, request.user, request.POST.get("note", ""))
    if award is None:
        messages.info(request, f"{name} already has the {flair} flair.")
    else:
        AuditLog.record(request.user, "give_flair", target=member, detail=str(flair))
        messages.success(request, f"{name} now has the {flair} flair, and has been told.")
    return _back(request, fallback)


@portal_admin_required
@require_POST
def flair_take(request, pk):
    award = get_object_or_404(MemberFlair.objects.select_related("flair", "member"), pk=pk)
    name = award.member.get_full_name() or award.member.username
    AuditLog.record(request.user, "take_flair", target=award.member, detail=str(award.flair))
    flairs.take(award)
    messages.success(request, f"Took the {award.flair} flair from {name}.")
    return _back(request, reverse("panel:flairs") + f"#flair-{award.flair_id}")
