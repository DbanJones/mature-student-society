"""Importing events from a spreadsheet: reading it, the drafts it makes,
fixing them, and adding them to the calendar (Admin -> Events -> Import)."""

import datetime
import io
import zipfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests import make_member
from events import importing
from events.models import Category, DraftEvent, Event, EventImport
from panel.models import AuditLog

SOON = timezone.localdate() + datetime.timedelta(days=21)
LATER = SOON + datetime.timedelta(days=7)


def day(date):
    return date.strftime("%d/%m/%Y")


def csv_file(rows, name="term-card.csv"):
    text = "\n".join(",".join(f'"{cell}"' if "," in cell else cell for cell in row) for row in rows)
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


def xlsx_file(rows, name="term-card.xlsx"):
    """A minimal workbook. ``rows`` maps a row number to its cells; a number
    (int or float) is written as Excel writes numbers, so dates and times
    arrive as Excel's day counts and fractions."""
    def cell(ref, value):
        if value in ("", None):
            return ""
        if isinstance(value, (int, float)):
            return f'<c r="{ref}"><v>{value}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'

    body = "".join(
        f'<row r="{number}">' + "".join(cell(f"{chr(65 + c)}{number}", value) for c, value in enumerate(cells)) + "</row>"
        for number, cells in sorted(rows.items())
    )
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet '
             'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             f"<sheetData>{body}</sheetData></worksheet>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as book:
        book.writestr("xl/worksheets/sheet1.xml", sheet)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="application/octet-stream")


def excel_day(date):
    return (date - datetime.date(1899, 12, 30)).days


class ImportTestCase(TestCase):
    def setUp(self):
        self.admin = make_member("im001", first_name="Ada", last_name="Admin", is_portal_admin=True)
        self.jess = make_member("im002", first_name="Jess", last_name="Jones")
        self.pubs = Category.objects.create(name="Pub Nights", slug="pub-nights", emoji="🍺")
        self.walks = Category.objects.create(name="Walks", slug="walks", emoji="🥾")
        self.client.force_login(self.admin)
        self.url = reverse("panel:event_import")

    def upload(self, upload, follow=True, **options):
        data = {"file": upload, "official": "on"}
        data.update(options)
        return self.client.post(self.url, data, follow=follow)

    def drafts(self):
        return importing.review(list(DraftEvent.objects.select_related("category", "host")))

    def by_title(self):
        return {draft.title: draft for draft in self.drafts()}


class ReadingTests(ImportTestCase):
    def test_a_term_card_becomes_drafts(self):
        response = self.upload(csv_file([
            ["Michaelmas term card"],
            [],
            ["Event", "Date", "Time", "Where", "Category", "Details", "Places", "Members only", "Organiser"],
            ["Pub night", day(SOON), "7.30pm", "The Eagle, Bene't Street", "pub night", "All welcome", "", "no", "Jess Jones"],
            ["Week 4"],
            ["Grantchester walk", day(LATER), "10am-1pm", "Silver Street", "Walks", "Bring boots", "15", "yes", "Nobody Known"],
        ]))
        batch = EventImport.objects.get()
        self.assertRedirects(response, reverse("panel:event_import_batch", args=[batch.pk]))
        self.assertContains(response, "Read 2 events from term-card.csv")
        self.assertEqual(batch.columns["title"], "Event")
        self.assertEqual(batch.skipped, [{"row": 3 + 2, "text": "Week 4"}])
        drafts = self.by_title()
        pub, walk = drafts["Pub night"], drafts["Grantchester walk"]
        self.assertEqual((pub.row, walk.row), (4, 6))  # the sheet's own row numbers
        self.assertEqual(timezone.localtime(pub.start).replace(tzinfo=None),
                         datetime.datetime.combine(SOON, datetime.time(19, 30)))
        self.assertIsNone(pub.end)  # two hours, when it is added
        self.assertEqual((pub.category, pub.host, pub.members_only, pub.is_official), (self.pubs, self.jess, False, True))
        self.assertEqual(timezone.localtime(walk.end).time(), datetime.time(13, 0))
        self.assertEqual((walk.category, walk.capacity, walk.members_only, walk.host), (self.walks, 15, True, None))
        self.assertIn("No member called “Nobody Known”: whoever adds it will be the host.", walk.remarks)
        self.assertEqual((pub.status, walk.status), ("ready", "ready"))
        self.assertContains(response, "2 ready")
        self.assertTrue(AuditLog.objects.filter(action="import_events", target="term-card.csv").exists())

    def test_an_excel_workbook_with_its_own_dates_and_times(self):
        self.upload(xlsx_file({
            1: ["Title", "Date", "Start time", "End time", "Tag"],
            3: ["Quiz", excel_day(SOON), 0.8125, 0.9166666666666666, "Pub Nights"],  # a blank row 2
            4: ["Late one", excel_day(SOON) + 0.9583333333333334, "", "01:00", "Pub Nights"],
        }))
        drafts = self.by_title()
        quiz, late = drafts["Quiz"], drafts["Late one"]
        self.assertEqual(quiz.row, 3)
        self.assertEqual(timezone.localtime(quiz.start).replace(tzinfo=None), datetime.datetime.combine(SOON, datetime.time(19, 30)))
        self.assertEqual(timezone.localtime(quiz.end).time(), datetime.time(22, 0))
        self.assertEqual(timezone.localtime(late.start).time(), datetime.time(23, 0))
        self.assertEqual(timezone.localtime(late.end).date(), SOON + datetime.timedelta(days=1))
        self.assertIn("It ends after midnight, on the next day.", late.remarks)

    def test_what_the_sheet_doesnt_say_clearly_needs_attention(self):
        self.upload(csv_file([
            ["Title", "Date", "Start", "Tag"],
            ["No such tag", day(SOON), "19:00", "Knitting"],
            ["No time", day(SOON), "", "Walks"],
            ["Bad date", "31/02/2027", "19:00", "Walks"],
            ["No tag", day(SOON), "19:00", ""],
            ["Guess", day(LATER), "7:30", "Walks"],
        ]))
        drafts = self.by_title()
        self.assertEqual(drafts["No such tag"].problems, ["No tag called “Knitting”: choose one"])
        self.assertEqual(drafts["No time"].problems, ["No start time: the sheet gives only the date"])
        self.assertEqual(drafts["Bad date"].problems, ["There is no such date as “31/02/2027”"])
        self.assertEqual(drafts["No tag"].problems, ["No tag: choose one"])
        self.assertEqual(drafts["Guess"].status, "ready")
        self.assertEqual(timezone.localtime(drafts["Guess"].start).time(), datetime.time(19, 30))
        self.assertIn("Read “7:30” as the evening: add am if it's the morning.", drafts["Guess"].remarks)

    def test_a_default_tag_fills_empty_tag_cells_only(self):
        self.upload(csv_file([
            ["Title", "Date", "Start", "Tag"],
            ["Untagged", day(SOON), "19:00", ""],
            ["Typo", day(SOON), "20:00", "Wlaks"],
        ]), category=self.walks.pk)
        drafts = self.by_title()
        self.assertEqual(drafts["Untagged"].category, self.walks)
        self.assertIn("No tag called “Wlaks”: choose one", drafts["Typo"].problems)

    def test_sheets_the_site_cannot_use_are_explained(self):
        for rows, words in (
            ([["Name", "Email"], ["Ann", "ann@example.org"]], "find the headings"),
            ([["Title", "Location"], ["Quiz", "Hall"]], "no Date column"),
            ([["Title", "Date"]], "There are no events under the headings"),
        ):
            response = self.upload(csv_file(rows))
            self.assertContains(response, words)
        response = self.upload(SimpleUploadedFile("events.pdf", b"%PDF-1.4", content_type="application/pdf"))
        self.assertContains(response, "Upload an Excel workbook (.xlsx) or a CSV file.")
        rows = [["Title", "Date"]] + [[f"Event {n}", day(SOON)] for n in range(importing.MAX_ROWS + 1)]
        self.assertContains(self.upload(csv_file(rows)), f"more than {importing.MAX_ROWS} events")
        self.assertFalse(EventImport.objects.exists())

    def test_the_template_reads_back_as_ready_drafts(self):
        template = self.client.get(reverse("panel:event_import_template"))
        self.assertEqual(template["Content-Type"], "text/csv; charset=utf-8")
        content = template.content
        self.assertTrue(content.startswith("﻿".encode("utf-8")))  # Excel reads it as UTF-8
        self.upload(SimpleUploadedFile("template.csv", content, content_type="text/csv"))
        drafts = self.drafts()
        self.assertEqual(len(drafts), 2)
        self.assertEqual([draft.status for draft in drafts], ["ready", "ready"])

    def test_dates_and_times_in_their_usual_forms(self):
        today = datetime.date(2026, 12, 3)
        for text, expected in (
            ("12/12/2026", datetime.date(2026, 12, 12)), ("3/4/2027", datetime.date(2027, 4, 3)),
            ("4/13/2027", datetime.date(2027, 4, 13)), ("Sat 12 December 2026", datetime.date(2026, 12, 12)),
            ("12th Dec", datetime.date(2026, 12, 12)), ("5 Jan", datetime.date(2027, 1, 5)),
            ("2027-01-05", datetime.date(2027, 1, 5)), ("January 5, 2027", datetime.date(2027, 1, 5)),
            ("46393", datetime.date(2027, 1, 6)),
        ):
            self.assertEqual(importing.read_date(text, today)[0], expected, text)
        for text, start, end in (
            ("19:30", (19, 30), None), ("7.30pm", (19, 30), None), ("1930", (19, 30), None),
            ("7-9pm", (19, 0), (21, 0)), ("11am - 1pm", (11, 0), (13, 0)), ("19:00 to 21:30", (19, 0), (21, 30)),
            ("noon", (12, 0), None), ("0.75", (18, 0), None),
        ):
            got_start, got_end, _ = importing.read_times(text)
            self.assertEqual(got_start, datetime.time(*start), text)
            self.assertEqual(got_end, datetime.time(*end) if end else None, text)
        self.assertEqual(importing.read_times("25:00")[0], None)


class CheckingTests(ImportTestCase):
    def test_duplicates_in_the_sheet_on_the_calendar_and_in_an_earlier_upload(self):
        start = timezone.make_aware(datetime.datetime.combine(SOON, datetime.time(19, 0)))
        event = Event.objects.create(title="Quiz night", category=self.pubs, start=start, created_by=self.admin)
        rows = [["Title", "Date", "Start", "Tag"], ["Quiz Night", day(SOON), "19:00", "Pub Nights"],
                ["Walk", day(LATER), "10am", "Walks"], ["Walk", day(LATER), "10am", "Walks"]]
        self.upload(csv_file(rows, "first.csv"))
        first = self.drafts()
        self.assertEqual((first[0].status, first[0].problems), ("duplicate", []))
        self.assertEqual(first[0].duplicate_of, event)
        self.assertEqual(first[0].duplicate_why, "The same title and time")
        self.assertEqual(first[1].status, "ready")
        self.assertEqual(first[2].problems, ["The same as row 3: delete one of them"])
        self.upload(csv_file(rows, "again.csv"))
        again = importing.review(list(EventImport.objects.get(file_name="again.csv").drafts.all()))
        self.assertIn("Also in “first.csv”, row 3: delete one of them", again[1].problems)

    def test_a_start_in_the_past_needs_attention(self):
        self.upload(csv_file([["Title", "Date", "Start", "Tag"], ["Gone", "01/01/2020", "19:00", "Walks"]]))
        self.assertEqual(self.drafts()[0].problems, ["The start is in the past"])

    def test_drafts_are_nowhere_on_the_site_until_added(self):
        self.upload(csv_file([["Title", "Date", "Start", "Tag"], ["Secret draft", day(SOON), "19:00", "Walks"]]))
        self.assertFalse(Event.objects.exists())
        for page in (reverse("core:home"), reverse("events:calendar"), reverse("core:search") + "?q=Secret"):
            self.assertNotContains(self.client.get(page), "Secret draft")


class AddingTests(ImportTestCase):
    def setUp(self):
        super().setUp()
        self.upload(csv_file([
            ["Title", "Date", "Start", "End", "Tag", "Description", "Capacity", "Members only", "Host"],
            ["Pub night", day(SOON), "19:30", "", "Pub Nights", "All welcome", "", "", "Jess Jones"],
            ["Walk", day(LATER), "10am", "1pm", "Walks", "", "15", "yes", ""],
            ["Mystery", day(LATER), "19:00", "", "Knitting", "", "", "", ""],
        ]))
        self.batch = EventImport.objects.get()
        self.action = reverse("panel:event_import_action", args=[self.batch.pk])
        self.page = reverse("panel:event_import_batch", args=[self.batch.pk])

    def test_adding_the_ready_ones(self):
        response = self.client.post(self.action, {"action": "add_ready"}, follow=True)
        self.assertContains(response, "Added 2 events to the calendar.")
        pub = Event.objects.get(title="Pub night")
        self.assertEqual((pub.category, pub.host, pub.created_by, pub.is_official, pub.members_only),
                         (self.pubs, self.jess, self.admin, True, False))
        self.assertEqual(pub.end - pub.start, datetime.timedelta(hours=2))
        self.assertEqual(pub.description, "All welcome")
        walk = Event.objects.get(title="Walk")
        self.assertEqual((walk.host, walk.capacity, walk.members_only), (self.admin, 15, True))
        self.assertFalse(Event.objects.filter(title="Mystery").exists())
        self.assertEqual(DraftEvent.objects.get(title="Pub night").event, pub)
        self.assertContains(response, "On the calendar")
        self.assertContains(response, pub.get_absolute_url())
        self.assertTrue(AuditLog.objects.filter(action="add_imported_events").exists())
        # Pressing again adds nothing twice.
        self.client.post(self.action, {"action": "add_ready"})
        self.assertEqual(Event.objects.count(), 2)
        self.assertContains(self.client.get(reverse("events:calendar") + f"?y={SOON.year}&m={SOON.month}"), "Pub night")

    def test_ticked_rows_get_a_tag_then_go_on_the_calendar(self):
        mystery = DraftEvent.objects.get(title="Mystery")
        self.client.post(self.action, {"action": "tag", "tag": self.walks.pk, "ids": [mystery.pk]})
        mystery.refresh_from_db()
        self.assertEqual((mystery.category, mystery.issues), (self.walks, {}))
        response = self.client.post(self.action, {"action": "add", "ids": [mystery.pk]}, follow=True)
        self.assertContains(response, "Added 1 event to the calendar.")
        self.assertTrue(Event.objects.filter(title="Mystery", category=self.walks).exists())
        self.assertEqual(Event.objects.count(), 1)  # only the ticked one

    def test_a_row_that_needs_attention_stays_a_draft(self):
        mystery = DraftEvent.objects.get(title="Mystery")
        response = self.client.post(self.action, {"action": "add", "ids": [mystery.pk]}, follow=True)
        self.assertContains(response, "1 row still need attention")
        self.assertFalse(Event.objects.exists())

    def test_fixing_a_row_by_hand_then_adding_it(self):
        mystery = DraftEvent.objects.get(title="Mystery")
        url = reverse("panel:draft_edit", args=[mystery.pk])
        page = self.client.get(url)
        self.assertContains(page, "No tag called “Knitting”: choose one")
        start = (LATER.strftime("%Y-%m-%d")) + "T19:00"
        response = self.client.post(url, {"title": "Knitting circle", "category": self.walks.pk, "start": start,
                                          "end": (LATER.strftime("%Y-%m-%d")) + "T18:00"})
        self.assertContains(response, "The end must be after the start.")
        response = self.client.post(url, {"title": "Knitting circle", "category": self.walks.pk, "start": start,
                                          "end": "", "then": "add"}, follow=True)
        self.assertContains(response, "Saved, and “Knitting circle” is on the calendar.")
        mystery.refresh_from_db()
        self.assertEqual(mystery.event.title, "Knitting circle")
        self.assertEqual(mystery.issues, {})
        self.assertRedirects(self.client.get(url), mystery.event.get_absolute_url())

    def test_deleting_rows_and_the_upload(self):
        mystery = DraftEvent.objects.get(title="Mystery")
        self.client.post(self.action, {"action": "delete", "ids": [mystery.pk]})
        self.assertFalse(DraftEvent.objects.filter(pk=mystery.pk).exists())
        self.client.post(self.action, {"action": "add_ready"})
        response = self.client.post(self.action, {"action": "delete_upload"}, follow=True)
        self.assertRedirects(response, self.url)
        self.assertFalse(EventImport.objects.exists())
        self.assertEqual(Event.objects.count(), 2)  # what was added stays on the calendar

    def test_an_added_event_deleted_later_can_be_added_again(self):
        self.client.post(self.action, {"action": "add_ready"})
        Event.objects.get(title="Walk").delete()
        page = self.client.get(self.page)
        self.assertContains(page, "Its event was deleted from the calendar.")
        self.client.post(self.action, {"action": "add_ready"})
        self.assertTrue(Event.objects.filter(title="Walk").exists())

    def test_only_admins(self):
        draft = DraftEvent.objects.first()
        member = Client()
        member.force_login(self.jess)
        for url in (self.url, self.page, reverse("panel:event_import_template"), reverse("panel:draft_edit", args=[draft.pk])):
            self.assertEqual(member.get(url).status_code, 403, url)
        self.assertEqual(member.post(self.action, {"action": "add_ready"}).status_code, 403)
        self.assertEqual(Client().get(self.url).status_code, 302)
        self.assertFalse(Event.objects.exists())

    def test_the_events_tab_offers_the_import(self):
        self.assertContains(self.client.get(reverse("panel:events")), f'href="{self.url}"')
