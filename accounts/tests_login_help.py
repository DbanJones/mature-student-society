"""Helping a member who can't log in: logging in by email address, and
the admin panel's "Help them log in" card (panel/login_views.py)."""

import re

from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from panel.models import AuditLog

from .models import User
from .tests import make_associate, make_member

PASSWORD = "orange-bicycle-42"
NEW_PASSWORD = "lemon-tandem-17"


def log_in(client, typed, password):
    """Log in through the real form; the account it logged in, or None."""
    client.post(reverse("accounts:login"), {"username": typed, "password": password})
    pk = client.session.get("_auth_user_id")
    return User.objects.get(pk=pk) if pk else None


class EmailLoginTests(TestCase):
    def test_an_associate_may_type_their_address_in_any_case(self):
        ann = make_associate("ann@example.org", password=PASSWORD)
        self.assertEqual(log_in(self.client, "  Ann@Example.ORG ", PASSWORD), ann)

    def test_a_raven_member_with_a_password_can_use_their_email_address_or_crsid(self):
        raven = make_member("rv123", email="rv123@cam.ac.uk")
        self.assertFalse(raven.has_usable_password())
        self.assertIsNone(log_in(self.client, "rv123@cam.ac.uk", ""))
        raven.set_password(PASSWORD)
        raven.save()
        self.assertEqual(log_in(Client(), "rv123@cam.ac.uk", PASSWORD), raven)
        self.assertEqual(log_in(Client(), "RV123", PASSWORD), raven)
        self.assertIsNone(log_in(Client(), "rv123@cam.ac.uk", "wrong-password-1"))

    def test_an_address_two_accounts_share_logs_neither_in_by_email(self):
        one = make_member("sh001", email="shared@example.org")
        two = make_member("sh002", email="Shared@example.org")
        for member in (one, two):
            member.set_password(PASSWORD)
            member.save()
        self.assertIsNone(log_in(self.client, "shared@example.org", PASSWORD))
        self.assertEqual(log_in(Client(), "sh002", PASSWORD), two)  # the username still works

    def test_a_banned_member_stays_out(self):
        admin = make_member("ad001", is_portal_admin=True)
        ann = make_associate("ann@example.org", password=PASSWORD)
        ann.ban(admin)
        self.assertIsNone(log_in(self.client, "ann@example.org", PASSWORD))

    def test_the_login_page_says_how_to_get_a_link(self):
        page = self.client.get(reverse("accounts:login"))
        self.assertContains(page, "<h2>Email and password</h2>", html=True)
        self.assertContains(page, "can't use Raven any more?")
        self.assertContains(page, "send you a link to set a new one")


class LoginHelpTests(TestCase):
    def setUp(self):
        self.admin = make_member("ad001", first_name="Ada", last_name="Admin", is_portal_admin=True)
        self.ann = make_associate("ann@example.org", password=PASSWORD)
        self.raven = make_member("rv123", first_name="Ravi", last_name="Raven")
        self.client.force_login(self.admin)

    def url(self, member):
        return reverse("panel:member_password", args=[member.pk])

    def page(self, member):
        return self.client.get(reverse("panel:member_edit", args=[member.pk]))

    def link_in(self, text):
        found = re.search(r"https?://testserver(/accounts/set-password/\S+/)", text)
        self.assertIsNotNone(found, text)
        return found.group(1)

    def set_password_with(self, path, password=NEW_PASSWORD):
        visitor = Client()
        form = visitor.get(path, follow=True)
        self.assertContains(form, 'name="new_password1"')
        done = visitor.post(form.request["PATH_INFO"], {"new_password1": password, "new_password2": password},
                            follow=True)
        return visitor, done

    def test_the_member_page_says_how_they_log_in(self):
        page = self.page(self.ann)
        self.assertContains(page, 'id="login-help"')
        self.assertContains(page, "their email address and a password")
        self.assertContains(page, "Never")  # never logged in
        self.assertContains(page, "Email them the link")
        self.assertContains(page, "Show me the link to send")
        page = self.page(self.raven)
        self.assertContains(page, "Raven, as <code>rv123</code>")
        self.assertContains(page, "None: Raven only")
        self.assertContains(page, "useful once they have left the University")
        members = self.client.get(reverse("panel:members"))
        self.assertContains(members, reverse("panel:member_edit", args=[self.ann.pk]) + "#login-help")

    def test_emailing_a_link_lets_them_choose_a_new_password(self):
        response = self.client.post(self.url(self.ann), {"email": "ann@example.org", "how": "email"}, follow=True)
        self.assertContains(response, "Emailed Ann Associate a link to set a new password, at ann@example.org")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["ann@example.org"])
        self.assertEqual(message.subject, "Set a new password for MSS")
        self.assertIn("It works once, for the next 3 days", message.body)
        self.assertNotIn("Raven", message.body)
        self.assertTrue(AuditLog.objects.filter(action="password_link_emailed", detail="to ann@example.org").exists())
        # Her old password still works until the link is used.
        self.assertTrue(User.objects.get(pk=self.ann.pk).check_password(PASSWORD))
        path = self.link_in(message.body)
        visitor = Client()
        form = visitor.get(path, follow=True)
        self.assertContains(form, "Choose a new password")  # she has a password already
        done = visitor.post(form.request["PATH_INFO"], {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
                            follow=True)
        self.assertContains(done, "Log in below with your email address, ann@example.org")
        self.assertIsNone(log_in(Client(), "ann@example.org", PASSWORD))
        self.assertEqual(log_in(Client(), "ann@example.org", NEW_PASSWORD), self.ann)
        # The link works once.
        again = Client().get(path, follow=True)
        self.assertContains(again, "This link has expired")

    def test_a_raven_member_who_left_gets_a_password_at_a_new_address(self):
        response = self.client.post(self.url(self.raven), {"email": "ravi@home.example", "how": "email"}, follow=True)
        self.assertContains(response, "at ravi@home.example")
        self.raven.refresh_from_db()
        self.assertEqual(self.raven.email, "ravi@home.example")
        self.assertEqual(self.raven.username, "rv123")  # a Raven account keeps its CRSid login
        message = mail.outbox[0]
        self.assertEqual(message.to, ["ravi@home.example"])
        self.assertIn("You can still log in with Raven as well", message.body)
        self.assertTrue(AuditLog.objects.filter(action="edit_member", target__contains="Ravi").exists())
        self.set_password_with(self.link_in(message.body))
        self.assertEqual(log_in(Client(), "ravi@home.example", NEW_PASSWORD), self.raven)

    def test_a_new_address_for_an_associate_becomes_their_login(self):
        self.client.post(self.url(self.ann), {"email": "Ann.New@example.org", "how": "email"})
        self.ann.refresh_from_db()
        self.assertEqual((self.ann.email, self.ann.username), ("Ann.New@example.org", "ann.new@example.org"))
        self.assertEqual(log_in(Client(), "ann.new@example.org", PASSWORD), self.ann)

    def test_an_address_another_account_uses_is_refused(self):
        make_member("ot999", first_name="Other", last_name="Person", email="taken@example.org")
        response = self.client.post(self.url(self.ann), {"email": "TAKEN@example.org", "how": "email"}, follow=True)
        self.assertContains(response, "Another account, Other Person, already uses TAKEN@example.org")
        self.ann.refresh_from_db()
        self.assertEqual(self.ann.email, "ann@example.org")
        self.assertEqual(len(mail.outbox), 0)

    def test_showing_the_link_sends_nothing_and_is_recorded(self):
        response = self.client.post(self.url(self.ann), {"email": "ann@example.org", "how": "copy"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertContains(response, "Anyone with this link can set Ann's password")
        self.assertContains(response, "Copy the message")
        self.assertEqual(len(mail.outbox), 0)
        self.assertTrue(AuditLog.objects.filter(action="password_link_shown").exists())
        path = self.link_in(response.content.decode())
        self.set_password_with(path)
        self.assertEqual(log_in(Client(), "ann@example.org", NEW_PASSWORD), self.ann)

    def test_logging_in_with_the_old_password_cancels_the_link(self):
        self.client.post(self.url(self.ann), {"email": "ann@example.org", "how": "email"})
        path = self.link_in(mail.outbox[0].body)
        self.assertEqual(log_in(Client(), "ann@example.org", PASSWORD), self.ann)
        self.assertContains(Client().get(path, follow=True), "This link has expired")

    def test_the_page_warns_when_the_address_is_shared(self):
        make_member("tw999", first_name="Twin", last_name="Account", email="ann@example.org")
        page = self.page(self.ann)
        self.assertContains(page, "Twin Account</a>")
        self.assertContains(page, "so it won't log either of them in")

    def test_a_banned_member_gets_no_link(self):
        self.ann.ban(self.admin)
        self.assertContains(self.page(self.ann), "no password will let them in")
        response = self.client.post(self.url(self.ann), {"email": "ann@example.org", "how": "email"}, follow=True)
        self.assertContains(response, "Unban them first")
        self.assertEqual(len(mail.outbox), 0)

    def test_only_a_super_admin_can_reset_a_super_admin(self):
        boss = make_member("sp001", first_name="Sue", last_name="Super", is_portal_admin=True, is_super_admin=True)
        self.assertContains(self.page(boss), "Only a super admin can send a password link")
        response = self.client.post(self.url(boss), {"email": boss.email, "how": "copy"})
        self.assertEqual(response.status_code, 403)
        self.admin.is_super_admin = True
        self.admin.save()
        response = self.client.post(self.url(boss), {"email": boss.email, "how": "copy"})
        self.assertEqual(response.status_code, 200)

    def test_only_admins_and_only_by_post(self):
        self.assertEqual(self.client.get(self.url(self.ann)).status_code, 405)
        member = Client()
        member.force_login(self.raven)
        self.assertEqual(member.post(self.url(self.ann), {"email": "x@example.org", "how": "copy"}).status_code, 403)
        anonymous = Client().post(self.url(self.ann), {"email": "x@example.org", "how": "copy"})
        self.assertEqual(anonymous.status_code, 302)
        self.ann.refresh_from_db()
        self.assertEqual(self.ann.email, "ann@example.org")

    @override_settings(PASSWORD_RESET_TIMEOUT=60 * 60 * 24)
    def test_the_message_says_how_long_the_link_lasts(self):
        self.client.post(self.url(self.ann), {"email": "ann@example.org", "how": "email"})
        self.assertIn("It works once, for the next 1 day", mail.outbox[0].body)

    @override_settings(SITE_URL="https://mss.example")
    def test_the_link_uses_the_sites_own_address(self):
        response = self.client.post(self.url(self.ann), {"email": "ann@example.org", "how": "copy"})
        self.assertContains(response, "https://mss.example/accounts/set-password/")
        self.assertNotContains(response, "testserver/accounts/set-password/")
