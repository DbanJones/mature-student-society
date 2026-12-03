"""Flairs: admins make them and give them; members show or hide them."""

from django.test import Client, TestCase
from django.urls import reverse

from accounts import flairs
from accounts.models import Flair, MemberFlair
from accounts.tests import make_associate, make_member
from notifications.models import Notification
from panel.models import AuditLog


class FlairTestCase(TestCase):
    def setUp(self):
        self.admin = make_member("fl001", first_name="Ada", last_name="Admin", is_portal_admin=True)
        self.jess = make_member("fl002", first_name="Jess", last_name="Jones")
        self.mo = make_member("fl003", first_name="Mo", last_name="Member")
        self.client.force_login(self.admin)

    def make(self, name="Supper Club regular", emoji="🍽️", colour="green", description="Came to ten Supper Clubs"):
        return Flair.objects.create(name=name, emoji=emoji, colour=colour, description=description)

    def give(self, flair, member_text="Jess Jones (fl002)", **extra):
        return self.client.post(reverse("panel:flair_give"), {
            "flair": flair.pk, "member_text": member_text, "note": "", **extra,
        }, follow=True)


class MakingFlairsTests(FlairTestCase):
    def test_an_admin_makes_a_flair(self):
        page = self.client.get(reverse("panel:flairs"))
        self.assertContains(page, "No flairs yet")
        self.assertContains(page, 'data-emoji="🏆"')  # the quick picks
        response = self.client.post(reverse("panel:flairs"), {
            "emoji": " 🏆 ", "name": "  Quiz   champion ", "colour": "purple", "description": "Won the Michaelmas quiz",
        }, follow=True)
        flair = Flair.objects.get()
        self.assertEqual((flair.emoji, flair.name, flair.colour), ("🏆", "Quiz champion", "purple"))
        self.assertEqual(flair.created_by, self.admin)
        self.assertContains(response, "Made the 🏆 Quiz champion flair")
        self.assertContains(response, '<span class="flair flair-purple" title="Won the Michaelmas quiz">')
        self.assertTrue(AuditLog.objects.filter(action="create_flair").exists())

    def test_a_flair_needs_an_emoji_and_a_name_of_its_own(self):
        self.make()
        response = self.client.post(reverse("panel:flairs"), {"emoji": "", "name": "SUPPER CLUB REGULAR", "colour": "gold"})
        self.assertContains(response, "Pick an emoji")
        self.assertContains(response, "There is already a flair called Supper Club regular.")
        self.assertEqual(Flair.objects.count(), 1)

    def test_an_emoji_made_of_several_characters_fits(self):
        from panel.forms import FlairForm

        form = FlairForm(data={"emoji": "👨‍👩‍👧‍👦", "name": "Family", "colour": "gold"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn("maxlength", str(form["emoji"]))  # a browser would count it as eleven
        self.assertFalse(FlairForm(data={"emoji": "🎉" * 9, "name": "Party", "colour": "gold"}).is_valid())

    def test_editing_and_deleting(self):
        flair = self.make()
        flairs.give(self.jess, flair, self.admin)
        url = reverse("panel:flair_edit", args=[flair.pk])
        self.assertContains(self.client.get(url), "everyone who has it (1 member)")
        self.client.post(url, {"emoji": "🥘", "name": "Supper Club stalwart", "colour": "gold", "description": ""})
        flair.refresh_from_db()
        self.assertEqual((flair.emoji, flair.name, flair.colour), ("🥘", "Supper Club stalwart", "gold"))
        response = self.client.post(reverse("panel:flair_delete", args=[flair.pk]), follow=True)
        self.assertContains(response, "and took it from 1 member")
        self.assertFalse(Flair.objects.exists())
        self.assertFalse(MemberFlair.objects.exists())


class GivingFlairsTests(FlairTestCase):
    def test_giving_a_flair_from_the_flairs_page(self):
        flair = self.make()
        response = self.give(flair, note="Ten suppers and counting")
        self.assertContains(response, "Jess Jones now has the 🍽️ Supper Club regular flair, and has been told.")
        award = MemberFlair.objects.get()
        self.assertEqual((award.member, award.given_by, award.note), (self.jess, self.admin, "Ten suppers and counting"))
        note = Notification.objects.get(recipient=self.jess)
        self.assertIn("Ada gave you the 🍽️ Supper Club regular flair", note.text)
        self.assertEqual(note.url, reverse("members:profile", args=["fl002"]) + "#my-flairs")
        self.assertTrue(AuditLog.objects.filter(action="give_flair", detail="🍽️ Supper Club regular").exists())
        again = self.give(flair)
        self.assertContains(again, "already has")
        self.assertEqual(MemberFlair.objects.count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=self.jess).count(), 1)

    def test_a_name_must_be_one_member(self):
        flair = self.make()
        make_member("fl004", first_name="Jess", last_name="Jones")
        response = self.give(flair, member_text="Jess Jones")  # two of them: pick from the list
        self.assertContains(response, "Choose the member from the list")
        self.assertFalse(MemberFlair.objects.exists())
        self.give(flair, member_text="Jess Jones (fl004)")
        self.assertEqual(MemberFlair.objects.get().member.username, "fl004")

    def test_find_member_reads_a_pick_a_name_a_username_or_an_address(self):
        ann = make_associate("ann@example.org")
        self.assertEqual(flairs.find_member("Mo Member (fl003)"), self.mo)
        self.assertEqual(flairs.find_member("mo member"), self.mo)
        self.assertEqual(flairs.find_member("FL003"), self.mo)
        self.assertEqual(flairs.find_member("Ann@Example.org"), ann)
        self.assertIsNone(flairs.find_member(""))
        self.assertIsNone(flairs.find_member("Nobody Here"))

    def test_giving_and_taking_from_the_members_page(self):
        flair = self.make()
        page_url = reverse("panel:member_edit", args=[self.jess.pk])
        page = self.client.get(page_url)
        self.assertContains(page, 'id="flairs"')
        self.assertContains(page, f'<option value="{flair.pk}">🍽️ Supper Club regular</option>', html=True)
        self.client.post(reverse("panel:flair_give"), {
            "flair": flair.pk, "member": self.jess.pk, "next": page_url + "#flairs",
        })
        award = MemberFlair.objects.get(member=self.jess)
        page = self.client.get(page_url)
        self.assertContains(page, "given ")
        self.assertNotContains(page, f'<option value="{flair.pk}">')  # nothing left to give twice
        response = self.client.post(reverse("panel:flair_take", args=[award.pk]), {"next": page_url + "#flairs"})
        self.assertRedirects(response, page_url + "#flairs", fetch_redirect_response=False)
        self.assertFalse(MemberFlair.objects.exists())
        self.assertTrue(AuditLog.objects.filter(action="take_flair").exists())

    def test_only_admins(self):
        flair = self.make()
        member = Client()
        member.force_login(self.jess)
        for url in (reverse("panel:flairs"), reverse("panel:flair_edit", args=[flair.pk])):
            self.assertEqual(member.get(url).status_code, 403)
        self.assertEqual(member.post(reverse("panel:flair_give"), {"flair": flair.pk, "member": self.jess.pk}).status_code, 403)
        self.assertEqual(member.post(reverse("panel:flair_delete", args=[flair.pk])).status_code, 403)
        self.assertFalse(MemberFlair.objects.exists())
        self.assertTrue(Flair.objects.exists())

    def test_the_people_tab_has_flairs(self):
        page = self.client.get(reverse("panel:members"))
        self.assertContains(page, f'href="{reverse("panel:flairs")}"')


class ShowingFlairsTests(FlairTestCase):
    def setUp(self):
        super().setUp()
        self.flair = self.make()
        self.award = flairs.give(self.jess, self.flair, self.admin, note="Ten suppers and counting")
        self.profile = reverse("members:profile", args=["fl002"])

    def test_the_profile_shows_it_with_why(self):
        self.client.force_login(self.mo)
        page = self.client.get(self.profile)
        self.assertContains(page, '<span class="flair flair-green" title="Came to ten Supper Clubs">', count=2)
        self.assertContains(page, "Ten suppers and counting")
        self.assertNotContains(page, 'id="my-flairs"')  # only the member manages their own

    def test_the_directory_and_the_dashboard_show_it(self):
        self.client.force_login(self.mo)
        directory = self.client.get(reverse("members:directory"))
        self.assertContains(directory, 'title="Supper Club regular"')
        self.assertContains(directory, "Flairs: Supper Club regular")
        self.client.force_login(self.jess)
        self.assertContains(self.client.get(reverse("dashboard:home")), "Supper Club regular</span>")

    def test_a_member_can_hide_a_flair_and_show_it_again(self):
        self.client.force_login(self.jess)
        own = self.client.get(self.profile)
        self.assertContains(own, 'id="my-flairs"')
        self.assertContains(own, "Hide it")
        response = self.client.post(reverse("accounts:flair_visibility", args=[self.award.pk]), {"show": "0"}, follow=True)
        self.assertContains(response, "is hidden from your profile")
        self.assertContains(response, "Show it")
        self.client.force_login(self.mo)
        self.assertNotContains(self.client.get(self.profile), "Supper Club regular")
        self.assertNotContains(self.client.get(reverse("members:directory")), "Supper Club regular")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("panel:flairs")), "(hidden)")
        self.client.force_login(self.jess)
        self.client.post(reverse("accounts:flair_visibility", args=[self.award.pk]), {"show": "1"})
        self.client.force_login(self.mo)
        self.assertContains(self.client.get(self.profile), "Supper Club regular")

    def test_a_member_cannot_hide_someone_elses_flair(self):
        self.client.force_login(self.mo)
        response = self.client.post(reverse("accounts:flair_visibility", args=[self.award.pk]), {"show": "0"})
        self.assertEqual(response.status_code, 404)
        self.award.refresh_from_db()
        self.assertFalse(self.award.hidden)

    def test_a_flair_cannot_carry_markup(self):
        Flair.objects.filter(pk=self.flair.pk).update(name="<b>Bold</b>", emoji="<i>", description='"><script>x</script>')
        self.client.force_login(self.mo)
        for page in (self.client.get(self.profile), self.client.get(reverse("members:directory"))):
            body = page.content.decode()
            self.assertNotIn("<b>Bold</b>", body)
            self.assertNotIn("<script>x", body)
            self.assertIn("&lt;b&gt;Bold&lt;/b&gt;", body)

    def test_the_directory_does_not_ask_once_per_member(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.client.force_login(self.mo)
        self.client.get(reverse("members:directory"))  # settle the site's own one-off lookups

        def queries():
            with CaptureQueriesContext(connection) as seen:
                self.client.get(reverse("members:directory"))
            return len(seen)

        before = queries()
        for n in range(8):
            member = make_member(f"fx{n:03}", first_name="F", last_name=str(n))
            flairs.give(member, self.flair, self.admin)
        self.assertEqual(queries(), before)
