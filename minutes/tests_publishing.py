"""Committee minutes: @-tags, confidential items, publishing to members,
and the history of who changed what."""

import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests import make_member
from minutes import agenda, history
from minutes.models import Action, AgendaItem, Change, Meeting
from notifications.models import Notification
from panel.models import AuditLog

FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}


class Base(TestCase):
    def setUp(self):
        self.admin = make_member("pb001", first_name="Ada", last_name="Admin", is_portal_admin=True)
        self.jess = make_member("pb002", first_name="Jess", last_name="Jones", is_portal_admin=True)
        self.member = make_member("pb003", first_name="Mo", last_name="Member")
        self.van = make_member("pb004", first_name="Anna", last_name="van der Berg")
        self.client.force_login(self.admin)
        self.meeting = Meeting.objects.create(
            title="November committee", start=timezone.now() - datetime.timedelta(days=2), status="minutes",
        )
        self.open_item = AgendaItem.objects.create(
            meeting=self.meeting, position=1, title="Budget", notes="Committee background only",
            minutes="We compared two quotes.", decision="Hire the smaller marquee.",
        )
        self.secret = AgendaItem.objects.create(
            meeting=self.meeting, position=2, title="Complaint about a member", confidential=True,
            minutes="Private welfare details.", decision="Chair to speak to them.",
        )
        Action.objects.create(meeting=self.meeting, item=self.open_item, text="Confirm the booking",
                              owner=self.jess, owner_name="Jess Jones")
        self.secret_action = Action.objects.create(
            meeting=self.meeting, item=self.secret, text="Arrange the private conversation",
            owner=self.member, owner_name="Mo Member",
        )
        Action.objects.create(meeting=self.meeting, text="Circulate the next date")
        self.url = self.meeting.get_absolute_url()
        self.status = reverse("minutes:meeting_status", args=[self.meeting.pk])
        self.publish = reverse("minutes:meeting_publish", args=[self.meeting.pk])
        self.public = reverse("minutes:published_meeting", args=[self.meeting.pk])

    def item_post(self, item, **fields):
        data = {"title": item.title, "kind": item.kind, "lead_text": "", "minutes_allotted": "",
                "notes": item.notes, "minutes": item.minutes, "decision": item.decision}
        if item.confidential:
            data["confidential"] = "on"
        data.update(fields)
        return {f"i{item.pk}-{name}": value for name, value in data.items() if value is not None}

    def save_item(self, item, **fields):
        return self.client.post(reverse("minutes:item_save", args=[item.pk]), self.item_post(item, **fields), **FETCH)

    def approve_and_publish(self):
        self.client.post(self.status, {"status": "approved"})
        return self.client.post(self.publish)


class MentionTests(Base):
    def test_names_after_an_at_sign_become_the_owners(self):
        split = agenda.split_mentions
        self.assertEqual(split("@Jess Jones to book the room"), ("Book the room", [(self.jess, "Jess Jones")]))
        self.assertEqual(split("Book the room @jess"), ("Book the room", [(self.jess, "Jess Jones")]))
        self.assertEqual(split("Book the room @pb003"), ("Book the room", [(self.member, "Mo Member")]))
        self.assertEqual(split("@Anna van der Berg: send the form"), ("Send the form", [(self.van, "Anna van der Berg")]))
        self.assertEqual(split("Ask @Bursar about the deposit"), ("Ask about the deposit", [(None, "Bursar")]))
        self.assertEqual(split("No tags here"), ("No tags here", []))

    def test_two_tags_two_people_and_nobody_twice(self):
        text, people = agenda.split_mentions("@Jess Jones and @Ada Admin to draft the email, @jess")
        self.assertEqual(text, "Draft the email")
        self.assertEqual(people, [(self.jess, "Jess Jones"), (self.admin, "Ada Admin")])

    def test_an_email_address_is_not_a_tag(self):
        self.assertEqual(agenda.split_mentions("Write to treasurer@example.org"), ("Write to treasurer@example.org", []))

    def test_a_tagged_action_goes_to_each_person(self):
        add = reverse("minutes:action_add", args=[self.meeting.pk])
        self.client.post(add, {"text": "@Jess Jones @Mo Member bring the banner", "due": "2026-12-01",
                               "item": self.open_item.pk})
        made = Action.objects.filter(text="Bring the banner")
        self.assertEqual({a.owner for a in made}, {self.jess, self.member})
        self.assertTrue(all(a.item == self.open_item and a.due == datetime.date(2026, 12, 1) for a in made))
        self.client.post(add, {"text": "Nobody in particular"})
        self.assertEqual(Action.objects.get(text="Nobody in particular").owner_name, "")
        before = Action.objects.count()
        self.client.post(add, {"text": "@Jess Jones"})  # a tag with nothing to do
        self.assertEqual(Action.objects.count(), before)

    def test_the_page_offers_the_tagging_box(self):
        page = self.client.get(self.url)
        self.assertContains(page, "type @ to tag who will do it")
        self.assertContains(page, "data-mention")
        self.assertContains(page, '<option value="Jess Jones (pb002)">')


class ConfidentialTests(Base):
    def test_an_item_is_marked_confidential_from_its_editor(self):
        self.save_item(self.open_item, confidential="on")
        self.open_item.refresh_from_db()
        self.assertTrue(self.open_item.confidential)
        page = self.client.get(self.url)
        self.assertContains(page, 'class="card mm-item mm-confidential" id="item-%d"' % self.open_item.pk)

    def test_members_never_see_a_confidential_item_or_its_actions(self):
        self.approve_and_publish()
        self.client.force_login(self.member)
        page = self.client.get(self.public)
        self.assertContains(page, "We compared two quotes.")
        self.assertContains(page, "Hire the smaller marquee.")
        self.assertContains(page, "Confirm the booking")
        self.assertContains(page, "Circulate the next date")
        self.assertContains(page, "1 confidential item is not included")
        for hidden in ("Complaint about a member", "Private welfare details", "Chair to speak to them",
                       "Arrange the private conversation", "Committee background only"):
            self.assertNotContains(page, hidden)

    def test_the_owner_of_a_confidential_action_still_sees_it_on_their_dashboard(self):
        self.client.force_login(self.member)
        self.assertContains(self.client.get(reverse("dashboard:home")), "Arrange the private conversation")
        self.client.force_login(self.van)
        self.assertNotContains(self.client.get(reverse("dashboard:home")), "Arrange the private conversation")

    def test_print_view_has_a_committee_copy_and_a_members_copy(self):
        url = reverse("minutes:print", args=[self.meeting.pk])
        full = self.client.get(url)
        self.assertContains(full, "Private welfare details.")
        self.assertContains(full, "Confidential</span>")
        members = self.client.get(url + "?copy=members")
        self.assertNotContains(members, "Complaint about a member")
        self.assertNotContains(members, "Arrange the private conversation")
        self.assertContains(members, "Confidential items are not included in this copy.")
        self.assertContains(members, "We compared two quotes.")

    def test_a_confidential_item_stays_confidential_when_brought_back(self):
        self.secret.carry_over = True
        self.secret.save()
        later = Meeting.objects.create(title="December committee", start=timezone.now() + datetime.timedelta(days=20))
        agenda.build_agenda(later)
        self.assertTrue(later.items.get(title="Complaint about a member").confidential)


class PublishingTests(Base):
    def test_minutes_must_be_approved_before_they_are_published(self):
        self.assertEqual(self.client.post(self.publish).status_code, 403)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.public).status_code, 404)
        self.assertNotContains(self.client.get(reverse("minutes:published")), "November committee")

    def test_publishing_lets_every_logged_in_member_read_them(self):
        self.client.post(self.status, {"status": "approved"})
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.public).status_code, 404)  # approved is not yet published
        self.client.force_login(self.admin)
        response = self.client.post(self.publish)
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.meeting.refresh_from_db()
        self.assertTrue(self.meeting.is_published)
        self.assertEqual(self.meeting.published_by, self.admin)
        self.assertTrue(AuditLog.objects.filter(action="publish_minutes").exists())
        self.assertContains(self.client.get(self.url), "Unpublish")

        self.client.force_login(self.member)
        self.assertContains(self.client.get(reverse("minutes:published")), "November committee")
        self.assertEqual(self.client.get(self.public).status_code, 200)
        self.assertContains(self.client.get(reverse("core:home")), "Committee minutes</a>")
        self.client.logout()
        response = self.client.get(self.public)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    def test_members_are_told_once(self):
        self.approve_and_publish()
        note = Notification.objects.get(recipient=self.member)
        self.assertIn("November committee", note.text)
        self.assertEqual(note.url, self.public)
        self.assertEqual(Notification.objects.count(), 4)  # every member, the committee included
        self.client.post(self.publish, {"publish": "0"})
        self.client.post(self.publish)
        self.assertEqual(Notification.objects.count(), 4)

    def test_unpublishing_and_reopening_take_them_back(self):
        self.approve_and_publish()
        self.client.post(self.publish, {"publish": "0"})
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.public).status_code, 404)
        self.client.force_login(self.admin)
        self.client.post(self.publish)
        self.client.post(self.status, {"status": "minutes"})
        self.meeting.refresh_from_db()
        self.assertIsNone(self.meeting.published_at)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.public).status_code, 404)
        # Approving again does not publish again by itself.
        self.client.force_login(self.admin)
        self.client.post(self.status, {"status": "approved"})
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.public).status_code, 404)

    def test_only_admins_publish_and_members_reach_nothing_else(self):
        self.client.post(self.status, {"status": "approved"})
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(self.publish).status_code, 403)
        for name in ("meeting", "history", "print"):
            self.assertEqual(self.client.get(reverse(f"minutes:{name}", args=[self.meeting.pk])).status_code, 403)

    def test_the_meeting_page_shows_the_stage_and_the_next_step(self):
        page = self.client.get(self.url)
        self.assertContains(page, '<li class="now" aria-current="step">Minutes</li>')
        self.assertContains(page, "Approve and lock")
        self.client.post(self.status, {"status": "approved"})
        page = self.client.get(self.url)
        self.assertContains(page, "Publish to members")
        self.assertContains(page, "publishing leaves out the 1 confidential item")
        self.assertContains(page, "Preview what members see")


class HistoryTests(Base):
    def setUp(self):
        super().setUp()
        self.history = reverse("minutes:history", args=[self.meeting.pk])

    def test_an_edit_records_who_changed_which_box_and_the_words(self):
        self.save_item(self.open_item, minutes="We compared two quotes.\nThe cheaper one won.")
        change = Change.objects.get()
        self.assertEqual((change.user, change.user_name, change.field, change.item),
                         (self.admin, "Ada Admin", "minutes", self.open_item))
        self.assertEqual(change.before, "We compared two quotes.")
        self.open_item.refresh_from_db()
        self.assertEqual(self.open_item.updated_by, self.admin)
        page = self.client.get(self.history)
        self.assertContains(page, "<strong>Ada Admin</strong>")
        self.assertContains(page, "changed the minutes")
        self.assertContains(page, "The cheaper one won.")
        self.assertContains(self.client.get(self.url), "Last edited by Ada Admin")

    def test_a_run_of_typing_is_one_entry_and_two_people_are_two(self):
        for words in ("A", "A b", "A b c"):
            self.save_item(self.open_item, minutes=words)
        change = Change.objects.get()
        self.assertEqual((change.before, change.after), ("We compared two quotes.", "<p>A b c</p>"))
        self.client.force_login(self.jess)
        self.save_item(self.open_item, minutes="A b c d")
        self.assertEqual(Change.objects.count(), 2)
        self.assertEqual(Change.objects.first().user, self.jess)
        page = self.client.get(self.history + "?who=Jess+Jones")
        self.assertContains(page, "<strong>Jess Jones</strong>")
        self.assertNotContains(page, "<strong>Ada Admin</strong>")

    def test_an_old_entry_is_not_reopened(self):
        self.save_item(self.open_item, minutes="First")
        Change.objects.update(at=timezone.now() - history.FOLD - datetime.timedelta(minutes=1))
        self.save_item(self.open_item, minutes="Second")
        self.assertEqual(Change.objects.count(), 2)

    def test_saving_without_changing_anything_records_nothing(self):
        self.save_item(self.open_item)
        self.assertFalse(Change.objects.exists())
        self.open_item.refresh_from_db()
        self.assertIsNone(self.open_item.updated_by)
        self.save_item(self.open_item, minutes="Typed")
        self.save_item(self.open_item, minutes="We compared two quotes.")  # and put back
        self.assertFalse(Change.objects.exists())

    def test_each_box_is_its_own_entry(self):
        self.save_item(self.open_item, title="Budget 2027", decision="Hire the larger marquee.", confidential="on")
        self.assertEqual(set(Change.objects.values_list("field", flat=True)), {"title", "decision", "confidential"})
        title = Change.objects.get(field="title")
        self.assertEqual((title.before, title.after), ("Budget", "Budget 2027"))

    def test_everything_else_done_to_a_meeting_is_recorded_too(self):
        self.client.post(reverse("minutes:items_add", args=[self.meeting.pk]), {"lines": "Website"})
        website = self.meeting.items.get(title="Website")
        self.client.post(reverse("minutes:item_move", args=[website.pk]), {"direction": "up"})
        self.client.post(reverse("minutes:action_add", args=[self.meeting.pk]), {"text": "@Jess Jones test the form"})
        action = Action.objects.get(text="Test the form")
        self.client.force_login(self.jess)
        self.client.post(reverse("minutes:action_done", args=[action.pk]), {"status": "done"})
        self.client.force_login(self.admin)
        self.client.post(reverse("minutes:action_delete", args=[action.pk]))
        self.client.post(reverse("minutes:item_delete", args=[self.open_item.pk]))
        self.approve_and_publish()
        said = list(Change.objects.order_by("at", "pk").values_list("user_name", "what"))
        self.assertEqual(said, [
            ("Ada Admin", "Added the item"), ("Ada Admin", "Moved the item up"),
            ("Ada Admin", "Added an action"), ("Jess Jones", "Marked an action done"),
            ("Ada Admin", "Removed an action"), ("Ada Admin", "Removed the item"),
            ("Ada Admin", "Approved the minutes"),
            ("Ada Admin", "Published the minutes to members (1 confidential item left out)"),
        ])
        removed = Change.objects.get(what="Removed the item")
        self.assertEqual(removed.item_title, "Budget")
        self.assertIn("We compared two quotes.", removed.before)  # what was written can be read back

    def test_the_history_marks_confidential_edits_and_is_for_admins_only(self):
        self.save_item(self.secret, minutes="Private welfare details. More.")
        self.assertTrue(Change.objects.get().confidential)
        self.assertContains(self.client.get(self.history), "🔒 Confidential")
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.history).status_code, 403)

    def test_history_survives_the_editor_leaving(self):
        self.client.force_login(self.jess)
        self.save_item(self.open_item, minutes="Jess wrote this")
        self.jess.delete()
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.history), "<strong>Jess Jones</strong>")
