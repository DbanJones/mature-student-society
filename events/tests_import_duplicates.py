"""Rows that look like events already on the calendar: how they are found,
the page that shows them side by side, and overwriting, keeping or adding
as a different event."""

import datetime

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from events import importing
from events.models import RSVP, DraftEvent, Event, EventImport
from events.tests_import import LATER, SOON, ImportTestCase, csv_file, day
from notifications.models import Notification
from panel.models import AuditLog


def at(date, hour, minute=0):
    return timezone.make_aware(datetime.datetime.combine(date, datetime.time(hour, minute)))


class DuplicateTestCase(ImportTestCase):
    def setUp(self):
        super().setUp()
        self.quiz = Event.objects.create(
            title="Pub Quiz", category=self.pubs, start=at(SOON, 19), end=at(SOON, 21), location="The Mill",
            description="Teams of six.", capacity=30, created_by=self.admin,
        )

    def sheet(self, *rows, name="term-card.csv"):
        self.upload(csv_file([["Title", "Date", "Start", "End", "Tag", "Location", "Description", "Capacity"],
                              *rows], name))
        self.batch = EventImport.objects.get(file_name=name)
        self.dups = reverse("panel:event_import_duplicates", args=[self.batch.pk])
        self.resolve = reverse("panel:event_import_resolve", args=[self.batch.pk])
        return {draft.title: draft for draft in importing.review(list(self.batch.drafts.all()))}

    def choose(self, draft, choice, event=None, follow=True):
        return self.client.post(self.resolve, {
            "draft": draft.pk, "event": (event or draft.duplicate_of).pk, "choice": choice,
        }, follow=follow)


class FindingTests(DuplicateTestCase):
    def test_what_counts_as_a_possible_duplicate(self):
        Event.objects.create(title="Pub quiz", category=self.pubs, start=at(LATER, 19), created_by=self.admin,
                             is_cancelled=True)
        rows = self.sheet(
            ["pub quiz!", day(SOON), "19:00", "", "Pub Nights", "", "", ""],               # same title and time
            ["Pub Quiz at The Mill", day(SOON), "20:00", "", "Pub Nights", "", "", ""],   # similar, same day
            ["Book club", day(SOON), "19:00", "", "Walks", "", "", ""],                   # same time, other title
            ["Pub Quiz", day(SOON + datetime.timedelta(days=1)), "19:00", "", "Pub Nights", "", "", ""],  # next day
            ["Pub quiz", day(LATER), "19:00", "", "Pub Nights", "", "", ""],              # only a cancelled one
        )
        self.assertEqual((rows["pub quiz!"].duplicate_of, rows["pub quiz!"].duplicate_why),
                         (self.quiz, "The same title and time"))
        self.assertEqual(rows["Pub Quiz at The Mill"].duplicate_of, self.quiz)
        self.assertEqual(rows["Pub Quiz at The Mill"].duplicate_why, "A similar title on the same day, at 19:00")
        for title in ("Book club", "Pub Quiz", "Pub quiz"):
            self.assertIsNone(rows[title].duplicate_of, title)
        self.assertEqual(rows["Book club"].status, "ready")

    def test_titles_are_compared_without_case_or_punctuation(self):
        self.assertEqual(importing.title_likeness("Pub Quiz", "pub quiz!"), 1.0)
        self.assertEqual(importing.title_likeness("Pub night", "Pub night at The Eagle"), 0.9)
        self.assertGreater(importing.title_likeness("Christmas party", "Christmass party"), importing.SIMILAR)
        self.assertLess(importing.title_likeness("Book club", "Pub quiz"), importing.SIMILAR)

    def test_the_upload_page_points_to_the_duplicates_and_add_all_leaves_them(self):
        self.sheet(["Pub Quiz", day(SOON), "19:00", "", "Pub Nights", "", "", ""],
                   ["Walk", day(LATER), "10am", "", "Walks", "", "", ""])
        page = self.client.get(reverse("panel:event_import_batch", args=[self.batch.pk]))
        self.assertContains(page, "1 possible duplicate")
        self.assertContains(page, "Review the duplicates")
        self.assertContains(page, f'href="{self.dups}#row-2"')
        self.client.post(reverse("panel:event_import_action", args=[self.batch.pk]), {"action": "add_ready"})
        self.assertEqual(Event.objects.filter(title="Pub Quiz").count(), 1)  # the duplicate wasn't added
        self.assertTrue(Event.objects.filter(title="Walk").exists())


class ComparingTests(DuplicateTestCase):
    def test_the_page_shows_the_row_beside_the_event_with_the_differences(self):
        self.sheet(["Pub Quiz", day(SOON), "19:30", "", "Pub Nights", "The Eagle", "", ""])
        page = self.client.get(self.dups)
        self.assertContains(page, "Row 2: Pub Quiz")
        self.assertContains(page, "The same title on the same day, at 19:00")
        self.assertContains(page, "From the sheet")
        self.assertContains(page, "On the calendar now")
        self.assertContains(page, '<tr class="dup-differs">\n                <th scope="row">Where</th>')
        self.assertContains(page, "<td>The Eagle</td>")
        self.assertContains(page, "<td>The Mill</td>")
        # description, capacity, members only, official (the upload's setting) and host
        self.assertContains(page, "Not in the sheet", count=5)
        self.assertContains(page, "(no end given: overwriting keeps the event&#x27;s length)")
        self.assertContains(page, "Overwrite the calendar's event")
        self.assertContains(page, "Keep the calendar's event")
        self.assertContains(page, "add this as a new event")

    def test_only_admins(self):
        self.sheet(["Pub Quiz", day(SOON), "19:00", "", "Pub Nights", "", "", ""])
        draft = self.batch.drafts.get()
        member = Client()
        member.force_login(self.jess)
        self.assertEqual(member.get(self.dups).status_code, 403)
        self.assertEqual(member.post(self.resolve, {"draft": draft.pk, "event": self.quiz.pk,
                                                    "choice": "overwrite"}).status_code, 403)


class ChoosingTests(DuplicateTestCase):
    def test_overwriting_copies_what_the_sheet_says_and_keeps_the_rest(self):
        draft = self.sheet(["Pub Quiz (Christmas special)", day(SOON), "19:30", "", "Pub Nights", "The Eagle", "", "40"])[
            "Pub Quiz (Christmas special)"]
        slug = self.quiz.slug
        response = self.choose(draft, "overwrite")
        self.assertContains(response, "Overwrote 1 event on the calendar with the sheet&#x27;s details.")
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.title, "Pub Quiz (Christmas special)")
        self.assertEqual((self.quiz.start, self.quiz.end), (at(SOON, 19, 30), at(SOON, 21, 30)))  # kept its length
        self.assertEqual((self.quiz.location, self.quiz.capacity), ("The Eagle", 40))
        self.assertEqual(self.quiz.description, "Teams of six.")  # the sheet left it empty
        self.assertEqual(self.quiz.slug, slug)  # links to it still work
        draft.refresh_from_db()
        self.assertEqual((draft.outcome, draft.event, draft.matched_event), ("updated", self.quiz, self.quiz))
        self.assertEqual(Event.objects.count(), 1)
        self.assertTrue(AuditLog.objects.filter(action="overwrite_event_from_import").exists())
        page = self.client.get(reverse("panel:event_import_batch", args=[self.batch.pk]))
        self.assertContains(page, "Overwrote an event")

    def test_overwriting_works_like_an_edit_for_the_people_going(self):
        for n in range(3):
            member = User.objects.create_user(username=f"go{n}", first_name="G", last_name=str(n), email=f"go{n}@x.org",
                                              college="wolfson", mobile="+447700900000")
            RSVP.objects.create(event=self.quiz, user=member, status=RSVP.Status.GOING)
        draft = self.sheet(["Pub Quiz", day(SOON), "20:00", "", "", "", "", "2"])["Pub Quiz"]
        response = self.choose(draft, "overwrite")
        self.assertContains(response, "its capacity stays at 30: 3 are already going, more than the sheet&#x27;s 2")
        self.quiz.refresh_from_db()
        self.assertEqual((self.quiz.start, self.quiz.capacity, self.quiz.category), (at(SOON, 20), 30, self.pubs))
        self.assertEqual(RSVP.objects.filter(event=self.quiz, status=RSVP.Status.GOING).count(), 3)
        moved = Notification.objects.filter(text__contains="has moved")
        self.assertEqual(moved.count(), 3)

    def test_keeping_the_calendars_event_drops_the_row_and_can_be_undone(self):
        draft = self.sheet(["Pub Quiz", day(SOON), "19:00", "", "Pub Nights", "Somewhere else", "", ""])["Pub Quiz"]
        self.choose(draft, "keep")
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.location, "The Mill")
        draft.refresh_from_db()
        self.assertEqual((draft.outcome, draft.matched_event, draft.event), ("kept", self.quiz, None))
        action = reverse("panel:event_import_action", args=[self.batch.pk])
        self.client.post(action, {"action": "add_ready"})
        self.assertEqual(Event.objects.count(), 1)
        page = self.client.get(reverse("panel:event_import_batch", args=[self.batch.pk]))
        self.assertContains(page, "Kept the calendar's event")
        self.client.post(action, {"action": "reconsider", "draft": draft.pk})
        draft.refresh_from_db()
        self.assertEqual(draft.outcome, "")
        self.assertEqual(importing.review([draft])[0].status, "duplicate")

    def test_a_different_event_is_added_as_new(self):
        draft = self.sheet(["Pub Quiz", day(SOON), "21:30", "", "Pub Nights", "", "", ""])["Pub Quiz"]
        response = self.choose(draft, "different")
        self.assertContains(response, "Added 1 event as new.")
        self.assertEqual(Event.objects.filter(title="Pub Quiz").count(), 2)
        draft.refresh_from_db()
        self.assertEqual((draft.outcome, draft.different_from), ("added", self.quiz))

    def test_overwrite_all_and_keep_all(self):
        walk = Event.objects.create(title="Walk", category=self.walks, start=at(LATER, 10), created_by=self.admin)
        rows = self.sheet(["Pub Quiz", day(SOON), "19:00", "", "", "The Eagle", "", ""],
                          ["Walk", day(LATER), "10am", "1pm", "", "", "", ""])
        pairs = [f"{rows[title].pk}:{rows[title].duplicate_of.pk}" for title in ("Pub Quiz", "Walk")]
        page = self.client.get(self.dups)
        self.assertContains(page, "Overwrite them all")
        response = self.client.post(self.resolve, {"choice": "overwrite_all", "pair": pairs}, follow=True)
        self.assertContains(response, "Overwrote 2 events")
        self.assertRedirects(response, reverse("panel:event_import_batch", args=[self.batch.pk]))
        walk.refresh_from_db()
        self.quiz.refresh_from_db()
        self.assertEqual((walk.end, self.quiz.location), (at(LATER, 13), "The Eagle"))
        rows = self.sheet(["Walk", day(LATER), "10am", "2pm", "", "", "", ""], name="again.csv")
        self.client.post(self.resolve, {"choice": "keep_all", "pair": [f"{rows['Walk'].pk}:{walk.pk}"]})
        walk.refresh_from_db()
        self.assertEqual(walk.end, at(LATER, 13))

    def test_an_updated_term_card_can_be_uploaded_again(self):
        # The first upload goes on the calendar; a corrected copy of the same
        # sheet then finds those events, and "overwrite them all" applies it.
        Event.objects.all().delete()
        self.sheet(["Pub night", day(SOON), "19:30", "", "Pub Nights", "The Eagle", "", ""],
                   ["Walk", day(LATER), "10am", "", "Walks", "Silver Street", "", ""], name="v1.csv")
        self.client.post(reverse("panel:event_import_action", args=[self.batch.pk]), {"action": "add_ready"})
        rows = self.sheet(["Pub night", day(SOON), "19:30", "", "Pub Nights", "The Mill", "", ""],
                          ["Walk", day(LATER), "10am", "", "Walks", "Silver Street", "", ""], name="v2.csv")
        self.assertEqual({draft.status for draft in rows.values()}, {"duplicate"})
        pairs = [f"{draft.pk}:{draft.duplicate_of.pk}" for draft in rows.values()]
        self.client.post(self.resolve, {"choice": "overwrite_all", "pair": pairs})
        self.assertEqual(Event.objects.count(), 2)
        self.assertEqual(Event.objects.get(title="Pub night").location, "The Mill")

    def test_a_stale_page_changes_nothing(self):
        draft = self.sheet(["Pub Quiz", day(SOON), "19:00", "", "Pub Nights", "The Eagle", "", ""])["Pub Quiz"]
        other = Event.objects.create(title="Something else", category=self.walks, start=at(SOON, 9), created_by=self.admin)
        response = self.choose(draft, "overwrite", event=other)
        self.assertContains(response, "The calendar has changed since the page was shown")
        other.refresh_from_db()
        self.quiz.refresh_from_db()
        self.assertEqual((other.title, self.quiz.location), ("Something else", "The Mill"))
        self.choose(draft, "keep")
        response = self.choose(draft, "overwrite")
        self.assertContains(response, "has been dealt with already")

    def test_a_row_that_cant_be_read_cant_overwrite(self):
        draft = self.sheet(["Pub Quiz", day(SOON), "half seven", "", "Pub Nights", "The Eagle", "", ""])["Pub Quiz"]
        page = self.client.get(self.dups)
        self.assertContains(page, "To overwrite, first")
        self.assertContains(page, "the start time “half seven”")
        response = self.choose(draft, "overwrite")
        self.assertContains(response, "can&#x27;t overwrite the event yet")
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.location, "The Mill")

    def test_an_unknown_tag_doesnt_stop_an_overwrite(self):
        draft = self.sheet(["Pub Quiz", day(SOON), "19:00", "", "Knitting", "The Eagle", "", ""])["Pub Quiz"]
        self.choose(draft, "overwrite")
        self.quiz.refresh_from_db()
        self.assertEqual((self.quiz.location, self.quiz.category), ("The Eagle", self.pubs))
        self.assertEqual(DraftEvent.objects.get(pk=draft.pk).outcome, "updated")
