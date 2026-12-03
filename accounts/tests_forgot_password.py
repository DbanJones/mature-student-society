""""Forgotten your password?" on the login page: a link by email, the same
answer on screen for every address, and limits on how often it sends."""

import re
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from panel.models import AuditLog

from . import services
from .models import User
from .tests import make_associate, make_member

PASSWORD = "orange-bicycle-42"
NEW_PASSWORD = "lemon-tandem-17"
LINK = re.compile(r"https?://[^/\s]+(/accounts/set-password/\S+/)")


class ForgotPasswordTests(TestCase):
    def setUp(self):
        cache.clear()  # the per-visitor limit lives in the cache
        self.ann = make_associate("ann@example.org", password=PASSWORD)
        self.url = reverse("accounts:forgot_password")

    def ask(self, email, client=None):
        return (client or Client()).post(self.url, {"email": email}, follow=True)

    def log_in(self, typed, password):
        visitor = Client()
        visitor.post(reverse("accounts:login"), {"username": typed, "password": password})
        pk = visitor.session.get("_auth_user_id")
        return User.objects.get(pk=pk) if pk else None

    def test_the_login_page_offers_it(self):
        page = self.client.get(reverse("accounts:login"))
        self.assertContains(page, f'<a class="small" href="{self.url}">Forgotten your password?</a>', html=True)
        form = self.client.get(self.url)
        self.assertContains(form, "Forgotten your password?")
        self.assertContains(form, 'name="email"')

    def test_an_associate_gets_a_link_and_chooses_a_new_password(self):
        page = self.ask("Ann@Example.org")
        self.assertContains(page, "Check your email")
        self.assertContains(page, "<strong>Ann@Example.org</strong>", html=True)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["ann@example.org"])
        self.assertEqual(message.subject, "Reset your MSS password")
        self.assertIn("The link works once, for the next 3 days", message.body)
        entry = AuditLog.objects.get(action=services.RESET_SENT)
        self.assertEqual((entry.actor, entry.target), (None, "ann@example.org"))
        # The old password is untouched until the link is used.
        self.assertTrue(User.objects.get(pk=self.ann.pk).check_password(PASSWORD))
        path = LINK.search(message.body).group(1)
        visitor = Client()
        form = visitor.get(path, follow=True)
        self.assertContains(form, "Choose a new password")
        visitor.post(form.request["PATH_INFO"], {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})
        self.assertEqual(self.log_in("ann@example.org", NEW_PASSWORD), self.ann)
        self.assertIsNone(self.log_in("ann@example.org", PASSWORD))

    def test_an_associate_who_never_set_a_password_gets_a_link_too(self):
        make_associate("new@example.org", password=None)
        self.ask("new@example.org")
        self.assertRegex(mail.outbox[0].body, LINK)

    def test_a_raven_member_is_told_to_use_raven(self):
        make_member("rv123", first_name="Ravi")
        page = self.ask("rv123@cam.ac.uk")
        self.assertContains(page, "Check your email")
        message = mail.outbox[0]
        self.assertEqual(message.subject, "Logging in to MSS")
        self.assertIn("Your account logs in with Raven", message.body)
        self.assertIn("write to the committee at", message.body)
        self.assertNotRegex(message.body, LINK)

    def test_a_raven_member_with_a_password_gets_a_link(self):
        raven = make_member("rv123")
        raven.set_password(PASSWORD)
        raven.save()
        self.ask("rv123@cam.ac.uk")
        self.assertRegex(mail.outbox[0].body, LINK)

    def test_an_unknown_address_reads_the_same_on_screen_and_sends_nothing(self):
        known = self.ask("ann@example.org").content.decode().replace("ann@example.org", "ADDRESS")
        unknown = self.ask("nobody@example.org").content.decode().replace("nobody@example.org", "ADDRESS")
        self.assertEqual(known, unknown)
        self.assertEqual(len(mail.outbox), 1)
        self.assertFalse(AuditLog.objects.filter(target="nobody@example.org").exists())

    def test_banned_and_closed_accounts_get_nothing(self):
        admin = make_member("ad001", is_portal_admin=True)
        self.ann.ban(admin)
        closed = make_associate("closed@example.org")
        closed.is_active = False
        closed.save()
        self.ask("ann@example.org")
        self.ask("closed@example.org")
        self.assertEqual(len(mail.outbox), 0)

    def test_an_address_two_accounts_share_gets_a_note_not_a_link(self):
        make_member("tw001", email="ann@example.org")
        self.ask("ann@example.org")
        message = mail.outbox[0]
        self.assertIn("More than one account uses this address", message.body)
        self.assertNotRegex(message.body, LINK)

    def test_one_address_gets_at_most_three_emails_an_hour(self):
        for _ in range(4):
            page = self.ask("ann@example.org")
            self.assertContains(page, "Check your email")  # the screen never says
        self.assertEqual(len(mail.outbox), 3)
        self.assertTrue(AuditLog.objects.filter(action=services.RESET_HELD, target="ann@example.org").exists())
        AuditLog.objects.filter(action=services.RESET_SENT).update(created_at=timezone.now() - timezone.timedelta(hours=2))
        self.ask("ann@example.org")
        self.assertEqual(len(mail.outbox), 4)  # an hour on, it sends again

    def test_the_whole_site_sends_at_most_forty_an_hour(self):
        AuditLog.objects.bulk_create([
            AuditLog(action=services.RESET_SENT, target=f"other{n}@example.org") for n in range(services.RESETS_PER_HOUR)
        ])
        self.ask("ann@example.org")
        self.assertEqual(len(mail.outbox), 0)

    def test_one_visitor_gets_ten_tries_an_hour(self):
        visitor = Client()
        for n in range(10):
            self.assertEqual(self.ask(f"someone{n}@example.org", visitor).status_code, 200)
        response = visitor.post(self.url, {"email": "ann@example.org"})
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "Too many tries from here", status_code=429)
        self.assertEqual(len(mail.outbox), 0)

    def test_the_form_needs_an_email_address(self):
        response = Client().post(self.url, {"email": "not an address"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid email address")
        self.assertEqual(len(mail.outbox), 0)

    def test_a_logged_in_member_is_sent_to_their_profile(self):
        self.client.force_login(self.ann)
        self.assertRedirects(self.client.get(self.url), reverse("accounts:profile"), fetch_redirect_response=False)

    def test_a_mail_failure_shows_the_same_page_and_is_recorded(self):
        with mock.patch("accounts.services.send_mail", side_effect=OSError("Connection refused")), \
                self.assertLogs("accounts.views", "ERROR"):
            page = self.ask("ann@example.org")
        self.assertContains(page, "Check your email")
        self.assertTrue(AuditLog.objects.filter(action="password_reset_failed", target="ann@example.org").exists())
        self.assertFalse(AuditLog.objects.filter(action=services.RESET_SENT).exists())  # doesn't use up a try

    def test_the_form_needs_its_token(self):
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post(self.url, {"email": "ann@example.org"}).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(SITE_URL="https://mss.example")
    def test_the_link_uses_the_sites_own_address(self):
        self.ask("ann@example.org")
        self.assertIn("https://mss.example/accounts/set-password/", mail.outbox[0].body)
        self.assertIn("log in at https://mss.example/accounts/login/", mail.outbox[0].body)

    def test_the_audit_log_says_who_asked(self):
        self.ask("ann@example.org")
        admin = make_member("ad001", is_portal_admin=True)
        self.client.force_login(admin)
        page = self.client.get(reverse("panel:audit"))
        self.assertContains(page, "Someone on the login page")
        self.assertContains(page, "emailed a link to choose a new password")
