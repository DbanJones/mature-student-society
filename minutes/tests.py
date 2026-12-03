"""Committee meetings: building an agenda, editing it, taking minutes,
actions, and searching the record."""

import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests import make_member
from minutes import agenda
from minutes.models import Action, AgendaItem, Meeting, MinutesSettings
from panel.models import AuditLog

FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}


class MinutesTestCase(TestCase):
    def setUp(self):
        self.admin = make_member("mm001", first_name="Ada", last_name="Admin", is_portal_admin=True)
        self.jess = make_member("mm002", first_name="Jess", last_name="Jones", is_portal_admin=True)
        self.member = make_member("mm003", first_name="Mo", last_name="Member")
        self.client.force_login(self.admin)

    def meeting(self, days=7, start_from="standing", **extra):
        meeting = Meeting.objects.create(
            title=extra.pop("title", "Committee meeting"),
            start=timezone.now() + datetime.timedelta(days=days), **extra,
        )
        agenda.build_agenda(meeting, start_from)
        return meeting

    def titles(self, meeting):
        return list(meeting.items.values_list("title", flat=True))

    def item_post(self, item, **fields):
        data = {"title": item.title, "kind": item.kind, "lead_text": "", "minutes_allotted": "",
                "notes": "", "minutes": "", "decision": ""}
        data.update(fields)
        return {f"i{item.pk}-{name}": value for name, value in data.items()}


class AccessTests(MinutesTestCase):
    def test_only_admins_reach_the_committee_section(self):
        meeting = self.meeting()
        pages = [
            reverse("minutes:meetings"), reverse("minutes:search"), reverse("minutes:actions"),
            meeting.get_absolute_url(), reverse("minutes:print", args=[meeting.pk]),
            reverse("minutes:meeting_edit", args=[meeting.pk]),
        ]
        for page in pages:
            self.assertEqual(self.client.get(page).status_code, 200, page)
        self.client.force_login(self.member)
        for page in pages:
            self.assertEqual(self.client.get(page).status_code, 403, page)
        self.client.logout()
        for page in pages:
            self.assertEqual(self.client.get(page).status_code, 302, page)

    def test_the_panel_has_a_committee_tab(self):
        response = self.client.get(reverse("panel:home"))
        self.assertContains(response, f'href="{reverse("minutes:meetings")}"')
        Action.objects.create(
            meeting=self.meeting(days=-7), text="Late", due=timezone.localdate() - datetime.timedelta(days=1),
        )
        response = self.client.get(reverse("panel:home"))
        self.assertContains(response, 'Committee<span class="nav-badge">1</span>')


class QuickAgendaTests(MinutesTestCase):
    def test_a_new_meeting_starts_with_the_standing_agenda(self):
        response = self.client.post(reverse("minutes:meetings"), {
            "title": "Committee meeting", "start": "2026-12-01T18:00", "location": "Wolfson", "start_from": "standing",
        })
        meeting = Meeting.objects.get()
        self.assertRedirects(response, meeting.get_absolute_url())
        self.assertEqual(self.titles(meeting), [
            "Apologies", "Minutes of the last meeting", "Matters arising and open actions",
            "Any other business", "Date of the next meeting",
        ])
        self.assertEqual(meeting.items.first().minutes_allotted, 2)
        self.assertTrue(all(item.kind == "standing" for item in meeting.items.all()))
        self.assertTrue(AuditLog.objects.filter(action="create_meeting").exists())

    def test_the_standing_agenda_can_be_changed(self):
        self.client.post(reverse("minutes:standing"), {
            "standing_items": "Welcome | 1\n...\nTreasurer's report | Jess | 10\nAOB",
        })
        meeting = self.meeting()
        self.assertEqual(self.titles(meeting), ["Welcome", "Treasurer's report", "AOB"])
        report = meeting.items.get(title="Treasurer's report")
        self.assertEqual((report.lead, report.lead_name, report.minutes_allotted), (self.jess, "Jess Jones", 10))

    def test_items_marked_to_come_back_are_on_the_next_agenda(self):
        last = self.meeting(days=-14)
        AgendaItem.objects.create(
            meeting=last, position=9, title="Freshers' stall", notes="Quote attached", minutes="Deferred",
            carry_over=True, lead=self.jess, lead_name="Jess Jones",
        )
        AgendaItem.objects.create(meeting=last, position=10, title="One-off", carry_over=False)
        meeting = self.meeting()
        self.assertEqual(self.titles(meeting), [
            "Apologies", "Minutes of the last meeting", "Matters arising and open actions",
            "Freshers' stall", "Any other business", "Date of the next meeting",
        ])
        back = meeting.items.get(title="Freshers' stall")
        self.assertEqual((back.notes, back.minutes, back.lead), ("Quote attached", "", self.jess))
        self.assertEqual(back.carried_from.meeting, last)
        self.assertContains(self.client.get(meeting.get_absolute_url()), "Brought back")

    def test_copying_the_last_agenda_and_starting_blank(self):
        last = self.meeting(days=-14)
        agenda.add_lines(last, "Budget | 15")
        last.items.filter(title="Budget").update(minutes="Private words")
        copied = self.meeting(start_from="copy")
        self.assertEqual(self.titles(copied), self.titles(last))
        self.assertEqual(copied.items.get(title="Budget").minutes, "")
        self.assertEqual(self.titles(self.meeting(days=9, start_from="blank")), [])

    def test_typed_lines_go_above_the_closing_items(self):
        meeting = self.meeting()
        response = self.client.post(reverse("minutes:items_add", args=[meeting.pk]), {
            "lines": "Budget for the formal | Jess | 15\n\n- Website | 10 min\n3. Garden party | Nobody Known",
        })
        self.assertRedirects(response, meeting.get_absolute_url() + "#add", fetch_redirect_response=False)
        self.assertEqual(self.titles(meeting), [
            "Apologies", "Minutes of the last meeting", "Matters arising and open actions",
            "Budget for the formal", "Website", "Garden party",
            "Any other business", "Date of the next meeting",
        ])
        self.assertEqual(list(meeting.items.values_list("position", flat=True)), list(range(1, 9)))
        budget = meeting.items.get(title="Budget for the formal")
        self.assertEqual((budget.lead, budget.minutes_allotted, budget.kind), (self.jess, 15, "discussion"))
        self.assertEqual(meeting.items.get(title="Website").minutes_allotted, 10)
        party = meeting.items.get(title="Garden party")
        self.assertEqual((party.lead, party.lead_name), (None, "Nobody Known"))
        self.assertContains(self.client.get(meeting.get_absolute_url()), "49 min planned")

    def test_an_empty_box_adds_nothing(self):
        meeting = self.meeting(start_from="blank")
        self.client.post(reverse("minutes:items_add", args=[meeting.pk]), {"lines": "  \n | 5"})
        self.assertEqual(meeting.items.count(), 0)

    def test_a_name_is_only_matched_when_it_is_unmistakable(self):
        make_member("mm009", first_name="Jess", last_name="Other", is_portal_admin=True)
        self.assertEqual(agenda.resolve_person("Jess"), (None, "Jess"))
        self.assertEqual(agenda.resolve_person("jess jones"), (self.jess, "Jess Jones"))
        self.assertEqual(agenda.resolve_person("Jess Jones (mm002)"), (self.jess, "Jess Jones"))
        self.assertEqual(agenda.resolve_person("Mo"), (None, "Mo"))  # a first name alone only finds the committee
        self.assertEqual(agenda.resolve_person("Someone (nobody)"), (None, "Someone (nobody)"))


class EditingTests(MinutesTestCase):
    def setUp(self):
        super().setUp()
        self.meeting_ = self.meeting()
        agenda.add_lines(self.meeting_, "Budget")
        self.item = self.meeting_.items.get(title="Budget")
        self.save_url = reverse("minutes:item_save", args=[self.item.pk])

    def test_the_page_has_an_editor_for_every_item(self):
        response = self.client.get(self.meeting_.get_absolute_url())
        for item in self.meeting_.items.all():
            self.assertContains(response, f'action="{reverse("minutes:item_save", args=[item.pk])}"')
        self.assertContains(response, 'value="Ada Admin (mm001)"')  # the pick-list of people
        self.assertContains(response, "js/minutes.js")
        self.assertNotContains(response, '<details class="card mm-item" id="item-%d" open' % self.item.pk)

    def test_an_item_saves_as_it_is_typed(self):
        response = self.client.post(self.save_url, self.item_post(
            self.item, title="Budget 2027", lead_text="Jess Jones (mm002)", minutes_allotted="20",
            kind="decision", notes="See the sheet", minutes="Agreed in principle.",
            decision="Spend up to £400.", carry_over="on",
        ), **FETCH)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.item.refresh_from_db()
        self.assertEqual(
            (self.item.title, self.item.lead, self.item.minutes_allotted, self.item.kind, self.item.carry_over),
            ("Budget 2027", self.jess, 20, "decision", True),
        )
        self.assertEqual((self.item.notes, self.item.minutes, self.item.decision),
                         ("<p>See the sheet</p>", "<p>Agreed in principle.</p>", "<p>Spend up to £400.</p>"))

    def test_a_bad_save_says_why_and_keeps_the_old_words(self):
        response = self.client.post(self.save_url, self.item_post(self.item, title=""), **FETCH)
        self.assertEqual(response.status_code, 400)
        self.assertIn("title", response.json()["error"])
        self.item.refresh_from_db()
        self.assertEqual(self.item.title, "Budget")

    def test_the_save_button_works_without_the_script(self):
        response = self.client.post(self.save_url, self.item_post(self.item, minutes="Typed, then Save pressed"))
        self.assertRedirects(response, f"{self.meeting_.get_absolute_url()}#item-{self.item.pk}",
                             fetch_redirect_response=False)
        self.item.refresh_from_db()
        self.assertEqual(self.item.minutes, "<p>Typed, then Save pressed</p>")

    def test_items_move_up_and_down_and_can_be_removed(self):
        move = reverse("minutes:item_move", args=[self.item.pk])
        self.client.post(move, {"direction": "up"})
        self.assertEqual(self.titles(self.meeting_)[2:4], ["Budget", "Matters arising and open actions"])
        self.client.post(move, {"direction": "down"})
        self.client.post(move, {"direction": "down"})
        self.assertEqual(self.titles(self.meeting_)[3:5], ["Any other business", "Budget"])
        action = Action.objects.create(meeting=self.meeting_, item=self.item, text="Keep me")
        self.client.post(reverse("minutes:item_delete", args=[self.item.pk]))
        self.assertNotIn("Budget", self.titles(self.meeting_))
        action.refresh_from_db()
        self.assertIsNone(action.item)

    def test_details_and_attendance(self):
        url = reverse("minutes:meeting_edit", args=[self.meeting_.pk])
        response = self.client.get(url)
        self.assertContains(response, "Jess Jones")
        self.assertNotContains(response, "Mo Member</label>")  # only the committee is listed to tick
        self.client.post(url, {
            "title": "November committee", "kind": "committee", "start": "2026-11-20T18:30",
            "location": "Zoom", "chair_text": "Ada Admin (mm001)", "attendees": [self.admin.pk, self.jess.pk],
            "also_present": "Sam (guest)", "apologies": "Lee",
        })
        self.meeting_.refresh_from_db()
        self.assertEqual((self.meeting_.title, self.meeting_.chair, self.meeting_.apologies),
                         ("November committee", self.admin, "Lee"))
        self.assertEqual(self.meeting_.attendees.count(), 2)
        self.assertEqual(timezone.localtime(self.meeting_.start).hour, 18)
        page = self.client.get(self.meeting_.get_absolute_url())
        self.assertContains(page, "Present: Ada Admin, Jess Jones, Sam (guest).")

    def test_approved_minutes_are_locked_until_reopened(self):
        status = reverse("minutes:meeting_status", args=[self.meeting_.pk])
        self.client.post(status, {"status": "minutes"})
        self.assertContains(self.client.get(self.meeting_.get_absolute_url()),
                            '<details class="card mm-item" id="item-%d" open' % self.item.pk)
        self.client.post(self.save_url, self.item_post(self.item, minutes="**Carried** unanimously."))
        self.client.post(status, {"status": "approved"})
        page = self.client.get(self.meeting_.get_absolute_url())
        self.assertContains(page, "<strong>Carried</strong> unanimously.")
        self.assertNotContains(page, self.save_url)
        response = self.client.post(self.save_url, self.item_post(self.item, minutes="Rewritten"), **FETCH)
        self.assertEqual(response.status_code, 403)
        for name, args in (("items_add", [self.meeting_.pk]), ("action_add", [self.meeting_.pk]),
                           ("item_delete", [self.item.pk]), ("item_move", [self.item.pk]),
                           ("meeting_edit", [self.meeting_.pk])):
            self.assertEqual(self.client.post(reverse(f"minutes:{name}", args=args), {"lines": "x", "text": "x"}).status_code, 403, name)
        self.item.refresh_from_db()
        self.assertEqual(self.item.minutes, "<p><strong>Carried</strong> unanimously.</p>")
        self.client.post(status, {"status": "minutes"})
        self.assertEqual(self.client.post(self.save_url, self.item_post(self.item, minutes="Fixed"), **FETCH).status_code, 200)

    def test_what_is_typed_cannot_run_as_script(self):
        self.client.post(self.save_url, self.item_post(
            self.item, title="<script>alert(1)</script>", minutes="<script>alert(2)</script>ok",
        ))
        self.client.post(reverse("minutes:meeting_status", args=[self.meeting_.pk]), {"status": "approved"})
        for page in (self.meeting_.get_absolute_url(), reverse("minutes:print", args=[self.meeting_.pk]),
                     reverse("minutes:search") + "?q=alert"):
            body = self.client.get(page).content.decode()
            self.assertNotIn("<script>alert", body, page)

    def test_print_view_shows_the_agenda_then_the_minutes(self):
        url = reverse("minutes:print", args=[self.meeting_.pk])
        self.client.post(self.save_url, self.item_post(self.item, notes="Background here", minutes="Discussed at length"))
        page = self.client.get(url)
        self.assertContains(page, "Committee meeting: agenda")
        self.assertContains(page, "Background here")
        self.assertNotContains(page, "Discussed at length")
        self.client.post(reverse("minutes:meeting_status", args=[self.meeting_.pk]), {"status": "minutes"})
        page = self.client.get(url)
        self.assertContains(page, "minutes (draft)")
        self.assertContains(page, "Discussed at length")
        self.assertNotContains(self.client.get(url + "?as=agenda"), "Discussed at length")

    def test_deleting_a_meeting(self):
        self.client.post(reverse("minutes:meeting_delete", args=[self.meeting_.pk]))
        self.assertFalse(Meeting.objects.exists())
        self.assertTrue(AuditLog.objects.filter(action="delete_meeting").exists())


class ActionTests(MinutesTestCase):
    def setUp(self):
        super().setUp()
        self.meeting_ = self.meeting(days=-3)
        self.item = self.meeting_.items.first()
        self.add = reverse("minutes:action_add", args=[self.meeting_.pk])

    def add_action(self, text="Book the room", who="Mo Member", **fields):
        data = {"text": f"{text} @{who}" if who else text, "due": "", "item": self.item.pk}
        data.update(fields)
        self.client.post(self.add, data)
        return Action.objects.order_by("-pk").first()

    def test_an_action_is_tagged_to_a_member_under_its_item(self):
        action = self.add_action(due="2026-12-05")
        self.assertEqual((action.owner, action.owner_name, action.item, action.due),
                         (self.member, "Mo Member", self.item, datetime.date(2026, 12, 5)))
        page = self.client.get(self.meeting_.get_absolute_url())
        self.assertContains(page, "Book the room")
        self.assertContains(page, "<strong>Mo Member</strong>")

    def test_someone_without_an_account_can_still_be_named(self):
        action = self.add_action(who="Bursar", item="")
        self.assertEqual((action.owner, action.owner_name, action.item), (None, "Bursar", None))
        self.assertContains(self.client.get(self.meeting_.get_absolute_url()), "(no account)")

    def test_the_owner_sees_and_ticks_off_their_action_on_the_dashboard(self):
        action = self.add_action(due=str(timezone.localdate() - datetime.timedelta(days=2)))
        self.client.force_login(self.member)
        dashboard = self.client.get(reverse("dashboard:home"))
        self.assertContains(dashboard, "Book the room")
        self.assertContains(dashboard, "overdue,")
        response = self.client.post(reverse("minutes:action_done", args=[action.pk]),
                                    {"status": "done", "next": reverse("dashboard:home")})
        self.assertRedirects(response, reverse("dashboard:home"), fetch_redirect_response=False)
        action.refresh_from_db()
        self.assertEqual(action.status, "done")
        self.assertIsNotNone(action.done_at)
        self.assertContains(self.client.get(reverse("dashboard:home")), "Done: Book the room")
        self.assertNotContains(self.client.get(reverse("dashboard:home")), "Book the room")

    def test_a_member_cannot_touch_someone_elses_action_or_drop_their_own(self):
        other = self.add_action(who="Jess Jones")
        mine = self.add_action()
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(reverse("minutes:action_done", args=[other.pk])).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("minutes:action_done", args=[mine.pk]), {"status": "dropped"}).status_code, 403)
        self.assertNotContains(self.client.get(reverse("dashboard:home")), "Jess Jones")
        response = self.client.post(reverse("minutes:action_done", args=[mine.pk]),
                                    {"status": "done", "next": "https://evil.example/"})
        self.assertRedirects(response, reverse("dashboard:home"), fetch_redirect_response=False)

    def test_open_actions_show_as_matters_arising_at_the_next_meeting(self):
        self.add_action()
        done = self.add_action(text="Already sorted")
        done.set_status("done")
        page = self.client.get(self.meeting().get_absolute_url())
        self.assertContains(page, "1 action still open from earlier meetings")
        self.assertContains(page, "Book the room")
        self.assertNotContains(page, "Already sorted")

    def test_the_actions_page_groups_by_person_and_filters(self):
        self.add_action()
        self.add_action(text="Chase the invoice", who="Jess Jones",
                        due=str(timezone.localdate() - datetime.timedelta(days=1)))
        dropped = self.add_action(text="Old idea")
        self.client.post(reverse("minutes:action_done", args=[dropped.pk]), {"status": "dropped"})
        url = reverse("minutes:actions")
        page = self.client.get(url)
        self.assertContains(page, "Book the room")
        self.assertContains(page, "Chase the invoice")
        self.assertNotContains(page, "Old idea")
        self.assertContains(page, "<h2>Jess Jones")
        page = self.client.get(url, {"status": "overdue"})
        self.assertContains(page, "Chase the invoice")
        self.assertNotContains(page, "Book the room")
        page = self.client.get(url, {"status": "all", "person": "Mo Member (mm003)"})
        self.assertContains(page, "Old idea")
        self.assertNotContains(page, "Chase the invoice")

    def test_deleting_the_owners_account_keeps_their_name_on_the_record(self):
        action = self.add_action()
        self.member.delete()
        action.refresh_from_db()
        self.assertEqual((action.owner, action.owner_name), (None, "Mo Member"))


class SearchTests(MinutesTestCase):
    def setUp(self):
        super().setUp()
        self.old = self.meeting(days=-400, title="Meeting of last year", start_from="blank")
        self.recent = self.meeting(days=-5, title="November meeting", start_from="blank")
        agm = self.meeting(days=-30, title="The AGM", start_from="blank", kind="agm")
        self.budget = AgendaItem.objects.create(
            meeting=self.recent, position=1, title="Budget", lead=self.jess, lead_name="Jess Jones",
            minutes="We went through the marquee quote line by line and found the catering cost too high.",
            decision="Hire the smaller marquee.",
        )
        AgendaItem.objects.create(meeting=self.old, position=1, title="Budget", notes="Last year's marquee was free")
        AgendaItem.objects.create(meeting=agm, position=1, title="Elections", decision="Ada elected president.")
        AgendaItem.objects.create(meeting=self.recent, position=2, title="Website", minutes="No change.")
        Action.objects.create(meeting=self.recent, item=self.budget, text="Get a second marquee quote",
                              owner=self.jess, owner_name="Jess Jones")
        Action.objects.create(meeting=self.recent, text="Update the website banner", owner=self.admin, owner_name="Ada Admin")
        self.url = reverse("minutes:search")

    def found(self, **query):
        response = self.client.get(self.url, query)
        return [item.pk for item in response.context["items"]], [a.text for a in response.context["actions"]], response

    def test_words_are_found_in_items_and_actions_with_the_place_marked(self):
        items, actions, response = self.found(q="marquee")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0], self.budget.pk)  # newest meeting first
        self.assertEqual(actions, ["Get a second marquee quote"])
        self.assertContains(response, "<mark>marquee</mark>")
        self.assertContains(response, f'{self.recent.get_absolute_url()}#item-{self.budget.pk}')

    def test_every_word_must_be_there(self):
        items, actions, _ = self.found(q="marquee catering")
        self.assertEqual((items, actions), ([self.budget.pk], []))
        self.assertEqual(self.found(q="marquee unicorn")[:2], ([], []))

    def test_filters_narrow_by_person_kind_year_and_what(self):
        items, actions, _ = self.found(person="Jess Jones (mm002)")
        self.assertEqual((items, actions), ([self.budget.pk], ["Get a second marquee quote"]))
        items, _, response = self.found(what="decisions")
        self.assertEqual(len(items), 2)
        self.assertEqual(response.context["actions"], [])
        self.assertContains(response, "Ada elected president.")
        items, _, _ = self.found(kind="agm")
        self.assertEqual(len(items), 1)
        this_year = agenda.academic_year_of(timezone.localtime(self.recent.start).date())
        last_year = agenda.academic_year_of(timezone.localtime(self.old.start).date())
        self.assertNotEqual(this_year, last_year)
        items, _, _ = self.found(q="budget", year=last_year)
        self.assertEqual(len(items), 1)
        self.assertEqual(self.found(what="actions", q="website")[:2], ([], ["Update the website banner"]))

    def test_an_empty_search_shows_the_form_and_no_results(self):
        response = self.client.get(self.url)
        self.assertFalse(response.context["asked"])
        self.assertContains(response, "Everything we decided")

    def test_the_meetings_page_lists_meetings_and_filters_by_year(self):
        url = reverse("minutes:meetings")
        page = self.client.get(url)
        self.assertContains(page, "November meeting")
        self.assertContains(page, "Meeting of last year")
        last_year = agenda.academic_year_of(timezone.localtime(self.old.start).date())
        page = self.client.get(url, {"year": last_year})
        self.assertNotContains(page, "November meeting")
        self.assertContains(page, "Meeting of last year")

    def test_an_item_links_to_the_same_topic_at_other_meetings(self):
        page = self.client.get(self.recent.get_absolute_url())
        self.assertContains(page, f'{self.url}?q=Budget&amp;what=items')


class SettingsTests(MinutesTestCase):
    def test_a_standing_agenda_without_the_mark_puts_brought_back_items_last(self):
        settings = MinutesSettings.get()
        settings.standing_items = "Apologies\nReports"
        settings.save()
        last = self.meeting(days=-7)
        AgendaItem.objects.create(meeting=last, position=5, title="Returning", carry_over=True)
        self.assertEqual(self.titles(self.meeting()), ["Apologies", "Reports", "Returning"])
