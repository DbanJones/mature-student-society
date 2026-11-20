"""Logging in with an email address and a password.

Associates' usernames are their email addresses, so Django's own backend
already let them in, but only when the address was typed exactly as
stored: "Ann@Example.org" failed for ann@example.org. Raven members have
a CRSid for a username, so a Raven member the committee gave a password
(they have left the University, or Raven is down) could not use their
email address at all.

``EmailLoginBackend`` accepts either the username or the email address,
in any case. An address two accounts share logs nobody in: the site
cannot tell whose password to check. Django's ``ModelBackend`` stays in
AUTHENTICATION_BACKENDS after this one, so sessions it started stay valid.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class EmailLoginBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        if username is None:
            username = kwargs.get(User.USERNAME_FIELD)
        typed = (username or "").strip()
        if not typed or password is None:
            return None
        found = list(User._default_manager.filter(username__iexact=typed)[:2])
        if not found:
            found = list(User._default_manager.filter(email__iexact=typed)[:2])
        if len(found) != 1:
            # No account, or two that share the address. Hash the password
            # anyway, so the answer takes as long as it would for a real one.
            User().set_password(password)
            return None
        user = found[0]
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None

    def user_can_authenticate(self, user):
        return super().user_can_authenticate(user) and not getattr(user, "is_banned", False)
