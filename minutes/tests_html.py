"""Agendas and minutes as HTML: tables, pasted documents, and everything
that reads the text (the pages, print, search and the history)."""

import datetime
from importlib import import_module

from django.apps import apps
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests import make_member
from minutes import html
from minutes.models import AgendaItem, Change, Meeting

FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}
TABLE = (
    "<p>Quotes received:</p>"
    "<table><thead><tr><th>Supplier</th><th>Price</th></tr></thead>"
    "<tbody><tr><td>Marquee Co</td><td>£400</td></tr><tr><td colspan=\"2\">Both include VAT</td></tr></tbody></table>"
)


class HtmlTestCase(TestCase):
    def setUp(self):
        self.admin = make_member("hx001", first_name="Ada", last_name="Admin", is_portal_admin=True)
        self.member = make_member("hx002", first_name="Mo", last_name="Member")
        self.client.force_login(self.admin)
        self.meeting = Meeting.objects.create(
            title="December committee", start=timezone.now() - datetime.timedelta(days=1), status="minutes",
        )
        self.item = AgendaItem.objects.create(meeting=self.meeting, position=1, title="Budget")

    def save(self, **fields):
        data = {"title": self.item.title, "kind": self.item.kind, "lead_text": "", "minutes_allotted": "",
                "notes": self.item.notes, "minutes": self.item.minutes, "decision": self.item.decision}
        data.update(fields)
        response = self.client.post(reverse("minutes:item_save", args=[self.item.pk]),
                                    {f"i{self.item.pk}-{k}": v for k, v in data.items()}, **FETCH)
        self.item.refresh_from_db()
        return response


class StoringTests(HtmlTestCase):
    def test_a_table_is_kept(self):
        self.assertEqual(self.save(minutes=TABLE).status_code, 200)
        self.assertIn("<table><thead><tr><th>Supplier</th>", self.item.minutes)
        self.assertIn('<td colspan="2">Both include VAT</td>', self.item.minutes)

    def test_anything_unsafe_or_styled_is_removed_and_the_words_kept(self):
        pasted = (
            '<p class="MsoNormal" style="color:red" onclick="alert(1)">Word <span style="font-size:20px">text</span></p>'
            '<script>alert(2)</script><style>p{}</style><iframe src="https://evil.example"></iframe>'
            '<img src="https://track.example/pixel.gif"><a href="javascript:alert(3)">bad link</a>'
            '<a href="https://example.org">good link</a><td colspan="9999">x</td>'
        )
        self.save(minutes=pasted)
        stored = self.item.minutes
        for gone in ("style=", "onclick", "class=", "<script", "alert(2)", "<style", "<iframe", "<img",
                     "javascript:", "colspan"):
            self.assertNotIn(gone, stored)
        self.assertIn("<p>Word text</p>", stored)
        self.assertIn('<a href="https://example.org">good link</a>', stored)
        self.assertIn("bad link", stored)

    def test_text_without_html_is_read_as_markdown_with_its_tables(self):
        self.save(minutes="Agreed:\n\n| Who | What |\n|---|---|\n| Jess | Book the room |")
        self.assertIn("<table>", self.item.minutes)
        self.assertIn("<td>Book the room</td>", self.item.minutes)

    def test_an_empty_box_stays_empty(self):
        self.save(minutes="<p><br></p>", notes="   ")
        self.assertEqual((self.item.minutes, self.item.notes), ("", ""))

    def test_a_box_cannot_be_enormous(self):
        response = self.save(minutes="<p>" + "x" * (html.MAX_HTML + 1) + "</p>")
        self.assertEqual(response.status_code, 400)
        self.assertIn("too long", response.json()["error"])


class ShowingTests(HtmlTestCase):
    def setUp(self):
        super().setUp()
        self.save(minutes=TABLE, decision="<p><strong>Hire</strong> Marquee Co.</p>")

    def test_the_meeting_page_edits_it_with_the_editor(self):
        page = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(page, "js/rich-editor.js")
        self.assertContains(page, "data-rich", count=3)
        self.client.post(reverse("minutes:meeting_status", args=[self.meeting.pk]), {"status": "approved"})
        page = self.client.get(self.meeting.get_absolute_url())
        self.assertNotContains(page, "js/rich-editor.js")  # locked: read only
        self.assertContains(page, "<th>Supplier</th>")
        self.assertContains(page, "<strong>Hire</strong> Marquee Co.")

    def test_print_and_the_members_copy_show_the_table(self):
        self.client.post(reverse("minutes:meeting_status", args=[self.meeting.pk]), {"status": "approved"})
        self.client.post(reverse("minutes:meeting_publish", args=[self.meeting.pk]))
        self.assertContains(self.client.get(reverse("minutes:print", args=[self.meeting.pk])), "<td>Marquee Co</td>")
        member = Client()
        member.force_login(self.member)
        page = member.get(reverse("minutes:published_meeting", args=[self.meeting.pk]))
        self.assertContains(page, "<td>Marquee Co</td>")
        self.assertContains(page, '<td colspan="2">Both include VAT</td>')

    def test_text_from_before_the_editor_opens_formatted(self):
        AgendaItem.objects.filter(pk=self.item.pk).update(notes="**Read** the quotes")
        page = self.client.get(self.meeting.get_absolute_url())
        self.assertContains(page, "&lt;p&gt;&lt;strong&gt;Read&lt;/strong&gt; the quotes&lt;/p&gt;")  # in the textarea


class ReadingTheWordsTests(HtmlTestCase):
    def test_plain_text_of_a_table_is_its_rows(self):
        self.assertEqual(html.plain_text(TABLE), "Quotes received:\nSupplier | Price\nMarquee Co | £400\nBoth include VAT")
        self.assertEqual(html.plain_text("Plain **markdown**"), "Plain **markdown**")
        self.assertEqual(html.plain_text("<p>Fish &amp; chips&nbsp;tonight</p>"), "Fish & chips tonight")

    def test_search_finds_words_in_a_table_and_not_in_its_tags(self):
        self.save(minutes=TABLE)
        response = self.client.get(reverse("minutes:search"), {"q": "marquee"})
        self.assertEqual([item.pk for item in response.context["items"]], [self.item.pk])
        self.assertContains(response, "<mark>Marquee</mark> Co | £400")
        self.assertNotContains(response, "&lt;td&gt;")
        response = self.client.get(reverse("minutes:search"), {"q": "thead"})  # a tag, not a word
        self.assertEqual(response.context["items"], [])

    def test_the_history_shows_words_and_notices_formatting_alone(self):
        self.save(minutes="<p>Agreed to hire a marquee.</p>")
        Change.objects.update(at=timezone.now() - datetime.timedelta(hours=1))
        self.save(minutes="<p>Agreed to hire a <strong>small</strong> marquee.</p>")
        Change.objects.filter(at__gte=timezone.now() - datetime.timedelta(minutes=5)).update(
            at=timezone.now() - datetime.timedelta(minutes=30))
        self.save(minutes="<p><em>Agreed to hire a small marquee.</em></p>")
        page = self.client.get(reverse("minutes:history", args=[self.meeting.pk]))
        self.assertContains(page, "Agreed to hire a small marquee.")
        self.assertNotContains(page, "&lt;strong&gt;")
        self.assertContains(page, "only the formatting changed")

    def test_the_upgrade_turns_markdown_into_html(self):
        AgendaItem.objects.filter(pk=self.item.pk).update(minutes="We **agreed**.", notes="<p>Already HTML</p>")
        migration = import_module("minutes.migrations.0002_text_as_html")
        migration.to_html(apps, None)
        self.item.refresh_from_db()
        self.assertEqual(self.item.minutes, "<p>We <strong>agreed</strong>.</p>")
        self.assertEqual(self.item.notes, "<p>Already HTML</p>")
