"""Forms for the society admin panel."""

from django import forms
from django.db import models
from django.conf import settings
from django.urls import reverse_lazy
from django.utils.text import slugify

from accounts.forms import clean_mobile_number
from accounts.models import Flair, User
from core import ball, emailbody, navlinks
from core.models import (
    BUILTIN_TABS,
    VISIBILITY_CHOICES,
    Activity,
    CommitteeMember,
    Picture,
    SiteConfig,
    SitePage,
    TermsVersion,
)
from core.richtext import richtext_problem
from events.models import Category, DraftEvent
from faq.models import ContactNode, DepartmentContact


class MemberEditForm(forms.ModelForm):
    """Small fix-up form for correcting a member's details on request.

    College and mobile stay optional here — an admin sometimes needs to clear
    a wrong value — but the view warns when either is left blank, because
    that is exactly what makes a member show as incomplete.
    """

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "college", "course", "mobile"]

    def clean_mobile(self):
        raw = self.cleaned_data.get("mobile", "")
        if not raw.strip():
            return ""
        return clean_mobile_number(raw)


class MailerForm(forms.Form):
    """The editable What's On draft: the subject and the body, in Markdown.
    It always goes to everyone: the website's members and the mailing list,
    each person once (services.mailer_recipients("both"))."""

    subject = forms.CharField(max_length=200)
    body = forms.CharField(
        strip=False,
        widget=forms.Textarea(attrs={
            "class": "mailer-body", "rows": 24, "spellcheck": "false",
            "data-editor": reverse_lazy("panel:mailer_preview"),
            "data-editor-frame": "subject",
            "data-editor-tools": "Bold,Italic,Heading,List,Quote,Link",
        }),
        help_text="Links show as words, so Outlook can't garble them: use the Link button. "
                  "A link on a line of its own becomes a button. Or paste a complete HTML email "
                  "(starting &lt;!DOCTYPE html&gt; or &lt;html&gt;) and it is sent in your own design.",
    )
    instructions = forms.CharField(
        required=False, label="Instructions for the AI", max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional, for “Draft with AI”: how to shape this issue, e.g. “short and punchy, "
                  "lead with the Bridgemas Formal, warm sign-off from the committee”. The facts and "
                  "links stay as they are whatever you ask.",
    )

    ai_html = forms.BooleanField(
        required=False, label="Have the AI design it as an HTML email",
        help_text="For “Draft with AI”: it writes a complete designed email (colours, panels, buttons) "
                  "from your draft, which you can then edit or ask it to change. Without the tick it "
                  "keeps the standard layout. An email that is already HTML stays HTML.",
    )

    def clean_body(self):
        body = self.cleaned_data["body"]
        problem = emailbody.body_problem(body)
        if problem:
            raise forms.ValidationError(f"This can't be sent: {problem}.")
        if emailbody.is_own_html(body):
            if not emailbody.own_html_parts(body)[0].strip():
                raise forms.ValidationError("There are no words in this HTML to send.")
            return body
        try:
            text, _html = emailbody.render_parts(body)
        except Exception:
            raise forms.ValidationError(
                "This can't be made into an email. A list inside a list inside a list, many times over, is the usual cause."
            )
        if not text.strip():
            raise forms.ValidationError("There is nothing to send yet.")
        return body


class TagAdminForm(forms.ModelForm):
    """Super admin management of a tag: identity, ordering and owners.

    Owners are the members who run that club — they can mark their events
    official and edit the tag's public page.
    """

    class Meta:
        model = Category
        fields = [
            "name", "emoji", "color", "description", "owners",
            "has_restaurant_ratings", "sort_order",
        ]
        labels = {
            "color": "Colour",
            "owners": "Tag owners",
            "has_restaurant_ratings": "Supper Club-style restaurant ratings",
        }
        widgets = {
            "color": forms.TextInput(attrs={"type": "color"}),
            "owners": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owners"].queryset = User.objects.filter(
            is_banned=False
        ).order_by("first_name", "last_name")
        # Every tag needs someone responsible for its events.
        self.fields["owners"].required = True
        self.fields["owners"].error_messages["required"] = (
            "Pick at least one owner — every tag needs a member responsible "
            "for its events."
        )

    def save(self, commit=True):
        tag = super().save(commit=False)
        if not tag.slug:
            base = slugify(tag.name)[:50] or "tag"
            slug, n = base, 2
            while Category.objects.filter(slug=slug).exclude(pk=tag.pk).exists():
                slug = f"{base}-{n}"
                n += 1
            tag.slug = slug
        if commit:
            tag.save()
            self.save_m2m()
        return tag


class EmailSettingsForm(forms.Form):
    """Super admin: the AI drafting engine, its API key and the society's
    tone-of-voice brief for anyone (or anything) drafting emails."""

    email_ai_engine = forms.ChoiceField(
        label="AI drafting engine",
        choices=[
            ("deepseek", "DeepSeek (default)"),
            ("anthropic", "Anthropic (Claude)"),
            ("openai", "OpenAI (GPT)"),
            ("gemini", "Google (Gemini)"),
            ("mistral", "Mistral"),
        ],
        initial="deepseek",
        help_text="Which engine drafts society emails, using the API key below.",
    )
    email_api_key = forms.CharField(
        required=False, label="API key",
        widget=forms.PasswordInput(render_value=False,
                                   attrs={"autocomplete": "new-password"}),
        help_text="Leave blank to keep the current key.",
    )
    email_tone = forms.CharField(
        required=False, label="Tone of voice for emails",
        widget=forms.Textarea(attrs={"rows": 8}),
        help_text="Guidance shown next to the mailer, e.g. “Warm, plain "
                  "English, no exclamation marks, sign off as ‘The MSS "
                  "committee’.”",
    )


class MessagingSettingsForm(forms.Form):
    """Admins: the site-wide member-to-member messaging mode (SiteConfig)."""

    messaging_mode = forms.ChoiceField(
        label="Member-to-member messaging",
        choices=SiteConfig.MessagingMode.choices,
        widget=forms.RadioSelect,
    )


class MapSettingsForm(forms.Form):
    """Super admin: the Geoapify key behind poster maps and venue look-ups."""

    geoapify_api_key = forms.CharField(
        required=False, label="Geoapify API key",
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        help_text="Free at geoapify.com (3,000 map and geocoding requests a day). "
                  "Leave blank to keep the current key; type CLEAR to remove it.",
    )


class WhatsAppSettingsForm(forms.Form):
    """Admins: rotate the group invite link (SiteConfig)."""

    whatsapp_group_link = forms.URLField(
        required=False, label="Group invite link",
        help_text="The chat.whatsapp.com invite revealed once to each member. "
                  "If WhatsApp made you reset it, paste the new one here.",
    )


class SitePageForm(forms.ModelForm):
    """Admin-managed content pages (everything that isn't the calendar or
    the Guide): the full set of controls, including who else may edit."""

    class Meta:
        model = SitePage
        fields = [
            "title", "content", "is_published",
            "nav_label", "nav_visibility", "section", "sort_order", "editors",
        ]
        labels = {
            "nav_visibility": "Audience",
            "section": "Menu",
            "editors": "Editors",
        }
        help_texts = {
            "sort_order": "Lower numbers appear first in the navigation.",
            "nav_visibility": "Who can read the page and see its navigation "
                              "link. “Hidden” keeps it out of the navigation "
                              "but readable by anyone with the address. "
                              "Admins always see everything.",
            "editors": "Members who may change the title and content "
                       "without being admins. Everything else on this form "
                       "stays with admins.",
        }
        widgets = {
            "content": forms.Textarea(attrs={
                "rows": 16, "data-editor": reverse_lazy("core:preview"),
                "data-pictures": reverse_lazy("panel:pictures"),
            }),
            "editors": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["editors"].queryset = User.objects.filter(
            is_banned=False, is_portal_admin=False
        ).order_by("first_name", "last_name")
        self.fields["section"].required = False  # About unless told otherwise

    def clean_section(self):
        return self.cleaned_data.get("section") or "about"

    def clean_content(self):
        content = self.cleaned_data["content"]
        problem = richtext_problem(content)
        if problem:
            raise forms.ValidationError(f"Not saved: {problem}.")
        return content

    def save(self, commit=True):
        page = super().save(commit=False)
        if not page.slug:
            base = slugify(page.title)[:130] or "page"
            slug, n = base, 2
            while SitePage.objects.filter(slug=slug).exclude(pk=page.pk).exists():
                slug = f"{base}-{n}"
                n += 1
            page.slug = slug
        if commit:
            page.save()
            self.save_m2m()
        return page


class TabVisibilityForm(forms.Form):
    """One select per built-in tab; stored on SiteConfig.tab_visibility."""

    def __init__(self, *args, config=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tabs = BUILTIN_TABS
        for key, label, _default in BUILTIN_TABS:
            self.fields[f"tab_{key}"] = forms.ChoiceField(
                label=navlinks.title_for(key, label, config), choices=VISIBILITY_CHOICES,
                initial=config.tab_visibility_for(key) if config else "public",
            )

    def apply(self, config):
        config.tab_visibility = {
            key: self.cleaned_data[f"tab_{key}"]
            for key, _label, _default in BUILTIN_TABS
        }
        config.save()


class NavLabelsForm(forms.Form):
    """One box per built-in menu link (core/navlinks.py); stored on
    SiteConfig.nav_labels. An empty box, or the built-in name typed back
    in, means "use the built-in name" and nothing is stored for it."""

    def __init__(self, *args, config=None, **kwargs):
        super().__init__(*args, **kwargs)
        for key, default, where in navlinks.NAV_LINKS:
            self.fields[f"label_{key}"] = forms.CharField(
                label=default, required=False, max_length=navlinks.LABEL_MAX,
                initial=navlinks.custom(key, config) if config else "",
                help_text=where,
                widget=forms.TextInput(attrs={"placeholder": default}),
            )

    def apply(self, config):
        """Save the names; returns the links whose name changed, as
        (built-in name, new name) pairs."""
        before = navlinks.labels(config)
        stored = {}
        for key, default, _where in navlinks.NAV_LINKS:
            name = navlinks.clean(self.cleaned_data.get(f"label_{key}"))
            if name and name != default:
                stored[key] = name
        config.nav_labels = stored
        config.save(update_fields=["nav_labels"])
        after = navlinks.labels(config)
        return [
            (default, after[key])
            for key, default, _where in navlinks.NAV_LINKS if after[key] != before[key]
        ]


class BallEventForm(forms.Form):
    """Which calendar event the Bridgemas Formal page shows."""

    def __init__(self, *args, config=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Built here, not on the class: the list depends on the time now.
        self.fields["event"] = forms.ModelChoiceField(
            label=f"{navlinks.label('ball', config)} event",
            queryset=ball.candidates(),
            required=False,
            empty_label="Find it for me",
            initial=config.ball_event_id if config else None,
        )

    def apply(self, config):
        config.ball_event = self.cleaned_data["event"]
        config.save(update_fields=["ball_event"])


class DepartmentContactForm(forms.ModelForm):
    """A recorded departmental email address."""

    class Meta:
        model = DepartmentContact
        fields = ["school", "department", "email", "notes", "responds_well"]


class ContactNodeForm(forms.ModelForm):
    """One node of the who-to-contact map."""

    class Meta:
        model = ContactNode
        fields = [
            "kind", "option_label", "sort_order",
            "question",
            "who", "action", "escalate", "keep", "email_template",
        ]
        widgets = {
            "action": forms.Textarea(attrs={"rows": 3}),
            "escalate": forms.Textarea(attrs={"rows": 2}),
            "keep": forms.Textarea(attrs={"rows": 2}),
            "email_template": forms.Textarea(attrs={"rows": 8}),
        }

    def __init__(self, *args, is_root=False, **kwargs):
        super().__init__(*args, **kwargs)
        if is_root:
            # The root is always a question and has no branch label.
            self.fields["kind"].disabled = True
            self.fields["option_label"].widget = forms.HiddenInput()
            self.fields["option_label"].required = False
        else:
            self.fields["option_label"].required = True

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind")
        if kind == ContactNode.Kind.QUESTION and not cleaned.get("question"):
            self.add_error("question", "A question node needs its question.")
        if kind == ContactNode.Kind.RESULT:
            for field in ("who", "action"):
                if not cleaned.get(field):
                    self.add_error(field, "A result node needs this.")
        return cleaned


class TermsVersionForm(forms.ModelForm):
    """Create or edit a version of the terms and conditions.

    The version number is assigned automatically on creation and is read-only
    afterwards: acceptances are recorded against the number, so renumbering an
    existing version would quietly rewrite what members agreed to.
    """

    class Meta:
        model = TermsVersion
        fields = ["title", "number", "content", "change_note", "is_published"]
        labels = {
            "number": "Version number",
            "change_note": "What changed",
            "is_published": "Published",
        }
        widgets = {
            "content": forms.Textarea(attrs={"rows": 22}),
            "change_note": forms.TextInput(
                attrs={"placeholder": "e.g. Added photography consent clause"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["number"].disabled = True
            self.fields["number"].help_text = (
                "Fixed once created — members' acceptances are recorded "
                "against this number. Publish a new version to change the "
                "terms people must agree to."
            )
        else:
            self.fields["number"].initial = TermsVersion.next_number()

    def clean_content(self):
        content = (self.cleaned_data.get("content") or "").strip()
        if not content:
            raise forms.ValidationError("The terms can't be empty.")
        return content


class BannerForm(forms.Form):
    """The site-wide announcement banner (SiteConfig)."""

    banner_text = forms.CharField(
        required=False, label="Announcement",
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "e.g. Freshers Fair stall: volunteers needed, see the poll."}),
        help_text="Markdown. Blank means no banner. Visitors can dismiss it for their session.",
    )
    banner_until = forms.DateTimeField(
        required=False, label="Show until",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        help_text="Leave blank to show it until you clear the text.",
    )


class PasswordHelpForm(forms.Form):
    """Where an admin sends a member a link to set a new password. The
    address may differ from the one on file (they wrote from another): it
    then becomes their address, so it must not be another account's."""

    email = forms.EmailField(label="Send the link to", max_length=254)

    def __init__(self, *args, member=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.member = member

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if email.lower() == (self.member.email or "").strip().lower():
            return self.member.email or email
        other = (
            User.objects.filter(models.Q(email__iexact=email) | models.Q(username__iexact=email))
            .exclude(pk=self.member.pk).first()
        )
        if other:
            self.other = other
            raise forms.ValidationError(
                f"Another account, {other.get_full_name() or other.username}, already uses {email}. "
                "If it is the same person, they have two accounts: open that one instead."
            )
        return email


FLAIR_EMOJI = ["🏆", "⭐", "🎉", "🦁", "🍽️", "📚", "🎭", "🎶", "🏃", "🌱", "💡", "🤝", "❤️", "🧭", "🎓", "☕"]


class FlairForm(forms.ModelForm):
    """Make or change a flair."""

    class Meta:
        model = Flair
        fields = ["emoji", "name", "colour", "description"]
        labels = {"emoji": "Emoji", "name": "Name", "colour": "Colour", "description": "What it's for"}
        error_messages = {
            "emoji": {"required": "Pick an emoji: it is what people see first."},
            "name": {"required": "Give the flair a name."},
        }
        widgets = {
            "emoji": forms.TextInput(attrs={"class": "flair-emoji-input", "autocomplete": "off"}),
            "name": forms.TextInput(attrs={"placeholder": "e.g. Supper Club regular", "maxlength": 40}),
            "colour": forms.RadioSelect(attrs={"class": "flair-colours"}),
            "description": forms.TextInput(attrs={"placeholder": "e.g. Came to ten Supper Clubs", "maxlength": 160}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A browser counts an emoji in UTF-16 units, so its maxlength would cut
        # a family or a flag short; the server's count (in characters) decides.
        self.fields["emoji"].widget.attrs.pop("maxlength", None)

    def clean_emoji(self):
        emoji = "".join(self.cleaned_data.get("emoji", "").split())
        if not emoji:
            raise forms.ValidationError("Pick an emoji: it is what people see first.")
        return emoji

    def clean_name(self):
        name = " ".join(self.cleaned_data.get("name", "").split())
        clash = Flair.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).first()
        if clash:
            raise forms.ValidationError(f"There is already a flair called {clash.name}.")
        return name

    def clean_description(self):
        return " ".join(self.cleaned_data.get("description", "").split())


class EventImportForm(forms.Form):
    """A spreadsheet of events to read into drafts (events/importing.py)."""

    file = forms.FileField(
        label="Spreadsheet", help_text="An Excel workbook (.xlsx) or a CSV file. Only its first sheet is read.",
        widget=forms.ClearableFileInput(attrs={"accept": ".xlsx,.csv,.tsv,.txt"}),
    )
    category = forms.ModelChoiceField(
        queryset=Category.objects.exclude(slug="formal-exchange"), required=False,
        label="Tag for rows without one", empty_label="None: I'll choose for each",
    )
    members_only = forms.BooleanField(
        required=False, label="Members only, unless the sheet says otherwise",
        help_text="Hidden from the public calendar.",
    )
    official = forms.BooleanField(
        required=False, initial=True, label="Official events for their tag, unless the sheet says otherwise",
        help_text="Committee events usually are: they rank above members' own events.",
    )

    def clean_file(self):
        upload = self.cleaned_data["file"]
        name = upload.name.lower()
        if not name.endswith((".xlsx", ".csv", ".tsv", ".txt")):
            raise forms.ValidationError("Upload an Excel workbook (.xlsx) or a CSV file.")
        return upload


class DraftEventForm(forms.ModelForm):
    """Fixing one imported row before it goes on the calendar."""

    class Meta:
        model = DraftEvent
        fields = ["title", "category", "start", "end", "location", "description", "capacity",
                  "members_only", "is_official", "host"]
        labels = {
            "category": "Tag", "start": "Starts", "end": "Ends", "members_only": "Members only",
            "is_official": "Official event for its tag", "host": "Who's running it",
        }
        help_texts = {
            "end": "Leave empty for two hours after the start.",
            "members_only": "Hidden from the public calendar.",
            "host": "Empty means whoever adds it to the calendar.",
            "capacity": "Leave empty for no limit.",
        }
        widgets = {
            "start": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "end": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "description": forms.Textarea(attrs={"rows": 5, "data-editor": reverse_lazy("core:preview")}),
            "capacity": forms.NumberInput(attrs={"min": 1}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("title", "category", "start"):
            self.fields[name].required = True
        self.fields["category"].queryset = Category.objects.exclude(slug="formal-exchange")
        self.fields["category"].empty_label = "Choose a tag"
        self.fields["host"].queryset = User.objects.filter(is_banned=False, is_active=True).order_by(
            "first_name", "last_name")
        self.fields["host"].empty_label = "Whoever adds it to the calendar"
        for name in ("start", "end"):
            self.fields[name].input_formats = ["%Y-%m-%dT%H:%M"]

    def clean_title(self):
        return " ".join(self.cleaned_data["title"].split())

    def clean_description(self):
        description = self.cleaned_data.get("description", "")
        problem = richtext_problem(description)
        if problem:
            raise forms.ValidationError(f"This description can't be shown: {problem}.")
        return description

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start"), cleaned.get("end")
        if start and end and end <= start:
            self.add_error("end", "The end must be after the start.")
        return cleaned

    def save(self, commit=True):
        draft = super().save(commit=False)
        # Fixed by hand: what the sheet said no longer applies, and every
        # field filled in here counts as given (for overwriting an event).
        draft.issues, draft.remarks = {}, []
        draft.given = [name for name in self.Meta.fields
                       if name in ("members_only", "is_official") or self.cleaned_data.get(name) not in (None, "")]
        if commit:
            draft.save()
        return draft


class TermDatesForm(forms.Form):
    """When each Full Term begins, so the calendar can label term weeks."""

    michaelmas_start = forms.DateField(required=False, label="Michaelmas Full Term begins",
                                       widget=forms.DateInput(attrs={"type": "date"}))
    lent_start = forms.DateField(required=False, label="Lent Full Term begins",
                                 widget=forms.DateInput(attrs={"type": "date"}))
    easter_start = forms.DateField(required=False, label="Easter Full Term begins",
                                   widget=forms.DateInput(attrs={"type": "date"}))


class CommitteeMemberForm(forms.ModelForm):
    class Meta:
        model = CommitteeMember
        fields = ["name", "role", "sort_order", "is_active"]


class ActivityForm(forms.ModelForm):
    class Meta:
        model = Activity
        fields = ["emoji", "name", "blurb", "sort_order"]


class PictureForm(forms.ModelForm):
    """A picture for the pages: checked, shrunk and stored under media/public."""

    class Meta:
        model = Picture
        fields = ["image", "alt", "caption"]
        labels = {"image": "Picture", "alt": "Describe it", "caption": "Caption (optional)"}

    def clean_image(self):
        image = self.cleaned_data.get("image")
        if image and hasattr(image, "content_type"):
            if not image.content_type.startswith("image/"):
                raise forms.ValidationError("Please upload an image file.")
            max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
            if image.size > max_bytes:
                raise forms.ValidationError(f"Pictures must be {settings.MAX_UPLOAD_SIZE_MB} MB or smaller.")
            from core.images import EVENT_MAX_PX, shrink_image

            image = shrink_image(image, EVENT_MAX_PX)
        return image


class OldListUploadForm(forms.Form):
    """A spreadsheet of the old mailing list, read by panel.sheets."""

    sheet = forms.FileField(
        label="Spreadsheet",
        help_text="An .xlsx or .csv export of the old list: addresses in any column, names and college beside them.",
    )

    def clean_sheet(self):
        sheet = self.cleaned_data["sheet"]
        if sheet.size > settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024:
            raise forms.ValidationError(f"Keep it under {settings.MAX_UPLOAD_SIZE_MB} MB.")
        if not sheet.name.lower().endswith((".xlsx", ".csv", ".txt")):
            raise forms.ValidationError("Upload an .xlsx or .csv file.")
        return sheet


class ListPasteForm(forms.Form):
    """The society's list's members, copied from Mailman's pages."""

    members = forms.CharField(
        label="The list's members, copied from Mailman",
        widget=forms.Textarea(attrs={"rows": 8, "spellcheck": "false", "autocomplete": "off"}),
        max_length=2_000_000,
    )
    partial = forms.BooleanField(
        required=False, label="This is only part of the list: add these to the site's copy, don't replace it",
    )
    confirm = forms.CharField(required=False, widget=forms.HiddenInput, max_length=64)  # the paste's fingerprint
