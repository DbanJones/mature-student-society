"""Admins can rename the built-in menu links (core/navlinks.py), and the
Winter Ball page is now the Bridgemas Formal page."""

import datetime
from importlib import import_module

from django.apps import apps
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import ball, navlinks
from core.models import SiteConfig, TextBlock
from core.tests import make_member
from events.models import Category, Event
from panel.models import AuditLog


class NavLabelTests(TestCase):
    def setUp(self):
        self.config = SiteConfig.get()
        self.member = make_member("nl001")
        self.admin = make_member("nl002", is_portal_admin=True)
        self.save_url = reverse("panel:nav_labels")

    def rename(self, **names):
        return self.client.post(self.save_url, {f"label_{key}": name for key, name in names.items()})

    def test_built_in_names_show_until_one_is_changed(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, "❄️ Bridgemas Formal</a>")
        self.assertContains(response, "🦁 About MSS</a>")
        self.assertNotContains(response, "Winter Ball")

    def test_admin_renames_a_link_everywhere_it_shows(self):
        self.client.force_login(self.admin)
        response = self.rename(ball="Winter Gala", about="About us")
        self.assertRedirects(response, reverse("panel:navigation"), fetch_redirect_response=False)
        self.config.refresh_from_db()
        self.assertEqual(self.config.nav_labels, {"ball": "Winter Gala", "about": "About us"})
        log = AuditLog.objects.get(action="update_nav_labels")
        self.assertIn("Bridgemas Formal -> Winter Gala", log.detail)

        home = self.client.get(reverse("core:home"))
        self.assertContains(home, "❄️ Winter Gala</a>")       # the About menu
        self.assertContains(home, ">Winter Gala</a>")          # the footer
        self.assertContains(home, "🦁 About us</a>")
        self.assertNotContains(home, "Bridgemas Formal</a>")
        self.assertContains(self.client.get(reverse("core:menu")), "❄️ Winter Gala</a>")
        self.assertContains(self.client.get(reverse("core:winter_ball")), "<title>Winter Gala ·")
        # The admin screens that name the page follow it too.
        self.assertContains(self.client.get(reverse("panel:pages")), "<strong>Winter Gala</strong>")
        self.assertContains(self.client.get(reverse("panel:ball_event")), "<h1>Winter Gala event</h1>")
        self.assertContains(self.client.get(reverse("panel:navigation")), 'value="Winter Gala"')

    def test_an_empty_box_or_the_built_in_name_stores_nothing(self):
        self.config.nav_labels = {"ball": "Winter Gala"}
        self.config.save()
        self.client.force_login(self.admin)
        self.rename(ball="", about="About MSS", polls="   ")
        self.config.refresh_from_db()
        self.assertEqual(self.config.nav_labels, {})
        self.assertEqual(navlinks.label("ball"), "Bridgemas Formal")

    def test_a_name_is_kept_to_one_short_line(self):
        self.client.force_login(self.admin)
        self.rename(polls="  Quick \n  votes  ")
        self.assertEqual(navlinks.label("polls"), "Quick votes")
        self.rename(polls="x" * (navlinks.LABEL_MAX + 1))
        self.assertEqual(navlinks.label("polls"), "Quick votes")

    def test_a_name_cannot_carry_markup(self):
        self.client.force_login(self.admin)
        self.rename(polls="<b>Polls</b>")
        self.assertContains(self.client.get(reverse("core:home")), "&lt;b&gt;Polls&lt;/b&gt;")

    def test_only_admins_rename_links(self):
        self.assertEqual(self.rename(ball="Nope").status_code, 302)
        self.client.force_login(self.member)
        self.assertEqual(self.rename(ball="Nope").status_code, 403)
        self.assertEqual(self.client.get(self.save_url).status_code, 403)
        self.assertEqual(navlinks.label("ball"), "Bridgemas Formal")

    def test_unknown_keys_in_the_stored_names_are_ignored(self):
        self.config.nav_labels = {"nonsense": "x", "ball": 7}
        self.config.save()
        self.assertEqual(navlinks.label("ball"), "7")
        self.assertNotIn("nonsense", navlinks.labels())
        self.assertEqual(self.client.get(reverse("core:home")).status_code, 200)


class BridgemasFormalTests(TestCase):
    def setUp(self):
        self.config = SiteConfig.get()
        self.admin = make_member("bf001", is_portal_admin=True)
        self.category = Category.objects.create(name="Socials", slug="bf-socials")

    def make(self, title):
        return Event.objects.create(
            title=title, category=self.category, created_by=self.admin, is_super=True,
            start=timezone.now() + datetime.timedelta(days=10),
        )

    def test_the_page_has_its_new_address_and_the_old_one_still_works(self):
        self.assertEqual(reverse("core:winter_ball"), "/bridgemas-formal/")
        response = self.client.get("/winter-ball/?from=poster")
        self.assertRedirects(response, "/bridgemas-formal/?from=poster")
        self.assertContains(self.client.get("/bridgemas-formal/"), "The Bridgemas Formal")

    def test_find_it_for_me_knows_the_new_name(self):
        event = self.make("MSS Bridgemas Formal 2026")
        self.assertEqual(ball.find_event(), event)

    def test_find_it_for_me_still_knows_the_old_name(self):
        event = self.make("MSS Winter Ball 2026")
        self.assertEqual(ball.find_event(), event)

    def test_find_it_for_me_follows_a_renamed_link(self):
        self.make("Quiz night")
        event = self.make("The Midwinter Gala")
        self.assertIsNone(ball.find_event())
        self.config.nav_labels = {"ball": "Midwinter Gala"}
        self.config.save()
        self.assertEqual(ball.find_event(), event)

    def test_the_upgrade_renames_wording_an_admin_already_edited(self):
        edited = TextBlock.objects.create(key="ball.title", text="The MSS Winter Ball")
        other = TextBlock.objects.create(key="home.heading", text="Winter Ball tickets are out")
        migration = import_module("core.migrations.0019_nav_labels_bridgemas_formal")
        migration.rename_in_page_text(apps, None)
        edited.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(edited.text, "The MSS Bridgemas Formal")
        self.assertEqual(other.text, "Winter Ball tickets are out")
