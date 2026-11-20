"""Helping a member who can't log in.

From a member's page in the admin panel (Members -> Edit -> "Help them log
in") any admin can send that member a link to set a new password, by email
or as a link to paste into a reply or WhatsApp. The link works once, for
PASSWORD_RESET_TIMEOUT, and the old password keeps working until it is
used, so sending one never locks anyone out.

A Raven member given a password can then log in with their email address
too (accounts/backends.py), which is what someone needs once they have left
the University.

Only a super admin can do this for a super admin's account: a link shown
on screen would otherwise let any admin take over the webmaster's account.
Everything is in the audit log.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts import services as account_services
from accounts.decorators import portal_admin_required
from accounts.models import User

from . import listsync
from .forms import PasswordHelpForm
from .models import AuditLog


def _name(member):
    return member.get_full_name() or member.username


def login_facts(member, viewer):
    """What the member's page says about how they log in, and whether this
    admin may send them a password link."""
    others = User.objects.none()
    if member.email:
        others = User.objects.filter(
            Q(email__iexact=member.email) | Q(username__iexact=member.email)
        ).exclude(pk=member.pk)
    return {
        "raven": bool(member.crsid),
        "has_password": member.has_usable_password(),
        "shares_email": list(others[:3]),
        "blocked": member.is_banned or not member.is_active,
        "can_help": viewer.is_super_admin or not member.is_super_admin,
        "lifetime": account_services.link_lifetime(),
    }


def _change_email(request, member, address):
    """Make ``address`` the member's email; an associate whose login was the
    old address logs in with the new one."""
    old = member.email or ""
    member.email = address
    fields = ["email"]
    if member.account_type == User.AccountType.ASSOCIATE and member.username.lower() == old.lower():
        member.username = address.lower()
        fields.append("username")
    member.save(update_fields=fields)
    if old and listsync.mailbox_key(old) != listsync.mailbox_key(address):
        listsync.queue_removal([], request.user, "a member's email address changed", addresses=[old])
    AuditLog.record(request.user, "edit_member", target=member, detail=f"email changed from {old or 'none'} to help them log in")


@portal_admin_required
@require_POST
def member_password(request, pk):
    """Email a member a link to set a new password, or show one to send."""
    member = get_object_or_404(User, pk=pk)
    back = reverse("panel:member_edit", args=[member.pk]) + "#login-help"
    if member.is_super_admin and not request.user.is_super_admin:
        raise PermissionDenied("Only a super admin can do this for a super admin.")
    if member.is_banned or not member.is_active:
        messages.error(request, f"{_name(member)} is banned, so no password would let them in. Unban them first.")
        return redirect(back)
    form = PasswordHelpForm(request.POST, member=member)
    if not form.is_valid():
        messages.error(request, " ".join(form.errors.get("email", ["Check the address."])))
        return redirect(back)
    address = form.cleaned_data["email"]
    if address != member.email:
        _change_email(request, member, address)
    if request.POST.get("how") == "copy":
        url = account_services.build_set_password_url(member, request)
        AuditLog.record(request.user, "password_link_shown", target=member,
                        detail=f"a link to set a password, for {member.email}")
        response = render(request, "panel/password_link.html", {
            "nav_active": "panel", "panel_tab": "members",
            "member": member, "url": url,
            "message": account_services.password_help_message(member, url),
            "expires": account_services.link_expires(),
            "lifetime": account_services.link_lifetime(),
        })
        response["Cache-Control"] = "no-store"
        return response
    try:
        account_services.send_password_help(member, request)
    except Exception as exc:
        messages.error(request, f"Couldn't email {member.email}: {exc}. Use “Show me the link” and send it yourself.")
        return redirect(back)
    AuditLog.record(request.user, "password_link_emailed", target=member, detail=f"to {member.email}")
    messages.success(
        request,
        f"Emailed {_name(member)} a link to set a new password, at {member.email}. It works once, for "
        f"{account_services.link_lifetime()}. If it doesn't arrive, use “Show me the link” and send it yourself.",
    )
    return redirect(back)
