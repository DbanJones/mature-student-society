"""Panel app tests: permission gating, the waitlist approval flow, member
management rules and the What's On mailer.

The suite runs against a self-contained URLconf (this module doubles as one)
so it does not depend on the other apps' URL files, which are developed in
parallel. Stub routes provide every URL name that base.html references.
"""

import datetime
import json
import re
import sys
import types
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import include, path, reverse
from django.utils import timezone

from accounts.models import WaitlistRequest, WhatsAppAccessRequest
from core.models import BUILTIN_TABS, SiteConfig, SitePage
from events import lunch
from events.models import Category, Event
from panel import ai, services
from panel.models import AuditLog, MailLog
from testimonials.models import Testimonial

User = get_user_model()

# The panel calls accounts.services.send_associate_invite (built in parallel
# by the accounts app). Provide a stand-in module if it has not landed yet so
# these tests stay runnable in isolation; mock.patch targets it either way.
try:
    from accounts import services as _accounts_services  # noqa: F401
except ImportError:  # pragma: no cover - only pre-integration
    _stub_module = types.ModuleType("accounts.services")

    def _stub_invite(user, request):
        mail.EmailMessage("Set your password", "stub invite", to=[user.email]).send()

    _stub_module.send_associate_invite = _stub_invite
    sys.modules["accounts.services"] = _stub_module


def _stub_view(request, *args, **kwargs):
    return HttpResponse("stub")


def _ns(app_name, routes):
    return include(
        ([path(route, _stub_view, name=name) for route, name in routes], app_name)
    )


urlpatterns = [
    path("admin/", include("panel.urls")),
    path("formals/", _ns("formals", [
        ("", "index"), ("committee/", "committee"),
        ("committee/statistics/", "statistics"),
        ("<int:pk>/", "detail"), ("swaps/<int:pk>/", "exchange"),
    ])),
    path("", _ns("core", [
        ("", "home"), ("about/", "about"),
        ("wellbeing/", "wellbeing"), ("policies/", "policies"),
        ("terms/", "terms"), ("pages/<slug:slug>/", "site_page"),
        ("search/", "search"), ("banner/dismiss/", "dismiss_banner"),
        ("pages/<slug:slug>/edit/", "site_page_edit"),
        ("pages/<slug:slug>/history/", "site_page_history"),
        ("bridgemas-formal/", "winter_ball"), ("menu/", "menu"), ("preview/", "preview"),
        ("pictures/upload/", "picture_upload"),
        ("unsubscribe/", "unsubscribe"), ("resubscribe/<str:token>/", "resubscribe"),
    ])),
    path("accounts/", _ns("accounts", [
        ("login/", "login"), ("logout/", "logout"), ("waitlist/", "waitlist"),
        ("profile-setup/", "profile_setup"), ("profile/", "profile"),
        ("terms/", "terms"),
        ("set-password/<uidb64>/<token>/", "set_password"),
    ])),
    path("events/", _ns("events", [
        ("", "calendar"),
        ("groups/", "groups"),
        ("groups/<slug:slug>/", "tag_page"),
        ("groups/<slug:slug>/edit/", "tag_edit"),
        ("<slug:slug>/", "detail"),
        ("<slug:slug>/edit/", "edit"),
    ])),
    path("guide/", _ns("guide", [("", "index")])),
    path("faq/", _ns("faq", [("", "index"), ("who-to-contact/", "contacts"),
                             ("colleges/", "colleges"), ("departments/", "departments")])),
    path("supper-club/", _ns("supper", [("", "index")])),
    path("members/", _ns("members", [
        ("", "directory"), ("<str:username>/", "profile"),
    ])),
    path("messages/", _ns("inbox", [
        ("", "inbox"), ("<str:username>/", "thread"),
        ("<str:username>/block/", "block_toggle"),
    ])),
    path("me/", _ns("dashboard", [("", "home")])),
    path("testimonials/", _ns("testimonials", [
        ("", "index"), ("submit/", "submit"), ("<int:pk>/withdraw/", "withdraw"),
    ])),
    path("polls/", include("polls.urls")),
    path("surveys/", include("surveys.urls")),
    path("notifications/", include("notifications.urls")),
    path("committee/", include("minutes.urls")),
]


# Text between two tags that shows a web address: what Outlook would garble.
VISIBLE_ADDRESS = r">[^<]*(?:https?://|www\.)[^<]*<"


def html_part(message):
    """The HTML part of a sent email, which must be its one alternative."""
    (content, mimetype), = message.alternatives
    assert mimetype == "text/html", mimetype
    return content


def html_links(html):
    """``[(address, words), ...]`` for every link in an email's HTML part."""
    return [(href, re.sub(r"<[^>]+>", "", words))
            for href, words in re.findall(r'<a href="([^"]*)"[^>]*>(.*?)</a>', html, re.S)]


@override_settings(ROOT_URLCONF="panel.tests")
class PanelTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        # The panel's default actor is the super admin (webmaster): admin
        # appointment/removal is reserved for them.
        cls.admin = User.objects.create_user(
            username="adm1", password="pw", email="adm1@cam.ac.uk", crsid="adm1",
            first_name="Ada", last_name="Admin", college="wolfson",
            mobile="+44 7700 900000", is_portal_admin=True, is_super_admin=True,
        )
        cls.member = User.objects.create_user(
            username="mem1", password="pw", email="mem1@cam.ac.uk", crsid="mem1",
            first_name="Mia", last_name="Member", college="darwin",
            mobile="+44 7700 900001",
        )

    @staticmethod
    def all_panel_urls():
        """Every panel URL; pk-taking routes get an arbitrary pk because the
        admin gate fires before any object lookup."""
        return [
            reverse("panel:home"),
            reverse("panel:waitlist"),
            reverse("panel:members"),
            reverse("panel:whatsapp_requests"),
            reverse("panel:stats"),
            reverse("panel:mailer"),
            reverse("panel:audit"),
            reverse("panel:waitlist_review", args=[1]),
            reverse("panel:member_edit", args=[1]),
            reverse("panel:member_toggle_admin", args=[1]),
            reverse("panel:member_ban", args=[1]),
            reverse("panel:member_unban", args=[1]),
            reverse("panel:member_delete", args=[1]),
            reverse("panel:member_reset_whatsapp", args=[1]),
            reverse("panel:member_remind", args=[1]),
            reverse("panel:member_messaging", args=[1]),
            reverse("panel:messaging_settings"),
            reverse("panel:members_cleanup"),
            reverse("panel:whatsapp_handle", args=[1]),
            reverse("panel:testimonials"),
            reverse("panel:testimonial_action", args=[1]),
            reverse("panel:health"),
            reverse("panel:health_run"),
            reverse("panel:health_error_resolve", args=[1]),
            reverse("panel:health_mail_handled", args=[1]),
            reverse("panel:ball_event"),
            reverse("panel:page_text", args=["about"]),
            reverse("panel:page_body_create", args=["wellbeing"]),
        ]


class PermissionTests(PanelTestCase):
    def test_anonymous_is_redirected_to_login(self):
        for url in self.all_panel_urls():
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn("/accounts/login/", response.url, url)

    def test_logged_in_non_admin_gets_403(self):
        self.client.force_login(self.member)
        for url in self.all_panel_urls():
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403, url)

    def test_admin_can_load_every_page(self):
        self.client.force_login(self.admin)
        for name in ["home", "waitlist", "members", "members_cleanup", "events",
                     "messages", "whatsapp_requests", "content", "contact_map",
                     "pages", "navigation", "testimonials", "terms", "stats",
                     "mailer", "audit", "superadmin", "polls", "about", "surveys", "pictures", "old_list",
                     "health", "ball_event"]:
            response = self.client.get(reverse(f"panel:{name}"))
            self.assertEqual(response.status_code, 200, name)

    def test_regular_admin_cannot_manage_admins_or_super_tab(self):
        regular = User.objects.create_user(
            username="adm2", password="pw", email="adm2@cam.ac.uk", crsid="adm2",
            first_name="Reg", last_name="Admin", college="darwin",
            mobile="+44 7700 900003", is_portal_admin=True,
        )
        self.client.force_login(regular)
        response = self.client.post(
            reverse("panel:member_toggle_admin", args=[self.member.pk])
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            self.client.get(reverse("panel:superadmin")).status_code, 403
        )


class WaitlistTests(PanelTestCase):
    def setUp(self):
        self.wreq = WaitlistRequest.objects.create(
            first_name="Pat", last_name="Partner",
            email="Pat.Partner@Example.com", mobile="+44 7700 900999",
            connection="Partner of Mia Member (Darwin)",
        )
        self.client.force_login(self.admin)

    def _review_url(self):
        return reverse("panel:waitlist_review", args=[self.wreq.pk])

    def test_approve_creates_associate_and_sends_invite(self):
        def fake_invite(user, request):
            mail.EmailMessage("Set your MSS password", "link", to=[user.email]).send()

        with mock.patch(
            "accounts.services.send_associate_invite", side_effect=fake_invite
        ) as invite:
            response = self.client.post(
                self._review_url(),
                {"decision": "approve", "review_note": "Checked with Mia"},
            )
        self.assertRedirects(response, reverse("panel:waitlist"))

        user = User.objects.get(username="pat.partner@example.com")
        self.assertEqual(user.email, "pat.partner@example.com")
        self.assertEqual(user.account_type, User.AccountType.ASSOCIATE)
        self.assertEqual(user.first_name, "Pat")
        self.assertEqual(user.mobile, "+44 7700 900999")
        self.assertFalse(user.has_usable_password())

        self.wreq.refresh_from_db()
        self.assertEqual(self.wreq.status, WaitlistRequest.Status.APPROVED)
        self.assertEqual(self.wreq.created_user, user)
        self.assertEqual(self.wreq.reviewed_by, self.admin)
        self.assertEqual(self.wreq.review_note, "Checked with Mia")
        self.assertIsNotNone(self.wreq.reviewed_at)

        self.assertTrue(invite.called)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("pat.partner@example.com", mail.outbox[0].to)
        self.assertTrue(
            AuditLog.objects.filter(actor=self.admin, action="approve_waitlist").exists()
        )

    def test_approve_with_existing_account_links_without_crash(self):
        existing = User.objects.create_user(
            username="pat.partner@example.com",
            email="pat.partner@example.com",
            password="pw",
        )
        before = User.objects.count()
        with mock.patch("accounts.services.send_associate_invite") as invite:
            response = self.client.post(self._review_url(), {"decision": "approve"})
        self.assertRedirects(response, reverse("panel:waitlist"))
        self.assertEqual(User.objects.count(), before)
        self.assertFalse(invite.called)
        self.wreq.refresh_from_db()
        self.assertEqual(self.wreq.status, WaitlistRequest.Status.APPROVED)
        self.assertEqual(self.wreq.created_user, existing)

    def test_reject_records_note_and_audit(self):
        response = self.client.post(
            self._review_url(), {"decision": "reject", "review_note": "No connection"}
        )
        self.assertRedirects(response, reverse("panel:waitlist"))
        self.wreq.refresh_from_db()
        self.assertEqual(self.wreq.status, WaitlistRequest.Status.REJECTED)
        self.assertEqual(self.wreq.review_note, "No connection")
        self.assertEqual(self.wreq.reviewed_by, self.admin)
        self.assertIsNone(self.wreq.created_user)
        self.assertTrue(
            AuditLog.objects.filter(actor=self.admin, action="reject_waitlist").exists()
        )
        self.assertEqual(User.objects.filter(email__iexact=self.wreq.email).count(), 0)


class MemberManagementTests(PanelTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_admin_cannot_demote_themselves(self):
        response = self.client.post(
            reverse("panel:member_toggle_admin", args=[self.admin.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_portal_admin)
        self.assertFalse(AuditLog.objects.filter(action="demote_admin").exists())

    def test_promote_then_demote_other_member(self):
        self.client.post(reverse("panel:member_toggle_admin", args=[self.member.pk]))
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_portal_admin)
        self.assertTrue(AuditLog.objects.filter(action="promote_admin").exists())

        self.client.post(reverse("panel:member_toggle_admin", args=[self.member.pk]))
        self.member.refresh_from_db()
        self.assertFalse(self.member.is_portal_admin)
        self.assertTrue(AuditLog.objects.filter(action="demote_admin").exists())

    def test_ban_and_unban(self):
        self.client.post(reverse("panel:member_ban", args=[self.member.pk]))
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_banned)
        self.assertFalse(self.member.is_active)
        self.assertEqual(self.member.banned_by, self.admin)
        self.assertTrue(AuditLog.objects.filter(action="ban").exists())

        self.client.post(reverse("panel:member_unban", args=[self.member.pk]))
        self.member.refresh_from_db()
        self.assertFalse(self.member.is_banned)
        self.assertTrue(self.member.is_active)
        self.assertTrue(AuditLog.objects.filter(action="unban").exists())

    def test_admin_cannot_ban_themselves(self):
        self.client.post(reverse("panel:member_ban", args=[self.admin.pk]))
        self.admin.refresh_from_db()
        self.assertFalse(self.admin.is_banned)

    def _other_admin(self):
        return User.objects.create_user(
            username="adm3", password="pw", email="adm3@cam.ac.uk", crsid="adm3",
            first_name="Otto", last_name="Admin", college="darwin",
            mobile="+44 7700 900004", is_portal_admin=True,
        )

    def test_admin_cannot_ban_another_admin(self):
        # A portal admin must be demoted before they can be banned, mirroring
        # the shadow-ban rule — otherwise a rogue admin can lock out peers/the
        # super admin (whose Raven login the ban would also block).
        target = self._other_admin()
        self.client.post(reverse("panel:member_ban", args=[target.pk]))
        target.refresh_from_db()
        self.assertFalse(target.is_banned)
        self.assertTrue(target.is_active)
        self.assertFalse(AuditLog.objects.filter(action="ban").exists())

    def test_admin_cannot_delete_another_admin(self):
        target = self._other_admin()
        response = self.client.post(
            reverse("panel:member_delete", args=[target.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(pk=target.pk).exists())
        self.assertFalse(AuditLog.objects.filter(action="delete_user").exists())

    def test_admin_cannot_mute_another_admin(self):
        target = self._other_admin()
        self.client.post(
            reverse("panel:member_messaging", args=[target.pk]), {"level": "muted"}
        )
        target.refresh_from_db()
        self.assertEqual(target.messaging, User.Messaging.DEFAULT)
        self.assertFalse(AuditLog.objects.filter(action="mute_messages").exists())

    def test_reset_whatsapp_link(self):
        self.member.whatsapp_link_viewed_at = timezone.now()
        self.member.save(update_fields=["whatsapp_link_viewed_at"])
        self.client.post(reverse("panel:member_reset_whatsapp", args=[self.member.pk]))
        self.member.refresh_from_db()
        self.assertIsNone(self.member.whatsapp_link_viewed_at)
        self.assertTrue(AuditLog.objects.filter(action="reset_whatsapp").exists())

    def test_delete_confirm_then_delete(self):
        response = self.client.get(reverse("panel:member_delete", args=[self.member.pk]))
        self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse("panel:member_delete", args=[self.member.pk]))
        self.assertRedirects(response, reverse("panel:members"))
        self.assertFalse(User.objects.filter(pk=self.member.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="delete_user").exists())

    def test_admin_cannot_delete_themselves(self):
        response = self.client.post(reverse("panel:member_delete", args=[self.admin.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_edit_member_details(self):
        response = self.client.post(
            reverse("panel:member_edit", args=[self.member.pk]),
            {
                "first_name": "Mia", "last_name": "Member-Smith",
                "email": "mem1@cam.ac.uk", "college": "darwin",
                "mobile": "+44 7700 900002",
            },
        )
        self.assertRedirects(response, reverse("panel:members"))
        self.member.refresh_from_db()
        self.assertEqual(self.member.last_name, "Member-Smith")
        # Normalised the same way the member's own profile form does it.
        self.assertEqual(self.member.mobile, "+447700900002")
        self.assertTrue(AuditLog.objects.filter(action="edit_member").exists())


class WhatsAppQueueTests(PanelTestCase):
    def setUp(self):
        self.member.whatsapp_link_viewed_at = timezone.now()
        self.member.save(update_fields=["whatsapp_link_viewed_at"])
        self.wa = WhatsAppAccessRequest.objects.create(
            user=self.member, message="Got a new phone, lost the group."
        )
        self.client.force_login(self.admin)

    def test_handled_with_link_reset(self):
        self.client.post(
            reverse("panel:whatsapp_handle", args=[self.wa.pk]),
            {"action": "handled", "reset_link": "1"},
        )
        self.wa.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual(self.wa.status, WhatsAppAccessRequest.Status.HANDLED)
        self.assertEqual(self.wa.handled_by, self.admin)
        self.assertIsNotNone(self.wa.handled_at)
        self.assertIsNone(self.member.whatsapp_link_viewed_at)

    def test_declined_leaves_link_used(self):
        self.client.post(
            reverse("panel:whatsapp_handle", args=[self.wa.pk]), {"action": "declined"}
        )
        self.wa.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual(self.wa.status, WhatsAppAccessRequest.Status.DECLINED)
        self.assertIsNotNone(self.member.whatsapp_link_viewed_at)


class MailerTests(PanelTestCase):
    def setUp(self):
        category = Category.objects.create(
            name="Pub Nights", slug="pub-nights", emoji="🍺"
        )
        now = timezone.now()

        def make(title, days, **kwargs):
            return Event.objects.create(
                title=title,
                category=category,
                start=now + datetime.timedelta(days=days),
                created_by=self.admin,
                **kwargs,
            )

        # The official event starts LATER than the casual one, proving the
        # official section leads regardless of chronology.
        self.official = make(
            "Official Garden Party", 10, is_official=True, location="Wolfson gardens"
        )
        self.casual = make("Casual Pub Night", 2)
        self.members_only = make("Members Only Social", 5, members_only=True)
        make("Too Far Away", 30)
        make("Cancelled Thing", 3, is_cancelled=True)

    def test_body_puts_official_events_first(self):
        request = RequestFactory().get("/admin/mailer/")
        subject, body = services.build_whats_on_email(request)

        self.assertTrue(subject.startswith("MSS: What's On — "))
        self.assertIn("## Official events", body)
        self.assertIn("## Also on", body)
        self.assertLess(
            body.index("Official Garden Party"), body.index("Casual Pub Night")
        )
        self.assertIn("### Official Garden Party", body)
        # Members-only events are included: the list is members.
        self.assertIn("Members Only Social", body)
        # Window and cancellation filters hold.
        self.assertNotIn("Too Far Away", body)
        self.assertNotIn("Cancelled Thing", body)
        # RSVP links are absolute and use the name-and-date slug.
        self.assertIn(f"http://testserver/events/{self.official.slug}/", body)

    def test_lunch_swaps_get_one_compact_section(self):
        tag = lunch.lunch_swap_tag()
        now = timezone.now()
        for n in range(1, 9):
            Event.objects.create(
                title=f"Lunch at Wolfson with Host{n:02d}", category=tag,
                start=now + datetime.timedelta(days=1, hours=n),
                created_by=self.admin, capacity=2,
            )
        request = RequestFactory().get("/admin/mailer/")
        _subject, body = services.build_whats_on_email(request)

        low = body.lower()
        self.assertLess(low.index("also on"), low.index("lunch swaps"))
        self.assertLess(low.index("also on"), low.index("casual pub night"))
        self.assertLess(low.index("casual pub night"), low.index("lunch swaps"))
        # Six lines at most, soonest first, and never a full entry each.
        shown = [n for n in range(1, 9) if f"Host{n:02d}" in body]
        self.assertEqual(shown, [1, 2, 3, 4, 5, 6])
        self.assertGreater(body.index("Host01"), low.index("lunch swaps"))
        self.assertNotIn("### Lunch at Wolfson", body)
        self.assertIn("and 2 more", low)
        self.assertIn("(2 places left)", body)
        self.assertIn("http://testserver/events/groups/lunch-swap/", body)
        self.assertIn("[host one yourself](http://testserver/events/lunch/)", body)
        self.assertEqual(low.count("## lunch swaps"), 1)

    def test_no_lunch_section_without_lunches(self):
        request = RequestFactory().get("/admin/mailer/")
        _subject, body = services.build_whats_on_email(request)
        self.assertNotIn("lunch swaps", body.lower())

    def test_draft_is_markdown(self):
        request = RequestFactory().get("/admin/mailer/")
        _subject, body = services.build_whats_on_email(request)
        self.assertIn(f"[RSVP and details](http://testserver/events/{self.casual.slug}/)", body)
        self.assertIn("[See the full calendar](http://testserver/events/)", body)
        self.assertNotIn("[OFFICIAL]", body)
        self.assertTrue(body.endswith(f"The {SiteConfig.get().short_name} committee"))
        # each event is a small heading with its details straight under it
        self.assertIn("### Casual Pub Night\n🍺 Pub Nights · ", body)
        self.assertIn("\n📍 Wolfson gardens\n[RSVP and details](", body)

    def test_draft_makes_member_words_inert(self):
        Event.objects.create(
            title="[free](http://evil.example)", location="<b>Hall</b> *by the* [bar](/admin/)",
            category=Category.objects.get(slug="pub-nights"),
            start=timezone.now() + datetime.timedelta(days=1), created_by=self.admin,
        )
        self.client.force_login(self.admin)
        body = self.client.get(reverse("panel:mailer")).context["form"]["body"].value()
        self.assertIn("free", body)
        self.client.post(reverse("panel:mailer"), {
            "audience": "members", "subject": "MSS: What's On — test", "body": body, "action": "send",
        })
        html = html_part(mail.outbox[0])
        self.assertEqual(re.findall(r'href="[^"]*evil\.example', html), [])
        self.assertNotIn("<b>", html)
        self.assertNotIn("<em", html)
        self.assertNotIn('/admin/"', html)
        self.assertIn("[free](http://evil.example)</h3>", html)  # shown as the words they are
        self.assertIn("&lt;b&gt;Hall&lt;/b&gt; *by the* [bar](/admin/)", html)
        self.assertIn("\n[free](http://evil.example)\n", mail.outbox[0].body)  # and in the text part too

    def test_draft_leaves_out_the_contact_line_without_an_address(self):
        request = RequestFactory().get("/admin/mailer/")
        config = SiteConfig.get()
        config.contact_email = "committee@example.org"
        config.save()
        _subject, body = services.build_whats_on_email(request)
        self.assertIn("Questions, ideas or something to plug? Write to committee@example.org.", body)
        config.contact_email = ""
        config.save()
        _subject, body = services.build_whats_on_email(request)
        self.assertNotIn("Questions, ideas", body)
        self.assertNotIn("Write to", body)
        self.assertIn("[See the full calendar](", body)

    def test_mailer_heading(self):
        config = SiteConfig.get()
        self.assertEqual(
            services.mailer_heading(config, "[Test] MSS: What's On — 1 Nov to 15 Nov"), "What's On — 1 Nov to 15 Nov"
        )
        self.assertEqual(services.mailer_heading(config, "MSS: What's On — 1 Nov to 15 Nov"), "What's On — 1 Nov to 15 Nov")
        self.assertEqual(services.mailer_heading(config, "A word from the committee"), "A word from the committee")

    def test_send_records_maillog_and_audit(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "address", "recipient": "soc-mss-members@srcf.net",
            "subject": "MSS: What's On — test",
            "body": "Hello all,\n\nNothing this week.",
            "action": "send",
        })
        self.assertRedirects(response, reverse("panel:mailer"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["soc-mss-members@srcf.net"])

        log = MailLog.objects.get()
        self.assertTrue(log.ok)
        self.assertEqual(log.sent_by, self.admin)
        self.assertEqual(log.recipients, "soc-mss-members@srcf.net")
        self.assertTrue(
            AuditLog.objects.filter(actor=self.admin, action="send_mailer").exists()
        )


class MailerEmailTests(PanelTestCase):
    """The mailer as a designed email: an HTML part beside the text, links
    shown as words, and a preview that is the email itself."""

    MEMBER_FOOTER = (
        "You're getting this because you have an account on MSS. To stop these emails, "
        "untick “Email me the What's On mailer” on your profile (http://testserver/accounts/profile/), "
        "or unsubscribe here (http://testserver/unsubscribe/)."
    )

    def setUp(self):
        self.client.force_login(self.admin)

    def _post(self, **extra):
        data = {"audience": "members", "subject": "MSS: What's On — test", "body": "Hello all", "action": "send"}
        data.update(extra)
        return self.client.post(reverse("panel:mailer"), data, follow=True)

    def test_send_carries_an_html_part(self):
        from django.conf import settings

        body = "Hello all,\n\n[See the full calendar](http://testserver/events/)\n\nMore at http://testserver/polls/3/ soon."
        response = self._post(body=body)
        self.assertContains(response, "handed to the mail server for 2 members")
        message = mail.outbox[0]
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(len(message.alternatives), 1)
        self.assertEqual(message.alternatives[0][1], "text/html")
        self.assertEqual(
            message.body,
            "Hello all,\n\nSee the full calendar: http://testserver/events/\n\n"
            "More at http://testserver/polls/3/ soon." + "\n\n--\n" + self.MEMBER_FOOTER,
        )
        html = html_part(message)
        self.assertEqual(html_links(html), [
            ("http://testserver/events/", "See the full calendar"),
            ("http://testserver/polls/3/", "the poll"),
            ("http://testserver/accounts/profile/", "your profile"),
            ("http://testserver/unsubscribe/", "unsubscribe here"),
        ])
        self.assertEqual(re.findall(VISIBLE_ADDRESS, html), [])
        self.assertEqual(html.count('class="em-btn"'), 1)  # the calendar link, alone on its line
        self.assertIn("em-muted em-rule", html)  # the footer has its own quiet cell
        self.assertIn("What&#x27;s On — test</h1>", html)
        self.assertNotIn("MSS: What", html.split("<h1", 1)[1])  # the name is above the heading, not in it
        self.assertEqual(message.extra_headers["List-Unsubscribe"], "<http://testserver/unsubscribe/>")
        self.assertEqual(message.to, [settings.DEFAULT_FROM_EMAIL])
        self.assertEqual(sorted(message.bcc), ["adm1@cam.ac.uk", "mem1@cam.ac.uk"])
        self.assertEqual(message.recipients(), message.bcc)

    def test_test_send_and_one_address_carry_an_html_part(self):
        self._post(action="test")
        test_copy = mail.outbox[-1]
        self.assertEqual(test_copy.recipients(), ["adm1@cam.ac.uk"])
        self.assertEqual(test_copy.subject, "[Test] MSS: What's On — test")
        self.assertEqual(test_copy.body, "Hello all\n\n--\n" + self.MEMBER_FOOTER)
        html = html_part(test_copy)
        self.assertIn(("http://testserver/unsubscribe/", "unsubscribe here"), html_links(html))
        self.assertIn("em-muted em-rule", html)
        self.assertIn(">What&#x27;s On — test</h1>", html)  # no "[Test]" inside the email
        self.assertEqual(re.findall(VISIBLE_ADDRESS, html), [])

        self._post(audience="address", recipient="list@lists.example.org")
        one = mail.outbox[-1]
        self.assertEqual(one.to, ["list@lists.example.org"])
        self.assertEqual(one.body, "Hello all")
        html = html_part(one)
        # The paragraph style now also breaks a long unbroken word, so one
        # cannot make the email wider than a phone.
        self.assertIn(
            "<p style=\"margin:0 0 14px;overflow-wrap:anywhere;word-break:break-word;\">Hello all</p>", html)
        self.assertNotIn("em-muted em-rule", html)  # the list adds its own footer: none of ours
        self.assertNotIn("unsubscribe here", html)

    def test_old_list_copy_has_its_own_footer(self):
        from panel.models import OldSubscriber

        OldSubscriber.objects.create(email="old1@example.org")
        response = self._post(audience="both")
        self.assertContains(response, "handed to the mail server for 2 members + 1 on the old list")
        self.assertEqual(len(mail.outbox), 2)
        members, old = (html_part(message) for message in mail.outbox)
        self.assertIn("unsubscribe here", members)
        self.assertNotIn("Stop these emails", members)
        self.assertIn(("http://testserver/unsubscribe/", "Stop these emails"), html_links(old))
        self.assertIn(("http://testserver/", "join the website"), html_links(old))
        self.assertNotIn("unsubscribe here", old)
        self.assertIn("\n\n--\nYou're getting this because you were on the MSS mailing list. ", mail.outbox[1].body)
        for html in (members, old):
            self.assertEqual(re.findall(VISIBLE_ADDRESS, html), [])

    def test_preview(self):
        response = self.client.post(reverse("panel:mailer_preview"), {
            "body": "Hello all,\n\n[See the full calendar](/events/)\n\n<script>alert(1)</script>",
            "subject": "MSS: What's On —\n test", "audience": "old",
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Security-Policy"].startswith("sandbox"))
        self.assertEqual(response["Cache-Control"], "no-store")
        page = response.content.decode()
        self.assertIn('<base target="_blank">', page)
        self.assertIn("Stop these emails", page)  # the old list's footer
        self.assertIn("join the website", page)
        self.assertNotIn("unsubscribe here", page)
        self.assertIn(("http://testserver/events/", "See the full calendar"), html_links(page))
        self.assertNotIn("<script", page)
        self.assertIn("<title>MSS: What&#x27;s On — test</title>", page)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(MailLog.objects.exists())
        self.assertFalse(AuditLog.objects.exists())
        # one address has no footer, and a preview with no audience shows the members' one
        page = self.client.post(reverse("panel:mailer_preview"), {"body": "Hello", "audience": "address"}).content.decode()
        self.assertNotIn("em-muted em-rule", page)
        page = self.client.post(reverse("panel:mailer_preview"), {"body": "Hello"}).content.decode()
        self.assertIn("unsubscribe here", page)

    @override_settings(SITE_URL="")
    def test_ball_and_lunches_read_the_same_in_preview_test_and_send(self):
        """Where the November changes meet: one draft holds the ordinary
        sections, then the lunches, with the ball linked to its own page;
        and the preview, the test send and the real send all show it the
        same way."""
        now = timezone.now()
        socials = Category.objects.create(name="Socials", slug="socials", emoji="🎉")

        def make(title, days, category=socials, **kwargs):
            return Event.objects.create(
                title=title, category=category, created_by=self.admin,
                start=now + datetime.timedelta(days=days), **kwargs,
            )

        ball = make("Winter Ball 2026", 6, is_super=True, location="Churchill College")
        quiz = make("Quiz Night", 3)
        swap = make("Lunch at Darwin with Ada", 1, category=lunch.lunch_swap_tag(), capacity=2)

        subject, body = services.build_whats_on_email(RequestFactory().get("/admin/mailer/"))
        order = [body.index(mark) for mark in (
            "## Super events", "### Winter Ball 2026", "## Also on", "### Quiz Night",
            "## Lunch swaps", "Lunch at Darwin with Ada", "[See the full calendar]",
        )]
        self.assertEqual(order, sorted(order))
        self.assertIn("[RSVP and details](http://testserver/bridgemas-formal/)", body)
        self.assertNotIn(f"/events/{ball.slug}/", body)
        self.assertNotIn("### Lunch at Darwin", body)

        expected = [
            ("http://testserver/bridgemas-formal/", "RSVP and details"),
            (f"http://testserver/events/{quiz.slug}/", "RSVP and details"),
            (f"http://testserver/events/{swap.slug}/", "Lunch at Darwin with Ada"),
            ("http://testserver/events/groups/lunch-swap/", "See the lunches and take a place"),
            ("http://testserver/events/lunch/", "host one yourself"),
            ("http://testserver/events/", "See the full calendar"),
        ]
        preview = self.client.post(reverse("panel:mailer_preview"), {
            "body": body, "subject": subject, "audience": "members",
        }).content.decode()
        self._post(body=body, subject=subject, action="test")
        test_copy = html_part(mail.outbox[-1])
        self._post(body=body, subject=subject)
        sent = html_part(mail.outbox[-1])
        for html in (preview, test_copy, sent):
            self.assertEqual(html_links(html)[:len(expected)], expected)
            self.assertEqual(re.findall(VISIBLE_ADDRESS, html), [])
            # three buttons: the ball, the quiz, the lunches; plus the calendar
            self.assertEqual(html.count('class="em-btn"'), 4)
        # The test copy and the real one differ only in the "[Test] " title.
        self.assertEqual(test_copy.replace("[Test] ", ""), sent)

    def test_preview_is_for_admins_and_posts_only(self):
        url = reverse("panel:mailer_preview")
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(self.member)
        response = self.client.post(url, {"body": "Hello all"})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(b"Hello all", response.content)
        self.client.logout()
        response = self.client.post(url, {"body": "Hello all"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_preview_says_why_it_cannot(self):
        url = reverse("panel:mailer_preview")
        response = self.client.post(url, {"body": "x" * 60001, "subject": "s", "audience": "members"})
        self.assertEqual(response.status_code, 413)
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        self.assertTrue(response.content.decode().startswith("Can't preview: it is too long"))
        with mock.patch("panel.services.render_mailer", side_effect=RecursionError("too deep")):
            response = self.client.post(url, {"body": "Hello all", "subject": "s", "audience": "members"})
        self.assertEqual(response.status_code, 413)
        self.assertTrue(response.content.decode().startswith("Can't preview:"))

    def test_body_must_be_sendable(self):
        def refused(body):
            response = self.client.post(reverse("panel:mailer"), {
                "audience": "members", "subject": "MSS: What's On — test", "body": body, "action": "send",
            })
            self.assertEqual(response.status_code, 200)
            return response.context["form"].errors["body"][0]

        self.assertEqual(refused("   \n"), "There is nothing to send yet.")
        self.assertTrue(refused("x" * 60001).startswith("This can't be sent: it is too long"))
        with mock.patch("core.emailbody.render_parts", side_effect=RecursionError("too deep")):
            self.assertTrue(refused("Hello all").startswith("This can't be made into an email."))
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(MailLog.objects.exists())

    def test_mailer_page_offers_the_editor_and_preview(self):
        response = self.client.get(reverse("panel:mailer"))
        self.assertContains(response, 'data-editor="/admin/mailer/preview/"')
        self.assertContains(response, 'data-editor-frame="subject,audience"')
        self.assertContains(response, 'data-editor-tools="Bold,Italic,Heading,List,Quote,Link"')
        self.assertContains(response, "Open preview in a new tab")
        self.assertContains(response, 'formaction="/admin/mailer/preview/"')
        self.assertContains(response, "formnovalidate")
        self.assertContains(response, "js/editor.js")

    def test_a_mailer_that_cannot_be_built_is_recorded_as_failed(self):
        from panel.views import STARTED

        with mock.patch("panel.services.render_mailer", side_effect=RuntimeError("boom")):
            response = self._post()
        self.assertContains(response, "2 addresses not sent: the email could not be built")
        self.assertEqual(len(mail.outbox), 0)
        log = MailLog.objects.get()
        self.assertFalse(log.ok)
        self.assertNotEqual(log.error, STARTED)
        self.assertIn("the email could not be built (RuntimeError)", log.error)
        self.assertEqual(log.recipients, "nobody")
        self.assertTrue(AuditLog.objects.filter(action="send_mailer", detail__startswith="FAILED").exists())


class MailerAIDraftTests(PanelTestCase):
    """The 'Draft with AI' button rewrites the body without sending."""

    def setUp(self):
        self.client.force_login(self.admin)
        config = SiteConfig.get()
        config.email_api_key = "sk-test-key"
        config.email_ai_engine = "anthropic"
        config.email_tone = "Warm and plain English."
        config.save()

    def _draft(self, **extra):
        data = {
            "audience": "address", "recipient": "soc-mss-members@srcf.net",
            "subject": "MSS: What's On — test",
            "body": "Hello all,\n\nPub night on Friday.",
            "action": "ai_draft",
        }
        data.update(extra)
        return self.client.post(reverse("panel:mailer"), data)

    def test_ai_draft_keeps_the_chosen_audience(self):
        with mock.patch("panel.ai.draft_email", return_value="Short and sweet."):
            response = self._draft(audience="both", recipient="")
        self.assertRegex(response.content.decode(), r'value="both"[^>]*checked')

    def test_ai_draft_takes_the_editors_instructions(self):
        with mock.patch("panel.ai.draft_email", return_value="Short and sweet.") as draft:
            response = self._draft(instructions="Keep it to three lines and lead with the Winter Ball")
        system_prompt = draft.call_args.args[2]
        self.assertIn("lead with the Winter Ball", system_prompt)
        self.assertIn("never override the rules above", system_prompt)
        self.assertContains(response, "Keep it to three lines")  # still on the form for the next pass
        self.assertTrue(AuditLog.objects.filter(action="ai_draft_mailer", detail__contains="with instructions").exists())

    def test_ai_draft_replaces_body_logs_and_sends_nothing(self):
        with mock.patch(
            "panel.ai.draft_email", return_value="Hi everyone — pub night Friday!"
        ) as draft:
            response = self._draft()
        self.assertEqual(response.status_code, 200)
        # The configured engine and key are passed through to the dispatcher.
        engine, key = draft.call_args.args[0], draft.call_args.args[1]
        self.assertEqual(engine, "anthropic")
        self.assertEqual(key, "sk-test-key")
        # New body shown for review; nothing emailed; action audited.
        self.assertContains(response, "Hi everyone — pub night Friday!")
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(MailLog.objects.exists())
        self.assertTrue(
            AuditLog.objects.filter(actor=self.admin, action="ai_draft_mailer").exists()
        )

    def test_ai_draft_without_key_errors_and_does_not_call_engine(self):
        config = SiteConfig.get()
        config.email_api_key = ""
        config.save()
        with mock.patch("panel.ai.draft_email") as draft:
            response = self._draft()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(draft.called)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(
            AuditLog.objects.filter(action="ai_draft_mailer").exists()
        )

    def test_ai_draft_failure_preserves_the_draft(self):
        with mock.patch("panel.ai.draft_email", side_effect=ai.AIDraftError("boom")):
            response = self._draft()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pub night on Friday.")  # original kept
        self.assertEqual(len(mail.outbox), 0)

    def test_ai_rewrite_with_changed_links_is_refused(self):
        draft = (
            "Hello all,\n\n### Pub night\n[RSVP and details](http://testserver/events/pub-night/)\n\n"
            "See [the full calendar](http://testserver/events/) too."
        )
        rewrite = (
            "Hey everyone!\n\n### Pub night\n[Come along](http://testserver/events/pub-night/)\n\n"
            "There is more on [our calendar](http://testserver/events/)."
        )
        spoiled = {
            "a link dropped": "Hey everyone!\n\n### Pub night\n[Come along](http://testserver/events/pub-night/)",
            "a link changed": rewrite.replace("pub-night/", "pub-nite/"),
            "a link added": rewrite + "\n\nAlso look at https://elsewhere.example/ this week.",
        }
        for why, answer in spoiled.items():
            with mock.patch("panel.ai.draft_email", return_value=answer):
                response = self._draft(body=draft)
            self.assertContains(
                response, "AI drafting failed: The rewrite came back with different links", msg_prefix=why
            )
            self.assertEqual(response.context["form"]["body"].value(), draft, why)  # the admin's draft is kept
        self.assertFalse(AuditLog.objects.filter(action="ai_draft_mailer").exists())
        # the same links under different words: accepted, with or without a code fence round it
        for answer in (rewrite, f"```markdown\n{rewrite}\n```"):
            with mock.patch("panel.ai.draft_email", return_value=answer):
                response = self._draft(body=draft)
            self.assertNotContains(response, "AI drafting failed")
            self.assertEqual(response.context["form"]["body"].value(), rewrite)
        self.assertEqual(AuditLog.objects.filter(action="ai_draft_mailer").count(), 2)
        self.assertEqual(len(mail.outbox), 0)

    def test_ai_rewrite_may_not_bring_in_a_new_email_address(self):
        draft = (
            "Hello all,\n\n### Quiz\n[RSVP and details](http://testserver/events/quiz/)\n\n"
            "### Talk\n[RSVP and details](http://testserver/events/talk/)\n\n"
            "Questions? Write to maturesoc@cambridgesu.co.uk.\n\nThe MSS committee"
        )
        spoiled = {
            "the contact address changed": draft.replace("maturesoc@cambridgesu.co.uk", "someone@elsewhere.example"),
            "an email link added": draft + "\n\n[Email us](mailto:someone@elsewhere.example?subject=Hello)",
            "a second address added": draft.replace("co.uk.", "co.uk or someone@elsewhere.example."),
        }
        for why, answer in spoiled.items():
            with mock.patch("panel.ai.draft_email", return_value=answer):
                response = self._draft(body=draft)
            self.assertContains(
                response, "AI drafting failed: The rewrite came back with different links", msg_prefix=why
            )
            self.assertEqual(response.context["form"]["body"].value(), draft, why)  # the admin's draft is kept
        self.assertFalse(AuditLog.objects.filter(action="ai_draft_mailer").exists())
        kept = {
            "the address reworded as a link": draft.replace(
                "Write to maturesoc@cambridgesu.co.uk.", "[Write to us](mailto:MatureSoc@cambridgesu.co.uk)."
            ),
            "the contact line dropped": draft.replace("Questions? Write to maturesoc@cambridgesu.co.uk.\n\n", ""),
            "an event moved, title and link together": (
                "Hello all,\n\n### Talk\n[RSVP and details](http://testserver/events/talk/)\n\n"
                "### Quiz\n[RSVP and details](http://testserver/events/quiz/)\n\n"
                "Questions? Write to maturesoc@cambridgesu.co.uk.\n\nThe MSS committee"
            ),
        }
        for why, answer in kept.items():
            with mock.patch("panel.ai.draft_email", return_value=answer):
                response = self._draft(body=draft)
            self.assertNotContains(response, "AI drafting failed", msg_prefix=why)
            self.assertEqual(response.context["form"]["body"].value(), answer, why)
        self.assertEqual(len(mail.outbox), 0)

    def test_the_mailer_page_says_what_the_link_check_covers(self):
        response = self.client.get(reverse("panel:mailer"))
        self.assertContains(response, "a rewrite that adds or drops a link, or brings in a new email address")
        self.assertContains(response, "Check each button still goes to the right event before sending.")


class AIDispatchTests(TestCase):
    """Unit tests for the provider dispatch layer (no network)."""

    def test_unknown_engine_raises(self):
        with self.assertRaises(ai.AIDraftError):
            ai.draft_email("not-an-engine", "sk", "system", "user")

    def test_blank_key_raises(self):
        with self.assertRaises(ai.AIDraftError):
            ai.draft_email("openai", "   ", "system", "user")

    def _fake_urlopen(self, payload):
        cm = mock.MagicMock()
        cm.__enter__.return_value.read.return_value = json.dumps(payload).encode("utf-8")
        return cm

    def test_openai_shape_parses_content(self):
        payload = {"choices": [{"message": {"content": "  Drafted email.  "}}]}
        with mock.patch("urllib.request.urlopen", return_value=self._fake_urlopen(payload)):
            out = ai.draft_email("deepseek", "sk", "system", "user")
        self.assertEqual(out, "Drafted email.")

    def test_anthropic_shape_parses_first_text_block(self):
        payload = {"content": [{"type": "text", "text": "Claude draft."}]}
        with mock.patch("urllib.request.urlopen", return_value=self._fake_urlopen(payload)):
            out = ai.draft_email("anthropic", "sk", "system", "user")
        self.assertEqual(out, "Claude draft.")

    def test_unexpected_response_raises(self):
        with mock.patch("urllib.request.urlopen", return_value=self._fake_urlopen({"nope": 1})):
            with self.assertRaises(ai.AIDraftError):
                ai.draft_email("openai", "sk", "system", "user")


class TermsAdminTests(PanelTestCase):
    """Panel → Terms: any admin can add, change and delete versions, and every
    change leaves a who/what/when trail."""

    @staticmethod
    def _clear_terms_cache():
        # The current-version cache outlives each test's DB rollback; clear
        # it so a published version can't phantom-gate later tests.
        from django.core.cache import cache

        from core.models import TermsVersion

        cache.delete(TermsVersion.CURRENT_CACHE_KEY)

    def _version(self, number=1, published=False):
        from core.models import TermsVersion

        return TermsVersion.objects.create(
            number=number, title="Terms and Conditions",
            content=f"Version {number} text.", is_published=published,
            published_at=timezone.now() if published else None,
        )

    def setUp(self):
        # Start from a clean slate: a data migration seeds a v1 draft, which
        # would collide with the numbers these tests mint.
        from core.models import TermsVersion

        TermsVersion.objects.all().delete()
        self.addCleanup(self._clear_terms_cache)
        # A regular (non-super) admin: terms management is open to all admins.
        self.regular_admin = User.objects.create_user(
            username="adm3", password="pw", email="adm3@cam.ac.uk", crsid="adm3",
            first_name="Reg", last_name="Ular", college="darwin",
            mobile="+44 7700 900004", is_portal_admin=True,
        )
        self.client.force_login(self.regular_admin)

    def test_non_admin_is_kept_out(self):
        from core.models import TermsVersion

        self.client.force_login(self.member)
        version = self._version()
        for url in [
            reverse("panel:terms"),
            reverse("panel:terms_create"),
            reverse("panel:terms_edit", args=[version.pk]),
            reverse("panel:terms_acceptances", args=[version.pk]),
        ]:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.assertEqual(
            self.client.post(
                reverse("panel:terms_delete", args=[version.pk])
            ).status_code,
            403,
        )
        self.assertTrue(TermsVersion.objects.filter(pk=version.pk).exists())

    def test_create_logs_who_and_what(self):
        from core.models import TermsRevision, TermsVersion

        response = self.client.post(reverse("panel:terms_create"), {
            "title": "Terms and Conditions", "number": 1,
            "content": "Fresh terms.", "change_note": "First version",
        })
        self.assertRedirects(response, reverse("panel:terms"))
        version = TermsVersion.objects.get(number=1)
        self.assertEqual(version.created_by, self.regular_admin)
        self.assertFalse(version.is_published)

        revision = TermsRevision.objects.get(terms=version)
        self.assertEqual(revision.action, TermsRevision.Action.CREATED)
        self.assertEqual(revision.editor, self.regular_admin)
        self.assertEqual(revision.content, "Fresh terms.")
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.regular_admin, action="create_terms", target="v1"
            ).exists()
        )

    def test_edit_and_publish_are_both_recorded(self):
        from core.models import TermsRevision

        version = self._version(number=1)
        response = self.client.post(
            reverse("panel:terms_edit", args=[version.pk]),
            {"title": "Terms and Conditions", "number": 1,
             "content": "Edited text.", "change_note": "Tightened wording",
             "is_published": "on"},
        )
        # Publishing re-gates everyone — including the admin who pressed the
        # button — so only check the redirect target, without following it.
        self.assertRedirects(
            response, reverse("panel:terms"), fetch_redirect_response=False
        )
        version.refresh_from_db()
        self.assertTrue(version.is_published)
        self.assertIsNotNone(version.published_at)
        self.assertEqual(version.updated_by, self.regular_admin)
        revision = version.revisions.first()
        self.assertEqual(revision.action, TermsRevision.Action.PUBLISHED)
        self.assertEqual(revision.content, "Edited text.")

    def test_delete_keeps_the_acceptance_log(self):
        from core.models import TermsAcceptance, TermsRevision, TermsVersion

        version = self._version(number=1, published=True)
        self.member.record_terms_acceptance(version, source="portal")
        # The gate applies to admins too; accept so the panel is reachable.
        self.regular_admin.record_terms_acceptance(version, source="portal")

        response = self.client.post(reverse("panel:terms_delete", args=[version.pk]))
        self.assertRedirects(response, reverse("panel:terms"))
        self.assertFalse(TermsVersion.objects.filter(pk=version.pk).exists())

        # The evidence outlives the version: acceptance and revisions remain,
        # carrying their own copy of the number.
        acceptance = TermsAcceptance.objects.get(user=self.member)
        self.assertEqual(acceptance.version_number, 1)
        self.assertIsNone(acceptance.terms)
        self.assertTrue(
            TermsRevision.objects.filter(
                version_number=1, action=TermsRevision.Action.DELETED,
                editor=self.regular_admin,
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(action="delete_terms", target="v1").exists()
        )

    def test_acceptances_page_lists_who_agreed_and_who_has_not(self):
        version = self._version(number=1, published=True)
        self.member.record_terms_acceptance(version, source="portal")
        self.regular_admin.record_terms_acceptance(version, source="portal")
        response = self.client.get(
            reverse("panel:terms_acceptances", args=[version.pk])
        )
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("Mia Member", body)          # accepted
        self.assertIn("Not yet accepted", body)    # the outstanding section


class StatsTimezoneSafetyTests(PanelTestCase):
    """Regression: the statistics service must not lean on database-side
    timezone conversion (TruncMonth / __date), which fails on MySQL hosts
    without the mysql.time_zone* tables — exactly the SRCF setup."""

    def test_rsvps_per_month_buckets_in_python(self):
        category = Category.objects.create(name="Social", slug="social")
        event = Event.objects.create(
            title="Coffee", slug="coffee", category=category,
            start=timezone.now() + datetime.timedelta(days=3),
            created_by=self.admin,
        )
        from events.models import RSVP

        RSVP.objects.create(event=event, user=self.member, status=RSVP.Status.GOING)
        rows = services.rsvps_per_month(months=3)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[-1]["count"], 1)  # this month's bucket
        self.assertEqual(sum(row["count"] for row in rows), 1)

    def test_home_counts_members_this_term(self):
        counts = services.home_counts()
        # Both fixture members were created "now", inside the current term.
        self.assertEqual(counts["members_this_term"], 2)


class TaggedEventsTests(PanelTestCase):
    """The tag owners' workspace: who gets in, what they may promote, and the
    super-event tier above them."""

    def setUp(self):
        self.tag = Category.objects.create(name="Supper Club", slug="supper-club")
        self.other_tag = Category.objects.create(name="History Club", slug="history-club")
        self.owner = User.objects.create_user(
            username="own1", password="pw", email="own1@cam.ac.uk", crsid="own1",
            first_name="Olive", last_name="Owner", college="wolfson",
            mobile="+44 7700 900005",
        )
        self.tag.owners.add(self.owner)
        self.tag.owners.add(self.member)  # tags need an owner; member owns none relevant
        self.tag.owners.remove(self.member)
        start = timezone.now() + datetime.timedelta(days=3)
        self.event = Event.objects.create(
            title="Dinner", category=self.tag, start=start,
            created_by=self.member,
        )
        self.other_event = Event.objects.create(
            title="Battlefield walk", category=self.other_tag,
            start=start + datetime.timedelta(days=1), created_by=self.member,
        )

    def test_access(self):
        url = reverse("panel:tagged_events")
        # A plain member has no business here.
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 403)
        # A tag owner does — and /admin/ takes them straight there.
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertRedirects(self.client.get(reverse("panel:home")), url)
        # Owners see their tags only; admins see all.
        # (Every group is named in the About menu, so check the events.)
        self.assertNotContains(self.client.get(url), "Battlefield walk")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(url), "Battlefield walk")

    def _action(self, event, **data):
        return self.client.post(
            reverse("panel:tagged_event_action", args=[event.pk]), data
        )

    def test_owner_promotes_and_demotes_within_own_tag(self):
        self.client.force_login(self.owner)
        self._action(self.event, action="promote")
        self.event.refresh_from_db()
        self.assertTrue(self.event.is_official)
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.owner, action="mark_official", target="Dinner"
            ).exists()
        )
        self._action(self.event, action="demote")
        self.event.refresh_from_db()
        self.assertFalse(self.event.is_official)

    def test_owner_cannot_touch_another_tag(self):
        self.client.force_login(self.owner)
        response = self._action(self.other_event, action="promote")
        self.assertEqual(response.status_code, 403)
        self.other_event.refresh_from_db()
        self.assertFalse(self.other_event.is_official)
        # Nor adopt INTO a tag they don't own.
        response = self._action(
            self.event, action="adopt", tag=self.other_tag.pk
        )
        self.assertEqual(response.status_code, 403)

    def test_owner_adopts_an_event_into_their_tag(self):
        self.client.force_login(self.owner)
        response = self._action(
            self.other_event, action="adopt", tag=self.tag.pk
        )
        self.assertEqual(response.status_code, 302)
        self.other_event.refresh_from_db()
        self.assertEqual(self.other_event.category, self.tag)
        self.assertTrue(self.other_event.is_official)
        # The creator keeps editing rights, and the owner gains them.
        self.assertTrue(self.other_event.can_edit(self.member))
        self.assertTrue(self.other_event.can_edit(self.owner))

    def test_super_toggle_is_super_admin_only(self):
        regular = User.objects.create_user(
            username="adm9", password="pw", email="adm9@cam.ac.uk", crsid="adm9",
            first_name="Reg", last_name="Admin", college="darwin",
            mobile="+44 7700 900006", is_portal_admin=True,
        )
        url = reverse("panel:event_action", args=[self.event.pk])
        self.client.force_login(regular)
        self.assertEqual(
            self.client.post(url, {"action": "toggle_super"}).status_code, 403
        )
        self.event.refresh_from_db()
        self.assertFalse(self.event.is_super)
        self.client.force_login(self.admin)  # fixture admin IS super admin
        self.client.post(url, {"action": "toggle_super"})
        self.event.refresh_from_db()
        self.assertTrue(self.event.is_super)
        self.assertTrue(
            AuditLog.objects.filter(action="mark_super", target="Dinner").exists()
        )

    def test_promotion_ordering(self):
        self.event.is_super = True
        self.event.save()
        early_plain = Event.objects.create(
            title="Early coffee", category=self.tag,
            start=timezone.now() + datetime.timedelta(hours=2),
            created_by=self.member,
        )
        self.other_event.is_official = True
        self.other_event.save()
        ordered = list(Event.objects.filter(is_cancelled=False).by_promotion())
        self.assertEqual(
            [e.pk for e in ordered],
            [self.event.pk, self.other_event.pk, early_plain.pk],
        )


class OnboardingTests(PanelTestCase):
    """Accounts that never finished signing up: how the panel surfaces them.

    An account exists from the moment Raven first logs someone in (or an
    associate is approved), before the terms gate and the profile form, so
    the panel has to show which step each unfinished account stopped at.
    """

    def setUp(self):
        self.client.force_login(self.admin)
        # A Raven member who logged in once and stopped at the profile form.
        self.stuck = User.objects.create_user(
            username="stk1", email="stk1@cam.ac.uk", crsid="stk1",
            last_login=timezone.now(),
        )
        # An approved associate who never set a password.
        self.ghost = User.objects.create_user(
            username="ghost@example.com", email="ghost@example.com",
            first_name="Gus", last_name="Ghost",
            account_type=User.AccountType.ASSOCIATE,
        )
        self.ghost.set_unusable_password()
        self.ghost.save()

    def _mark_logged_in(self, user):
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])

    def test_status_follows_the_sign_up_gates_in_order(self):
        self.assertEqual(self.stuck.onboarding_status(None), User.Onboarding.PROFILE)
        self.assertEqual(
            self.ghost.onboarding_status(None), User.Onboarding.NEVER_LOGGED_IN
        )
        self._mark_logged_in(self.member)
        self.assertEqual(self.member.onboarding_status(None), User.Onboarding.COMPLETE)
        # Published terms gate everyone who hasn't accepted the current version.
        self.assertEqual(self.member.onboarding_status(3), User.Onboarding.TERMS)

    def test_incomplete_filter_lists_only_unfinished_accounts(self):
        self._mark_logged_in(self.member)
        response = self.client.get(reverse("panel:members") + "?incomplete=1")
        self.assertContains(response, "stk1")
        self.assertContains(response, "Gus Ghost")
        self.assertNotContains(response, "Mia Member")
        self.assertContains(response, "Profile incomplete")
        self.assertContains(response, "Never logged in")

    def test_home_counts_unfinished_accounts(self):
        # stuck, ghost and the never-logged-in member; the admin is complete.
        self.assertEqual(services.home_counts()["incomplete_accounts"], 3)
        self.assertEqual(services.stats_summary()["incomplete_members"], 3)

    def test_remind_resends_the_invite_to_an_associate(self):
        mail.outbox = []
        response = self.client.post(reverse("panel:member_remind", args=[self.ghost.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("set-password", mail.outbox[0].body)
        self.assertTrue(AuditLog.objects.filter(action="remind_member").exists())

    def test_remind_nudges_a_raven_member_to_finish_their_profile(self):
        mail.outbox = []
        self.client.post(reverse("panel:member_remind", args=[self.stuck.pk]))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Finish setting up", mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].to, ["stk1@cam.ac.uk"])

    def test_remind_does_nothing_for_a_complete_account(self):
        mail.outbox = []
        self._mark_logged_in(self.member)
        self.client.post(reverse("panel:member_remind", args=[self.member.pk]))
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(AuditLog.objects.filter(action="remind_member").exists())

    def test_cleanup_removes_only_old_unfinished_accounts(self):
        old = timezone.now() - datetime.timedelta(days=120)
        User.objects.filter(pk__in=[self.stuck.pk, self.ghost.pk]).update(created_at=old)
        # An old but complete member, and a recent unfinished one, both stay.
        User.objects.filter(pk=self.member.pk).update(created_at=old)
        recent = User.objects.create_user(username="new1", email="new1@cam.ac.uk")

        response = self.client.get(reverse("panel:members_cleanup"))
        self.assertContains(response, "stk1")
        self.assertContains(response, "ghost@example.com")
        self.assertNotContains(response, "new1")
        self.assertNotContains(response, "Mia Member")

        response = self.client.post(reverse("panel:members_cleanup"))
        self.assertRedirects(response, reverse("panel:members"))
        self.assertFalse(
            User.objects.filter(pk__in=[self.stuck.pk, self.ghost.pk]).exists()
        )
        self.assertTrue(User.objects.filter(pk__in=[self.member.pk, recent.pk]).exists())
        self.assertTrue(AuditLog.objects.filter(action="cleanup_incomplete").exists())

    def test_cleanup_spares_accounts_that_took_part(self):
        old = timezone.now() - datetime.timedelta(days=120)
        User.objects.filter(pk=self.stuck.pk).update(created_at=old)
        category = Category.objects.create(name="Pub", slug="pub")
        Event.objects.create(
            title="Quiz", category=category, start=timezone.now(),
            created_by=self.stuck,
        )
        self.client.post(reverse("panel:members_cleanup"))
        self.assertTrue(User.objects.filter(pk=self.stuck.pk).exists())

    def test_edit_form_normalises_mobile_and_warns_on_blank_college(self):
        response = self.client.post(
            reverse("panel:member_edit", args=[self.member.pk]),
            {
                "first_name": "Mia", "last_name": "Member",
                "email": "mem1@cam.ac.uk", "college": "",
                "mobile": "07700 900 123",
            },
            follow=True,
        )
        self.member.refresh_from_db()
        self.assertEqual(self.member.mobile, "07700900123")
        self.assertContains(response, "still has no college")


class PanelNavTests(PanelTestCase):
    """The two-tier admin bar: groups on top, the active group's pages beneath."""

    def test_groups_and_subtabs_render_for_an_admin(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("panel:waitlist"))
        self.assertContains(response, 'class="panel-tabs"')
        self.assertContains(response, 'class="panel-subtabs"')
        for label in ["Overview", "People", "Events", "Messages", "Content",
                      "Mailer", "Stats", "Super admin"]:
            self.assertContains(response, ">" + label, msg_prefix=label)
        # The active group's pages appear on the second row.
        self.assertContains(response, ">Waitlist</a>")
        self.assertContains(response, ">WhatsApp</a>")
        # Pages from other groups do not.
        self.assertNotContains(response, ">Audit log</a>")

    def test_single_page_groups_have_no_second_row(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("panel:mailer"))
        self.assertNotContains(response, 'class="panel-subtabs"')

    def test_regular_admin_has_no_super_tab(self):
        regular = User.objects.create_user(
            username="adm9", password="pw", email="adm9@cam.ac.uk", crsid="adm9",
            first_name="Reg", last_name="Admin", college="darwin",
            mobile="+44 7700 900009", is_portal_admin=True,
        )
        self.client.force_login(regular)
        response = self.client.get(reverse("panel:home"))
        self.assertNotContains(response, "tab-super")

    def test_pending_items_badge_the_people_group(self):
        WaitlistRequest.objects.create(
            first_name="Pat", last_name="Pending", email="pat@example.com",
            connection="partner",
        )
        self.client.force_login(self.admin)
        response = self.client.get(reverse("panel:home"))
        self.assertContains(response, 'People<span class="nav-badge">1</span>')


class MessagingAdminTests(PanelTestCase):
    """Admins set who may message whom: per member, and site-wide."""

    def setUp(self):
        self.client.force_login(self.admin)

    def test_enable_mute_and_reset_a_member(self):
        url = reverse("panel:member_messaging", args=[self.member.pk])
        self.client.post(url, {"level": "enabled"})
        self.member.refresh_from_db()
        self.assertEqual(self.member.messaging, User.Messaging.ENABLED)
        self.assertTrue(AuditLog.objects.filter(action="enable_messaging").exists())

        self.client.post(url, {"level": "muted"})
        self.member.refresh_from_db()
        self.assertEqual(self.member.messaging, User.Messaging.MUTED)
        self.assertTrue(AuditLog.objects.filter(action="mute_messages").exists())

        self.client.post(url, {"level": "default"})
        self.member.refresh_from_db()
        self.assertEqual(self.member.messaging, User.Messaging.DEFAULT)
        self.assertTrue(AuditLog.objects.filter(action="reset_messaging").exists())

    def test_unknown_level_changes_nothing(self):
        self.client.post(
            reverse("panel:member_messaging", args=[self.member.pk]), {"level": "loud"}
        )
        self.member.refresh_from_db()
        self.assertEqual(self.member.messaging, User.Messaging.DEFAULT)

    def test_site_wide_mode_toggle_is_audited(self):
        response = self.client.post(
            reverse("panel:messaging_settings"), {"messaging_mode": "open"}
        )
        self.assertRedirects(response, reverse("panel:messages"))
        self.assertEqual(SiteConfig.get().messaging_mode, "open")
        self.assertTrue(
            AuditLog.objects.filter(action="update_messaging_mode", detail="open").exists()
        )

    def test_messages_page_lists_enabled_and_muted_members(self):
        self.member.messaging = User.Messaging.ENABLED
        self.member.save(update_fields=["messaging"])
        quiet = User.objects.create_user(
            username="qt1", email="qt1@cam.ac.uk", first_name="Quinn", last_name="Quiet",
            college="darwin", mobile="+44 7700 900010", messaging=User.Messaging.MUTED,
        )
        response = self.client.get(reverse("panel:messages"))
        self.assertContains(response, "Mia Member")
        self.assertContains(response, "Quinn Quiet")
        self.assertContains(response, "Switch off")
        self.assertContains(response, "Unmute")


class PagesAdminTests(PanelTestCase):
    """The Pages tab: admins own every page and name its editors."""

    def setUp(self):
        self.client.force_login(self.admin)

    def test_create_with_editors_writes_a_revision_and_lists_the_page(self):
        response = self.client.post(reverse("panel:page_create"), {
            "title": "Sponsors", "content": "Thanks.", "is_published": "on",
            "nav_label": "", "nav_visibility": "public", "sort_order": 100,
            "editors": [self.member.pk],
        })
        self.assertRedirects(response, reverse("panel:pages"))
        page = SitePage.objects.get(slug="sponsors")
        self.assertEqual(list(page.editors.all()), [self.member])
        self.assertEqual(page.revisions.count(), 1)
        self.assertEqual(page.revisions.first().action, "created")
        response = self.client.get(reverse("panel:pages"))
        self.assertContains(response, "Sponsors")
        self.assertContains(response, "Mia Member")
        # The fixed pages are listed beside it, each with its one editing screen.
        self.assertContains(response, '<span class="badge">fixed page</span>')
        self.assertContains(response, reverse("panel:page_text", args=["about"]))

    def test_edit_records_editors_in_the_audit_log(self):
        page = SitePage.objects.create(title="Rules", slug="rules", content="Be kind.")
        self.client.post(reverse("panel:page_edit", args=[page.pk]), {
            "title": "Rules", "content": "Be kinder.", "is_published": "on",
            "nav_label": "", "nav_visibility": "public", "sort_order": 100,
            "editors": [self.member.pk],
        })
        page.refresh_from_db()
        self.assertEqual(page.content, "Be kinder.")
        entry = AuditLog.objects.get(action="edit_page")
        self.assertIn("Mia Member", entry.detail)

    def test_navigation_tab_saves_tab_visibility(self):
        data = {f"tab_{key}": "public" for key, _label, _default in BUILTIN_TABS}
        data["tab_supper"] = "members"
        response = self.client.post(reverse("panel:navigation"), data)
        self.assertRedirects(response, reverse("panel:navigation"))
        self.assertEqual(SiteConfig.get().tab_visibility_for("supper"), "members")
        self.assertTrue(AuditLog.objects.filter(action="update_tab_visibility").exists())


class TestimonialsAdminTests(PanelTestCase):
    """The committee approves testimonials before they go public."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.testimonial = Testimonial.objects.create(
            author=self.member, author_name="Mia Member", author_college="Darwin",
            body="Brilliant society.", is_anonymous=True,
        )
        self.action = reverse("panel:testimonial_action", args=[self.testimonial.pk])

    def test_queue_shows_the_author_even_when_anonymous(self):
        response = self.client.get(reverse("panel:testimonials"))
        self.assertContains(response, "Mia Member")
        self.assertContains(response, "will show as anonymous")
        self.assertContains(response, "Brilliant society.")

    def test_approve_feature_unpublish_and_delete_are_audited(self):
        self.client.post(self.action, {"action": "approve"})
        self.testimonial.refresh_from_db()
        self.assertEqual(self.testimonial.status, Testimonial.Status.APPROVED)
        self.assertEqual(self.testimonial.reviewed_by, self.admin)
        self.assertTrue(AuditLog.objects.filter(action="approve_testimonial").exists())

        self.client.post(self.action, {"action": "feature"})
        self.testimonial.refresh_from_db()
        self.assertTrue(self.testimonial.is_featured)

        self.client.post(self.action, {"action": "reject", "review_note": "Too long"})
        self.testimonial.refresh_from_db()
        self.assertEqual(self.testimonial.status, Testimonial.Status.REJECTED)
        self.assertEqual(self.testimonial.review_note, "Too long")
        self.assertFalse(self.testimonial.is_featured)

        self.client.post(self.action, {"action": "delete"})
        self.assertFalse(Testimonial.objects.filter(pk=self.testimonial.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="delete_testimonial").exists())

    def test_only_published_testimonials_can_be_featured(self):
        self.client.post(self.action, {"action": "feature"})
        self.testimonial.refresh_from_db()
        self.assertFalse(self.testimonial.is_featured)

    def test_pending_count_reaches_the_overview_and_the_content_badge(self):
        self.assertEqual(services.home_counts()["pending_testimonials"], 1)
        response = self.client.get(reverse("panel:home"))
        self.assertContains(response, "Testimonials to review")
        self.assertContains(response, 'Content<span class="nav-badge">1</span>')


class AboutAndBannerAdminTests(PanelTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_committee_and_activity_crud(self):
        from core.models import Activity, CommitteeMember

        response = self.client.post(reverse("panel:committee_add"), {
            "name": "Pat President", "role": "President", "sort_order": 1, "is_active": "on",
        })
        self.assertRedirects(response, reverse("panel:about"))
        member = CommitteeMember.objects.get(name="Pat President")
        self.client.post(reverse("panel:committee_edit", args=[member.pk]), {
            "name": "Pat President", "role": "Chair", "sort_order": 1, "is_active": "on",
        })
        member.refresh_from_db()
        self.assertEqual(member.role, "Chair")
        self.client.post(reverse("panel:activity_add"), {
            "emoji": "🎲", "name": "Board games", "blurb": "Monthly.", "sort_order": 5,
        })
        activity = Activity.objects.get(name="Board games")
        response = self.client.get(reverse("panel:about"))
        self.assertContains(response, "Pat President")
        self.assertContains(response, "Board games")
        self.client.post(reverse("panel:activity_delete", args=[activity.pk]))
        self.assertFalse(Activity.objects.filter(pk=activity.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="delete_activity").exists())

    def test_banner_saves_and_clears_with_audit(self):
        response = self.client.post(reverse("panel:banner"), {
            "banner_text": "Freshers Fair this Saturday", "banner_until": "",
        })
        self.assertRedirects(response, reverse("panel:navigation"))
        self.assertEqual(SiteConfig.get().banner_text, "Freshers Fair this Saturday")
        self.assertContains(self.client.get(reverse("panel:navigation")), "live now")
        self.client.post(reverse("panel:banner"), {"banner_text": "", "banner_until": ""})
        self.assertEqual(SiteConfig.get().banner_text, "")
        self.assertEqual(AuditLog.objects.filter(action="update_banner").count(), 2)


class BulkAndQuickToggleTests(PanelTestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        self.other = User.objects.create_user(
            username="blk1", email="blk1@cam.ac.uk", first_name="Bea", last_name="Bulk",
            college="darwin", mobile="+44 7700 900031",
        )

    def test_bulk_export_is_csv_and_audited(self):
        response = self.client.post(reverse("panel:members_bulk"), {
            "action": "export", "ids": [self.member.pk, self.other.pk],
        })
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        body = response.content.decode()
        self.assertIn("Mia Member", body)
        self.assertIn("Bea Bulk", body)
        self.assertTrue(AuditLog.objects.filter(action="export_members").exists())

    def test_bulk_ban_confirms_then_bans_but_never_admins(self):
        response = self.client.post(reverse("panel:members_bulk"), {
            "action": "ban", "ids": [self.member.pk, self.admin.pk],
        })
        self.assertContains(response, "Ban 1 member?")
        self.assertContains(response, "Mia Member")
        self.client.post(reverse("panel:members_bulk"), {
            "action": "ban", "confirm": "1", "ids": [self.member.pk, self.admin.pk],
        })
        self.member.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertTrue(self.member.is_banned)
        self.assertFalse(self.admin.is_banned)

    def test_bulk_remind_only_emails_unfinished_accounts(self):
        stuck = User.objects.create_user(username="stk2", email="stk2@cam.ac.uk", last_login=timezone.now())
        mail.outbox = []
        self.client.post(reverse("panel:members_bulk"), {
            "action": "remind", "ids": [stuck.pk, self.admin.pk],
        })
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["stk2@cam.ac.uk"])

    def test_page_quick_toggles(self):
        page = SitePage.objects.create(title="Rules", slug="rules", content="x")
        self.client.post(reverse("panel:page_toggle", args=[page.pk]))
        page.refresh_from_db()
        self.assertFalse(page.is_published)
        self.client.post(reverse("panel:page_toggle", args=[page.pk]), {"nav_visibility": "members"})
        page.refresh_from_db()
        self.assertEqual(page.nav_visibility, "members")
        self.assertTrue(AuditLog.objects.filter(action="unpublish_page").exists())


class VisualToolsTests(PanelTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_stats_page_renders_svg_charts_and_tables(self):
        category = Category.objects.create(name="Pub", slug="pub")
        Event.objects.create(title="Quiz", category=category, start=timezone.now(), created_by=self.member)
        response = self.client.get(reverse("panel:stats"))
        self.assertContains(response, "<svg", count=3)
        self.assertContains(response, "Members over the last year")
        self.assertContains(response, "Tags that fill up")
        self.assertContains(response, "Pub")

    def test_charts_escape_labels(self):
        from panel.charts import heatmap, line_chart
        svg = line_chart([("<b>Jan</b>", 1), ("Feb", 3)])
        self.assertIn("&lt;b&gt;Jan&lt;/b&gt;", svg)
        self.assertIn("<circle", svg)
        svg = heatmap([("Mon", [0, 2])], ["8-10", "10-12"])
        self.assertIn("<rect", svg)

    def test_member_edit_shows_an_activity_timeline(self):
        category = Category.objects.create(name="Pub", slug="pub")
        event = Event.objects.create(title="Quiz", category=category, start=timezone.now(), created_by=self.member)
        from events.models import RSVP
        RSVP.objects.create(event=event, user=self.member)
        response = self.client.get(reverse("panel:member_edit", args=[self.member.pk]))
        self.assertContains(response, "Created “Quiz”")
        self.assertContains(response, "Going to “Quiz”")

    def test_term_dates_save_and_terms_diff_renders(self):
        import datetime
        response = self.client.post(reverse("panel:term_dates"), {
            "michaelmas_start": "2026-10-06", "lent_start": "", "easter_start": "",
        })
        self.assertRedirects(response, reverse("panel:navigation"))
        config = SiteConfig.get()
        self.assertEqual(config.michaelmas_start, datetime.date(2026, 10, 6))
        self.assertEqual(config.term_week_label(datetime.date(2026, 10, 19)), "Michaelmas wk 3")
        self.assertEqual(config.term_week_label(datetime.date(2026, 9, 1)), "")

        from core.models import TermsRevision, TermsVersion
        version = TermsVersion.objects.create(number=7, content="one")
        first = version.save_revision(self.admin, TermsRevision.Action.CREATED)
        version.content = "one" + chr(10) + "two"
        version.save()
        second = version.save_revision(self.admin, TermsRevision.Action.EDITED)
        response = self.client.get(reverse("panel:terms_diff", args=[second.pk]))
        self.assertContains(response, "diff-ins")
        self.assertContains(response, "+1")


class SiteHealthTests(TestCase):
    """The static files half of the site health checks (panel/health.py): the
    copy in STATIC_ROOT, and what the site serves, file by file."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username="sh001", password="pw", first_name="Ada", last_name="Admin",
            college="darwin", mobile="+44 7700 900002", is_portal_admin=True, is_super_admin=True,
        )
        self.client.force_login(self.admin)

    @staticmethod
    def current_base_css():
        from core.storage import static_sources

        with open(static_sources()["css/base.css"], "rb") as handle:
            return handle.read()

    def test_each_file_is_compared_with_what_this_version_ships(self):
        import urllib.error
        from io import BytesIO

        from panel import health

        current = self.current_base_css()

        def fake_open(request, timeout=0):
            url = request.full_url.split("?")[0]
            if url.endswith("/css/base.css") and "/admin/" not in url:
                return BytesIO(current)
            if url.endswith("css/panel.css"):
                return BytesIO(b"old bytes")
            if url.endswith("css/posters.css"):
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        with mock.patch.object(health.urllib.request, "urlopen", side_effect=fake_open):
            result = health.static_health(origin="http://testserver")
        rows = {row["name"]: row["status"] for row in result["served"]}
        self.assertEqual(rows["css/base.css"], "ok")
        self.assertEqual(rows["css/panel.css"], "stale")
        self.assertEqual(rows["css/posters.css"], "HTTP 403")
        self.assertEqual(rows["admin/css/base.css"], "missing")  # only a real copy has Django's own files
        self.assertIn("fonts/SourceSans3-Variable.ttf", rows)  # fonts and scripts are checked too
        self.assertIn("js/editor.js", rows)
        self.assertEqual(result["cause"], "permissions")
        with mock.patch.object(health.urllib.request, "urlopen", side_effect=urllib.error.URLError("no route")):
            self.assertEqual(health.static_health(origin="http://testserver")["cause"], "fetch")

    def test_the_run_button_fetches_from_the_sites_own_host_and_explains_the_cause(self):
        import tempfile
        import urllib.error
        from io import BytesIO, StringIO

        from django.core.management import call_command

        from panel import health
        from panel.healthchecks import core, probes
        from panel.models import HealthSnapshot

        current = self.current_base_css()

        def other_folder(request, timeout=0):  # served, but not what was copied
            url = request.full_url.split("?")[0]
            if url.endswith("css/panel.css"):
                return BytesIO(b"old bytes")
            if url.endswith("/css/base.css") and "/admin/" not in url:
                return BytesIO(current)
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        with tempfile.TemporaryDirectory() as root, \
                override_settings(STATIC_ROOT=root, STATIC_VERSION_FROM_ROOT=True, SITE_URL=""):
            page = self.client.get(reverse("panel:health"))
            self.assertContains(page, "In the folder Apache serves")  # nothing copied yet
            call_command("sync_static", stdout=StringIO())
            with mock.patch.dict(core.PROBES, {"static": probes.static_files}, clear=True), \
                    mock.patch.object(health.urllib.request, "urlopen", side_effect=other_folder) as opened:
                self.client.get(reverse("panel:health"))
                self.assertEqual(opened.call_count, 0)  # opening the page fetches nothing
                self.client.post(reverse("panel:health_run"), HTTP_HOST="testserver:8443")
            self.assertTrue(opened.call_count)
            for call in opened.call_args_list:
                self.assertTrue(call.args[0].full_url.startswith("http://testserver/static/"))  # the host, never its port
            rows = {row["key"]: row for row in HealthSnapshot.objects.get().results}
            self.assertEqual(rows["static_copy"]["status"], "ok")
            self.assertEqual(rows["static_served"]["status"], "fail")
            self.assertIn("another folder", rows["static_served"]["webmaster"])
            page = self.client.get(reverse("panel:health"))
            self.assertContains(page, "Visitors get old or missing stylesheets")
            self.assertContains(page, "css/panel.css")

    def test_a_source_file_that_cannot_be_read_is_reported_not_raised(self):
        from io import BytesIO

        from django.conf import settings

        from core.storage import static_sources
        from panel import health

        missing = str(settings.BASE_DIR / "static" / "css" / "no-such-file.css")  # under static/, so it's checked
        sources = dict(static_sources(), **{"css/base.css": missing})
        with mock.patch.object(health, "static_sources", return_value=sources), \
                mock.patch.object(health.urllib.request, "urlopen", side_effect=lambda *a, **k: BytesIO(b"x")):
            result = health.static_health(origin="http://testserver")
        rows = {row["name"]: row["status"] for row in result["served"]}
        self.assertEqual(rows["css/base.css"], "unreadable here")


class MailerDeliveryTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="md001", password="pw", first_name="Ada", last_name="Admin",
            college="darwin", mobile="+44 7700 900002", email="ada@cam.ac.uk", is_portal_admin=True,
        )
        self.client.force_login(self.admin)

    def test_a_test_send_goes_to_the_admin_alone_and_keeps_the_draft(self):
        page = self.client.post(reverse("panel:mailer"), {
            "audience": "address", "recipient": "list@lists.srcf.net",
            "subject": "What's On", "body": "Hello all", "action": "test",
        })
        self.assertEqual(page.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["ada@cam.ac.uk"])
        self.assertEqual(mail.outbox[0].subject, "[Test] What's On")
        self.assertContains(page, "Test sent to ada@cam.ac.uk")
        self.assertContains(page, 'value="list@lists.srcf.net"')  # the draft is still there
        self.assertEqual(MailLog.objects.get().recipients, "ada@cam.ac.uk")
        self.assertTrue(AuditLog.objects.filter(action="test_mailer").exists())

    def test_the_mailer_says_whether_mail_really_leaves_the_server(self):
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"):
            self.assertContains(self.client.get(reverse("panel:mailer")), "not being delivered")
        with override_settings(
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
            DEFAULT_FROM_EMAIL="MSS <mss-webmaster@srcf.net>",
        ):
            page = self.client.get(reverse("panel:mailer"))
        # all is well: the page stays quiet, with no intro or explainer text
        self.assertNotContains(page, "not being delivered")
        self.assertNotContains(page, "not an srcf.net address")
        self.assertNotContains(page, "bcc'd in batches")
        # a fresh draft goes to both the old list and the website's members
        self.assertEqual(page.context["form"].initial["audience"], "both")
        with override_settings(
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
            DEFAULT_FROM_EMAIL="MSS <maturesoc@cambridgesu.co.uk>",
        ):
            self.assertContains(self.client.get(reverse("panel:mailer")), "not an srcf.net address")

    def test_a_test_send_is_the_message_the_audience_gets(self):
        from core.models import SiteConfig

        config = SiteConfig.get()
        config.contact_email = "committee@example.org"
        config.save()
        self.client.post(reverse("panel:mailer"), {
            "audience": "members", "subject": "What's On", "body": "Hello all", "action": "test",
        })
        member_copy = mail.outbox[-1]
        self.assertEqual(member_copy.recipients(), ["ada@cam.ac.uk"])
        self.assertIn("untick", member_copy.body)
        self.assertEqual(member_copy.reply_to, ["committee@example.org"])
        self.assertIn("/unsubscribe/", member_copy.extra_headers["List-Unsubscribe"])
        self.client.post(reverse("panel:mailer"), {
            "audience": "old_new", "subject": "What's On", "body": "Hello all", "action": "test",
        })
        self.assertIn("join the website", mail.outbox[-1].body)
        self.assertNotIn("untick", mail.outbox[-1].body)

    def test_a_test_send_needs_an_email_address_and_a_failed_send_is_recorded(self):
        self.admin.email = ""
        self.admin.save()
        draft = {"audience": "address", "recipient": "list@lists.srcf.net", "subject": "What's On", "body": "Hello all"}
        page = self.client.post(reverse("panel:mailer"), {**draft, "action": "test"}, follow=True)
        self.assertContains(page, "no email address")
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(MailLog.objects.exists())
        self.admin.email = "ada@cam.ac.uk"
        self.admin.save()
        with mock.patch("panel.views.EmailMessage.send", side_effect=OSError("Connection refused")):
            page = self.client.post(reverse("panel:mailer"), {**draft, "action": "send"}, follow=True)
        self.assertContains(page, "Sending failed")
        log = MailLog.objects.get()
        self.assertFalse(log.ok)
        self.assertIn("Connection refused", log.error)
        self.assertTrue(AuditLog.objects.filter(action="send_mailer", detail__startswith="FAILED").exists())


class MailerAudienceTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="ma001", password="pw", first_name="Ada", last_name="Admin",
            college="darwin", mobile="+44 7700 900002", email="ada@cam.ac.uk", is_portal_admin=True,
        )
        self.client.force_login(self.admin)
        User.objects.bulk_create([  # no password hashing: 120 members in a blink
            User(username=f"m{n:03}", first_name="M", last_name=str(n), college="wolfson",
                 mobile="+44 7700 900100", email=f"m{n:03}@cam.ac.uk")
            for n in range(120)
        ])
        User.objects.filter(username="m000").update(wants_mailer=False)
        User.objects.filter(username="m001").update(is_banned=True, is_active=False)
        User.objects.filter(username="m002").update(email="")

    def test_the_mailer_goes_to_every_member_who_wants_it_in_private_batches(self):
        page = self.client.get(reverse("panel:mailer"))
        self.assertContains(page, "Website members (118)")  # 120 + the admin, less opted out, banned and no email
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "members", "subject": "What's On", "body": "Hello all", "action": "send",
        }, follow=True)
        self.assertContains(response, "handed to the mail server for 118 members")
        self.assertEqual(len(mail.outbox), 3)  # 50 + 50 + 18
        everyone = set()
        from django.conf import settings

        copies = []
        for message in mail.outbox:
            # the society's own address is shown, and nobody else's, not even the sender's
            self.assertEqual(message.to, [settings.DEFAULT_FROM_EMAIL])
            self.assertNotIn(settings.DEFAULT_FROM_EMAIL, message.recipients())
            self.assertEqual(message.recipients(), message.bcc)
            self.assertLessEqual(len(message.bcc), services.MAILER_BATCH)
            self.assertIn("untick", message.body)
            self.assertIn("/accounts/profile/", message.body)
            self.assertIn("/unsubscribe/", message.extra_headers["List-Unsubscribe"])
            everyone.update(message.bcc)
            copies += message.bcc
        self.assertEqual(len(everyone), 118)
        self.assertEqual(copies.count("ada@cam.ac.uk"), 1)  # the sender is a member: one copy, no extra
        for left_out in ("m000@cam.ac.uk", "m001@cam.ac.uk"):
            self.assertNotIn(left_out, everyone)
        log = MailLog.objects.get()
        self.assertTrue(log.ok)
        self.assertEqual(log.recipients, "118 members")
        self.assertTrue(AuditLog.objects.filter(action="send_mailer", target="118 members").exists())

    def test_a_batch_the_mail_server_refuses_is_counted_and_the_rest_still_go(self):
        from django.core.mail.backends.locmem import EmailBackend

        real_send = EmailBackend.send_messages
        calls = {"n": 0}

        def flaky(backend, messages):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("Connection refused")
            return real_send(backend, messages)

        with mock.patch.object(EmailBackend, "send_messages", flaky):
            response = self.client.post(reverse("panel:mailer"), {
                "audience": "members", "subject": "What's On", "body": "Hello all", "action": "send",
            }, follow=True)
        self.assertContains(response, "50 addresses not sent")
        self.assertEqual(len(mail.outbox), 2)
        log = MailLog.objects.get()
        self.assertFalse(log.ok)
        self.assertIn("Connection refused", log.error)
        self.assertEqual(log.recipients, "68 members")

    def test_the_old_mailing_list_audiences_reach_each_person_once(self):
        from panel.models import OldSubscriber

        User.objects.create_user(
            username="jd123", password="pw", first_name="Jo", last_name="Day", college="wolfson",
            mobile="+44 7700 900100", email="jo.day@gmail.com", crsid="jd123",
        )
        for email in ("old1@example.org", "old2@example.org", "old3@example.org"):
            OldSubscriber.objects.create(email=email, first_name="Old")
        OldSubscriber.objects.create(email="M010@cam.ac.uk")  # a member, by address (any case)
        OldSubscriber.objects.create(email="jd123@cam.ac.uk")  # a member, by CRSid
        OldSubscriber.objects.create(email="gone@example.org", unsubscribed_at=timezone.now())
        self.assertEqual(services.audience_counts(), {"members": 119, "old": 5, "old_new": 3, "both": 122})
        self.assertEqual(services.mailer_recipients("old")[1], [
            "jd123@cam.ac.uk", "m010@cam.ac.uk", "old1@example.org", "old2@example.org", "old3@example.org",
        ])
        self.assertEqual(services.mailer_recipients("old_new")[1], ["old1@example.org", "old2@example.org", "old3@example.org"])
        members, old = services.mailer_recipients("both")
        self.assertEqual(len(members), 119)
        self.assertEqual(old, ["old1@example.org", "old2@example.org", "old3@example.org"])
        self.assertContains(self.client.get(reverse("panel:mailer")), "each person once (122)")
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "both", "subject": "What's On", "body": "Hello all", "action": "send",
        }, follow=True)
        self.assertContains(response, "handed to the mail server for 119 members + 3 on the old list")
        self.assertEqual(len(mail.outbox), 4)  # 50 + 50 + 19 members, then one batch for the old list
        old_batch = mail.outbox[-1]
        # the sender isn't on the old list, so they get one copy of that version too
        self.assertEqual(sorted(old_batch.bcc), ["ada@cam.ac.uk", "old1@example.org", "old2@example.org", "old3@example.org"])
        self.assertIn("mailing list", old_batch.body)
        self.assertIn("/unsubscribe/", old_batch.body)
        self.assertIn("join the website", old_batch.body)
        self.assertNotIn("mailto:", old_batch.extra_headers["List-Unsubscribe"])  # nothing reads that mailbox
        self.assertEqual(MailLog.objects.get().recipients, "119 members + 3 on the old list")
        OldSubscriber.objects.all().delete()
        User.objects.update(wants_mailer=False)
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "both", "subject": "What's On", "body": "Hello all", "action": "send",
        }, follow=True)
        self.assertContains(response, "Nobody to send to")
        self.assertEqual(MailLog.objects.count(), 1)

    def test_banned_and_opted_out_members_are_never_mailed_through_the_old_list(self):
        from panel.models import OldSubscriber

        OldSubscriber.objects.create(email="m000@cam.ac.uk")  # m000 opted out on the profile
        OldSubscriber.objects.create(email="m001@cam.ac.uk")  # m001 is banned
        OldSubscriber.objects.create(email="fresh@example.org")
        for audience in ("old", "old_new", "both"):
            old = services.mailer_recipients(audience)[1]
            self.assertNotIn("m000@cam.ac.uk", old, audience)
            self.assertNotIn("m001@cam.ac.uk", old, audience)
            self.assertIn("fresh@example.org", old, audience)
        self.assertEqual(services.audience_counts()["old"], 1)
        page = self.client.get(reverse("panel:old_list"))
        self.assertContains(page, "Banned member")
        self.assertContains(page, "opted out of the mailer")
        self.assertContains(page, "Moved over (2)")

    def test_two_accounts_sharing_an_inbox_get_one_copy(self):
        User.objects.create(username="dup", email="M005@CAM.AC.UK", first_name="D", last_name="Up",
                            college="wolfson", mobile="+44 7700 900100")
        self.assertEqual(len(services.member_addresses()), 118)
        self.assertEqual(services.audience_counts()["members"], 118)

    def test_an_undeliverable_address_is_skipped_and_the_rest_still_go(self):
        User.objects.filter(username="m003").update(email="m003@@example..org")
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "members", "subject": "What's On", "body": "Hello all", "action": "send",
        }, follow=True)
        self.assertContains(response, "went to 117 members, but 1 address not sent: 1 invalid address skipped")
        self.assertNotIn("m003@@example..org", [a for m in mail.outbox for a in m.bcc])
        self.assertEqual(sum(len(m.bcc) for m in mail.outbox), 117)

    def test_the_same_mailer_cannot_go_to_the_same_audience_twice_in_ten_minutes(self):
        data = {"audience": "members", "subject": "What's On", "body": "Hello all", "action": "send"}
        self.client.post(reverse("panel:mailer"), data)
        sent = len(mail.outbox)
        response = self.client.post(reverse("panel:mailer"), data)
        self.assertContains(response, "This mailer went to that audience at")
        self.assertContains(response, "Hello all")  # the draft is still there
        self.assertEqual(len(mail.outbox), sent)
        self.assertEqual(MailLog.objects.count(), 1)

    def test_a_send_that_reached_nobody_does_not_block_a_retry(self):
        from django.core.mail.backends.locmem import EmailBackend

        data = {"audience": "members", "subject": "What's On", "body": "Hello all", "action": "send"}
        with mock.patch.object(EmailBackend, "open", side_effect=OSError("Connection refused")):
            response = self.client.post(reverse("panel:mailer"), data, follow=True)
        self.assertContains(response, "went to nobody")
        self.assertContains(response, "Connection refused")
        response = self.client.post(reverse("panel:mailer"), data, follow=True)
        self.assertContains(response, "handed to the mail server for 118 members")

    def test_overlapping_audiences_are_guarded_and_one_address_is_guarded_per_address(self):
        from panel.models import OldSubscriber

        OldSubscriber.objects.create(email="old1@example.org")
        data = {"subject": "What's On", "body": "Hello all", "action": "send"}
        self.client.post(reverse("panel:mailer"), {**data, "audience": "members"})
        response = self.client.post(reverse("panel:mailer"), {**data, "audience": "both"})
        self.assertContains(response, "would reach some of the same people again")
        self.assertContains(response, "only those not yet on the website")
        response = self.client.post(reverse("panel:mailer"), {**data, "audience": "old_new"}, follow=True)
        self.assertContains(response, "handed to the mail server for 1 on the old list")
        for to in ("proof@example.org", "list@example.org"):  # a check, then the real list
            response = self.client.post(reverse("panel:mailer"), {**data, "audience": "address", "recipient": to}, follow=True)
            self.assertContains(response, f"handed to the mail server for {to}")

    def test_the_mail_servers_own_error_is_kept_beside_the_invalid_address_note(self):
        from django.core.mail.backends.locmem import EmailBackend

        User.objects.filter(username="m003").update(email="m003@@example..org")
        real_send = EmailBackend.send_messages
        calls = {"n": 0}

        def flaky(backend, messages):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("451 try again later")
            return real_send(backend, messages)

        with mock.patch.object(EmailBackend, "send_messages", flaky):
            self.client.post(reverse("panel:mailer"), {
                "audience": "members", "subject": "What's On", "body": "Hello all", "action": "send",
            })
        log = MailLog.objects.get()
        self.assertIn("451 try again later", log.error)
        self.assertIn("1 invalid address skipped", log.error)

    def test_an_empty_audience_keeps_the_draft(self):
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "old", "subject": "Keep this subject", "body": "Keep this body", "action": "send",
        })
        self.assertContains(response, "Nobody to send to")
        self.assertContains(response, "Keep this subject")
        self.assertContains(response, "Keep this body")
        self.assertFalse(MailLog.objects.exists())

    def test_a_send_that_is_cut_off_leaves_a_record(self):
        with mock.patch("panel.services.send_mailer", side_effect=RuntimeError("worker killed")), \
                self.assertLogs("django.request", "ERROR"):  # the crash is logged, quietly here
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("panel:mailer"), {
                    "audience": "members", "subject": "What's On", "body": "Hello all", "action": "send",
                })
        log = MailLog.objects.get()
        self.assertFalse(log.ok)
        self.assertIn("cut off", log.error)
        self.assertEqual(log.audience, "members")

    def test_the_address_box_does_not_matter_unless_one_address_is_chosen(self):
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "members", "recipient": "not an address", "subject": "What's On",
            "body": "Hello all", "action": "send",
        }, follow=True)
        self.assertContains(response, "handed to the mail server for 118 members")
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "address", "recipient": "not an address", "subject": "Other",
            "body": "Hello", "action": "send",
        })
        self.assertContains(response, "That isn")

    def test_one_address_still_needs_an_address(self):
        response = self.client.post(reverse("panel:mailer"), {
            "audience": "address", "recipient": "", "subject": "s", "body": "b", "action": "send",
        })
        self.assertContains(response, "Give the address")
        self.assertEqual(len(mail.outbox), 0)


class OldListTests(TestCase):
    ROWS = [
        ["", "", "", "", "", "", "Help"],
        ["Sylvia", "Sylvia Smith", "SS123@cam.ac.uk", "", "Wolfson", "F", "Yes", "History PhD"],
        ["Vik", "", "vr45@cam.ac.uk", "vr45@zero.cam.ac.uk", "", "M", "", "MBA"],
        ["", "", "someone@gmail.com", "", "Darwin"],
        ["Sylvia", "", "ss123@cam.ac.uk", "", "", "", "", "Also runs the book club"],
        ["No", "Address", "", "", "Darwin"],
    ]

    def setUp(self):
        import tempfile

        media = tempfile.TemporaryDirectory()  # imports keep the spreadsheet: never in the real media folder
        self.addCleanup(media.cleanup)
        moved = override_settings(MEDIA_ROOT=media.name)
        moved.enable()
        self.addCleanup(moved.disable)
        self.admin = User.objects.create_user(
            username="ol001", password="pw", first_name="Ada", last_name="Admin",
            college="darwin", mobile="+44 7700 900002", email="ada@cam.ac.uk", is_portal_admin=True,
        )
        self.client.force_login(self.admin)

    def test_each_imported_spreadsheet_is_kept_for_admins_only(self):
        import os

        from panel.models import OldListFile, OldSubscriber

        upload = self._xlsx(self.ROWS)
        original = upload.read()
        upload.seek(0)
        self.client.post(reverse("panel:old_list"), {"sheet": upload})
        record = OldListFile.objects.get()
        self.assertEqual((record.name, record.addresses, record.uploaded_by), (upload.name, 3, self.admin))
        self.assertTrue(record.file.name.startswith("private/old-list/"))
        self.assertContains(self.client.get(reverse("panel:old_list")), upload.name)
        url = reverse("panel:old_list_file", args=[record.pk])
        self.assertEqual(self.client.get(url).status_code, 405)  # a link can't download it
        response = self.client.post(url, {"action": "download"})
        self.assertEqual(b"".join(response.streaming_content), original)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertTrue(AuditLog.objects.filter(action="download_old_list_file").exists())
        self.assertEqual(self.client.get("/media/" + record.file.name).status_code, 404)  # never through /media/
        rest = record.file.name.split("/", 1)[1]
        for spelling in ("Private", "PRIVATE", "private.", "private ."):  # one folder, to a Windows disk
            self.assertEqual(self.client.get(f"/media/{spelling}/{rest}").status_code, 404, spelling)
        member = User.objects.create_user(username="ol002", password="pw", email="ol002@cam.ac.uk")
        self.client.force_login(member)
        self.assertNotEqual(self.client.post(url, {"action": "download"}).status_code, 200)
        self.assertEqual(self.client.get("/media/" + record.file.name).status_code, 404)
        self.client.force_login(self.admin)
        path = record.file.path
        self.client.post(url, {"action": "delete"})
        self.assertFalse(OldListFile.objects.exists())
        self.assertFalse(os.path.exists(path))
        self.assertEqual(OldSubscriber.objects.count(), 3)  # the people it imported stay

    @staticmethod
    def _xlsx(rows):
        """A minimal workbook: one sheet of inline strings."""
        import zipfile
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile

        def cell(ref, text):
            return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>' if text else ""

        body = "".join(
            f'<row r="{r}">' + "".join(cell(f"{chr(65 + c)}{r}", text) for c, text in enumerate(row)) + "</row>"
            for r, row in enumerate(rows, start=1)
        )
        sheet = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{body}</sheetData></worksheet>"
        )
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w") as book:
            book.writestr("xl/worksheets/sheet1.xml", sheet)
        return SimpleUploadedFile("old-list.xlsx", buffer.getvalue(), content_type="application/octet-stream")

    def test_the_spreadsheet_is_read_without_a_library(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from panel import sheets

        rows = sheets.read_rows(self._xlsx(self.ROWS))
        self.assertEqual(rows[1][2], "SS123@cam.ac.uk")
        entries, stats = sheets.parse_old_list(rows)
        self.assertEqual(stats, {"rows": 6, "no_address": 2, "invalid": 0, "duplicates": 1})
        by_email = {e["email"]: e for e in entries}
        self.assertEqual(sorted(by_email), ["someone@gmail.com", "ss123@cam.ac.uk", "vr45@cam.ac.uk"])
        sylvia = by_email["ss123@cam.ac.uk"]
        self.assertEqual((sylvia["first_name"], sylvia["last_name"], sylvia["college"]), ("Sylvia", "Smith", "Wolfson"))
        self.assertIn("History PhD", sylvia["notes"])
        self.assertIn("Also runs the book club", sylvia["notes"])
        self.assertEqual(by_email["vr45@cam.ac.uk"]["first_name"], "Vik")
        self.assertEqual(by_email["someone@gmail.com"]["college"], "Darwin")
        csv_rows = sheets.read_rows(SimpleUploadedFile("old.csv", b"\xef\xbb\xbfName,Email\nAnn,ann@example.org\n"))
        self.assertEqual(csv_rows, [["Name", "Email"], ["Ann", "ann@example.org"]])
        with self.assertRaises(sheets.SheetError):
            sheets.read_rows(SimpleUploadedFile("bad.xlsx", b"PK\x03\x04 not really a zip"))

    def test_the_shapes_excel_really_saves_are_read(self):
        import zipfile
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile

        from panel import sheets

        def upload(data, name="old.csv"):
            return SimpleUploadedFile(name, data)

        mac = upload("Name,Email\rAnn,ann@example.org\rBob,bob@example.org\r".encode("cp1252"))
        self.assertEqual(sheets.read_rows(mac)[2], ["Bob", "bob@example.org"])
        unicode_text = upload("Name\tEmail\r\nZoë\tzoe@example.org\r\n".encode("utf-16"))
        self.assertEqual(sheets.read_rows(unicode_text)[1], ["Zoë", "zoe@example.org"])
        semicolons = upload("Name;Email;College\nAnn;ann@example.org;Darwin\n".encode("utf-8"))
        self.assertEqual(sheets.read_rows(semicolons)[1], ["Ann", "ann@example.org", "Darwin"])

        entries, stats = sheets.parse_old_list([
            ["Clare", "Clare Smith", "cs1@cam.ac.uk", "Wolfson"],  # a first name that is a college
            ["17", "Dr", "Ann", "Jones", "aj2@cam.ac.uk"],  # an index column and a title
            ["Bob Brown <bb3@cam.ac.uk>"],  # name and address in one cell
            ["Typo", "x@example..org"],  # an address, but not a valid one
        ])
        by_email = {e["email"]: e for e in entries}
        self.assertEqual((by_email["cs1@cam.ac.uk"]["first_name"], by_email["cs1@cam.ac.uk"]["last_name"],
                          by_email["cs1@cam.ac.uk"]["college"]), ("Clare", "Smith", "Wolfson"))
        self.assertEqual((by_email["aj2@cam.ac.uk"]["first_name"], by_email["aj2@cam.ac.uk"]["last_name"]), ("Ann", "Jones"))
        self.assertEqual((by_email["bb3@cam.ac.uk"]["first_name"], by_email["bb3@cam.ac.uk"]["last_name"]), ("Bob", "Brown"))
        self.assertEqual(stats["invalid"], 1)

        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as book:
            book.writestr("xl/worksheets/sheet1.xml", "<x>" + " " * 5000 + "</x>")
        with mock.patch.object(sheets, "MAX_XML_BYTES", 1000), self.assertRaisesRegex(sheets.SheetError, "too big"):
            sheets.read_rows(upload(buffer.getvalue(), "big.xlsx"))
        import zlib

        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as book:
            book.writestr("xl/worksheets/sheet1.xml", "<worksheet>" + "<row/>" * 2000 + "</worksheet>")
        broken = bytearray(buffer.getvalue())
        start = 30 + len("xl/worksheets/sheet1.xml")  # the compressed sheet follows its local header
        broken[start:start + 8] = b"\xff" * 8
        with self.assertRaises(sheets.SheetError) as caught:
            sheets.read_rows(upload(bytes(broken), "broken.xlsx"))
        self.assertIsInstance(caught.exception.__cause__, zlib.error)
        with self.assertRaisesRegex(sheets.SheetError, "password-protected"):
            sheets.read_rows(upload(sheets.OLE2 + b"\x00" * 600, "locked.xlsx"))
        with self.assertRaisesRegex(sheets.SheetError, "not readable text"):
            sheets.read_rows(upload(bytes(range(256)) * 20, "binary.csv"))
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as book:
            book.writestr("xl/workbook.xml", "<workbook>" + " " * 5000 + "</workbook>")
            book.writestr("xl/worksheets/sheet1.xml", "<worksheet/>")
        with mock.patch.object(sheets, "MAX_XML_BYTES", 1000), self.assertRaisesRegex(sheets.SheetError, "too big"):
            sheets.read_rows(upload(buffer.getvalue(), "big-workbook.xlsx"))
        response = self.client.post(reverse("panel:old_list"), {"sheet": upload(b"Name,Notes\nAnn,none\n")}, follow=True)
        self.assertContains(response, "No email addresses found")

    def test_delimiters_are_judged_by_the_shape_of_the_rows(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from panel import sheets

        comma = SimpleUploadedFile("a.csv", b"Email,Notes\r\nann@example.org,Darwin; MBA; book club\r\n"
                                            b"bob@example.org,Wolfson; PhD; choir\r\n")
        self.assertEqual(sheets.read_rows(comma)[1], ["ann@example.org", "Darwin; MBA; book club"])
        unicode_text = SimpleUploadedFile(
            "a.txt", "Name\tEmail\tNotes\r\nAnn Smith\tann@example.org\tMBA, Darwin, book club, walks\r\n".encode("utf-16"))
        self.assertEqual(sheets.read_rows(unicode_text)[1], ["Ann Smith", "ann@example.org", "MBA, Darwin, book club, walks"])
        tabs = SimpleUploadedFile("a.txt", "Smith, Ann\tann@example.org\nJones, Bob\tbob@example.org\n".encode())
        self.assertEqual(sheets.read_rows(tabs)[0], ["Smith, Ann", "ann@example.org"])
        entries, _stats = sheets.parse_old_list([
            ["Ann Smith", "Wolfson", "as1@cam.ac.uk"],  # Name | College | Email
            ["Clare", "Clare Hall", "cs2@cam.ac.uk"],  # a first name beside a college that starts with it
        ])
        by_email = {e["email"]: e for e in entries}
        self.assertEqual((by_email["as1@cam.ac.uk"]["first_name"], by_email["as1@cam.ac.uk"]["college"]), ("Ann Smith", "Wolfson"))
        self.assertEqual((by_email["cs2@cam.ac.uk"]["first_name"], by_email["cs2@cam.ac.uk"]["college"]), ("Clare", "Clare Hall"))

    def test_an_admin_unsubscribes_and_resubscribes_both_twins(self):
        from panel.models import OldSubscriber

        cam = OldSubscriber.objects.create(email="cd456@cam.ac.uk")
        OldSubscriber.objects.create(email="cd456@hermes.cam.ac.uk")
        self.client.post(reverse("panel:old_list_action", args=[cam.pk]), {"action": "unsubscribe"})
        self.assertEqual(OldSubscriber.objects.filter(unsubscribed_at__isnull=False).count(), 2)
        self.client.post(reverse("panel:old_list_action", args=[cam.pk]), {"action": "resubscribe"})
        self.assertEqual(services.mailer_recipients("old")[1], ["cd456@cam.ac.uk"])

    def test_addresses_are_read_whole_and_the_real_college_column_wins(self):
        import zipfile
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile

        from panel import sheets

        entries, stats = sheets.parse_old_list([
            ["Sean", "Sean O'Brien", "sean.o'brien@company.co.uk", "", "Darwin"],
            ["Pat", "'pat@example.org'"],
            ["Clare", "", "cl12@cam.ac.uk", "", "Wolfson", "F"],  # a first name that is a college, the college on the right
        ])
        by_email = {e["email"]: e for e in entries}
        self.assertIn("sean.o'brien@company.co.uk", by_email)
        self.assertIn("pat@example.org", by_email)
        self.assertEqual((by_email["cl12@cam.ac.uk"]["first_name"], by_email["cl12@cam.ac.uk"]["college"]), ("Clare", "Wolfson"))
        sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                 '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>ann@example.org</t></is></c>'
                 '<c r="ZZZZZZZ1" t="inlineStr"><is><t>far away</t></is></c></row></sheetData></worksheet>')
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w") as book:
            book.writestr("xl/worksheets/sheet1.xml", sheet)
        rows = sheets.read_rows(SimpleUploadedFile("wide.xlsx", buffer.getvalue()))
        self.assertEqual(rows, [["ann@example.org"]])  # a cell billions of columns out is ignored

    def test_unsubscribed_addresses_are_kept_and_crsids_come_only_from_raven_accounts(self):
        from django.utils import timezone

        from panel.models import OldSubscriber

        gone = OldSubscriber.objects.create(email="gone1@cam.ac.uk", unsubscribed_at=timezone.now())
        self.client.post(reverse("panel:old_list_action", args=[gone.pk]), {"action": "remove"})
        self.assertTrue(OldSubscriber.objects.filter(pk=gone.pk).exists())
        self.assertNotContains(self.client.get(reverse("panel:old_list")), 'value="remove"')
        # an account whose username happens to look like a CRSid is not that person
        User.objects.create_user(username="ab12", password="pw", first_name="A", last_name="B",
                                 college="wolfson", mobile="+44 7700 900103", email="ab@example.org")
        OldSubscriber.objects.create(email="ab12@cam.ac.uk")
        OldSubscriber.objects.create(email="admin@cam.ac.uk")
        subs = {s.email: s for s in services.old_list_status(list(OldSubscriber.objects.all()))}
        self.assertIsNone(subs["ab12@cam.ac.uk"].member)
        self.assertEqual(subs["admin@cam.ac.uk"].crsid, "")

    def test_admins_import_the_list_and_see_who_has_moved_over(self):
        from panel.models import OldSubscriber

        User.objects.create_user(
            username="ss123", password="pw", first_name="Sylvia", last_name="Smith", college="wolfson",
            mobile="+44 7700 900100", email="sylvia@gmail.com", crsid="ss123",
        )
        response = self.client.post(reverse("panel:old_list"), {"sheet": self._xlsx(self.ROWS)}, follow=True)
        self.assertContains(response, "Added 3")
        self.assertContains(response, "skipped 2 rows without an address")
        self.assertEqual(OldSubscriber.objects.count(), 3)
        page = self.client.get(reverse("panel:old_list"))
        self.assertContains(page, "Moved over (1)")  # ss123, matched by CRSid
        self.assertContains(page, "Not yet on the website (2)")
        self.assertContains(page, "Sylvia Smith")
        waiting = self.client.get(reverse("panel:old_list") + "?status=waiting")
        self.assertContains(waiting, "vr45@cam.ac.uk")
        self.assertNotContains(waiting, "ss123@cam.ac.uk")
        export = self.client.post(reverse("panel:old_list"), {"export": "csv", "status": "waiting"})
        self.assertEqual(export["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("someone@gmail.com", export.content.decode())
        self.assertNotIn("ss123@cam.ac.uk", export.content.decode())
        again = self.client.post(reverse("panel:old_list"), {"sheet": self._xlsx([["Vik", "Rao", "vr45@cam.ac.uk", "", "Darwin"]])}, follow=True)
        self.assertContains(again, "Added 0, filled in 1")
        self.assertEqual(OldSubscriber.objects.count(), 3)
        vik = OldSubscriber.objects.get(email="vr45@cam.ac.uk")
        self.assertEqual((vik.last_name, vik.college), ("Rao", "Darwin"))
        sub = OldSubscriber.objects.get(email="someone@gmail.com")
        self.client.post(reverse("panel:old_list_action", args=[sub.pk]), {"action": "unsubscribe"})
        sub.refresh_from_db()
        self.assertIsNotNone(sub.unsubscribed_at)
        self.assertContains(self.client.get(reverse("panel:old_list")), "Unsubscribed (1)")
        self.client.post(reverse("panel:old_list_action", args=[sub.pk]), {"action": "resubscribe"})
        sub.refresh_from_db()
        self.assertIsNone(sub.unsubscribed_at)
        self.client.post(reverse("panel:old_list_action", args=[sub.pk]), {"action": "remove"})
        self.assertFalse(OldSubscriber.objects.filter(pk=sub.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="import_old_list").exists())
        self.client.logout()
        member = User.objects.create_user(
            username="ol002", password="pw", first_name="M", last_name="M", college="wolfson", mobile="+44 7700 900101",
        )
        self.client.force_login(member)
        self.assertEqual(self.client.get(reverse("panel:old_list")).status_code, 403)
