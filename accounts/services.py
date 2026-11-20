"""Account-related services shared with other apps (the admin panel imports
``send_associate_invite`` when approving waitlist requests)."""

import datetime

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core import emailbody
from core.net import absolute_url


def build_set_password_url(user, request):
    """Absolute URL for the one-time set-password page for ``user``.

    The link works once: setting a password, or logging in, ends it. Until
    then it lasts PASSWORD_RESET_TIMEOUT (three days unless set). Built from
    DJANGO_SITE_URL when that is set, so a forged Host header can't bend it.
    """
    uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    path = reverse("accounts:set_password", kwargs={"uidb64": uidb64, "token": token})
    return absolute_url(request, path)


def link_lifetime():
    """How long a set-password link lasts, in words: "3 days"."""
    seconds = settings.PASSWORD_RESET_TIMEOUT
    days, hours = seconds // 86400, seconds // 3600
    if days >= 1 and seconds % 86400 == 0:
        return f"{days} day{'s' if days != 1 else ''}"
    return f"{max(hours, 1)} hour{'s' if hours != 1 else ''}"


def link_expires():
    """When a link made now stops working."""
    from django.utils import timezone

    return timezone.now() + datetime.timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT)


def password_help_message(user, url):
    """The words for a set-password link sent by the committee: the email's
    body, and the message an admin copies into a reply or WhatsApp."""
    first_name = user.first_name or "there"
    lines = [
        f"Hi {first_name},",
        "",
        "Here is a link to set a new password for the Mature Student Society "
        f"members' portal. It works once, for the next {link_lifetime()}:",
        "",
        f"    {url}",
        "",
        f"Then log in with your email address ({user.email}) and the new password.",
    ]
    if user.crsid:
        lines += ["", "You can still log in with Raven as well, while your University account works."]
    lines += [
        "",
        "If you didn't ask for this, you can ignore it: nothing changes until the link is used.",
        "",
        "— The MSS committee",
    ]
    return "\n".join(lines) + "\n"


def send_password_help(user, request):
    """Email ``user`` a link to set a new password, at their address on file.
    Sent by an admin from the member's page in the admin panel. Returns the link."""
    url = build_set_password_url(user, request)
    body = password_help_message(user, url)
    subject = "Set a new password for MSS"
    send_mail(
        subject=subject,
        message=body,
        from_email=None,
        recipient_list=[user.email],
        html_message=emailbody.plain_html(body, base=absolute_url(request, "/"), title=subject),
    )
    return url


def send_associate_invite(user, request):
    """Email a newly-approved associate their set-password link.

    Called by the admin panel after a waitlist request is approved. Works with
    the console email backend in development (the link is printed to stdout).
    Returns the set-password URL so callers can log or display it.
    """
    url = build_set_password_url(user, request)
    first_name = user.first_name or "there"
    body = (
        f"Hi {first_name},\n\n"
        "Good news — your request to join the University of Cambridge Mature "
        "Student Society members' portal has been approved.\n\n"
        "Set your password using this one-time link:\n\n"
        f"    {url}\n\n"
        f"You'll then be able to log in at any time with your email address "
        f"({user.email}) and your new password.\n\n"
        "We're looking forward to seeing you at an event soon.\n\n"
        "— The MSS committee\n"
    )
    send_mail(
        subject="Your MSS account is approved",
        message=body,
        from_email=None,  # DEFAULT_FROM_EMAIL
        recipient_list=[user.email],
        html_message=emailbody.plain_html(body, base=request.build_absolute_uri("/"), title="Your MSS account is approved"),
    )
    return url


def send_profile_reminder(user, request):
    """Email a member who logged in but never finished the terms/profile
    step. Sent from the panel's "Remind" action."""
    login_url = request.build_absolute_uri(reverse("accounts:login"))
    first_name = user.first_name or "there"
    body = f"""Hi {first_name},

You started setting up your account on the University of Cambridge Mature
Student Society members' portal but didn't quite finish. Completing your
details takes about a minute, and until then you won't appear in the members
directory or be able to RSVP to events.

Pick up where you left off:

    {login_url}

If you'd rather not have an account, you can ignore this email.

— The MSS committee
"""
    send_mail(
        subject="Finish setting up your MSS account",
        message=body,
        from_email=None,
        recipient_list=[user.email],
        html_message=emailbody.plain_html(body, base=request.build_absolute_uri("/"), title="Finish setting up your MSS account"),
    )
