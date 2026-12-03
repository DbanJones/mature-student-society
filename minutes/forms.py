from django import forms
from django.db.models import Q
from django.utils import timezone

from . import agenda, html
from .models import Action, AgendaItem, Meeting

WHEN = forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M")
PICK = {"list": "people", "autocomplete": "off"}


class NewMeetingForm(forms.Form):
    """Everything needed to have an agenda on screen: three boxes and a choice."""

    START_FROM = [
        ("standing", "The standing agenda, plus anything brought back from last time"),
        ("copy", "A copy of the last meeting's agenda"),
        ("blank", "A blank page"),
    ]

    title = forms.CharField(max_length=120, initial="Committee meeting")
    start = forms.DateTimeField(label="When", widget=WHEN, input_formats=["%Y-%m-%dT%H:%M"])
    location = forms.CharField(max_length=200, required=False, label="Where")
    start_from = forms.ChoiceField(choices=START_FROM, initial="standing", label="Start the agenda from")


class MeetingForm(forms.ModelForm):
    chair_text = forms.CharField(
        required=False, label="Chair", max_length=120, widget=forms.TextInput(attrs=PICK),
    )

    class Meta:
        model = Meeting
        fields = ["title", "kind", "start", "location", "attendees", "also_present", "apologies"]
        widgets = {"start": WHEN, "attendees": forms.CheckboxSelectMultiple}
        labels = {"start": "When", "location": "Where", "attendees": "Present"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["start"].input_formats = ["%Y-%m-%dT%H:%M"]
        if self.instance.pk:
            self.initial["start"] = timezone.localtime(self.instance.start)
            self.fields["chair_text"].initial = (
                agenda.person_label(self.instance.chair) if self.instance.chair else self.instance.chair_name
            )
        # The committee, and anyone already ticked.
        on_list = Q(is_portal_admin=True, is_active=True)
        if self.instance.pk:
            on_list |= Q(meetings_attended=self.instance)
        field = self.fields["attendees"]
        field.queryset = field.queryset.filter(on_list).distinct().order_by("first_name", "last_name")
        field.label_from_instance = lambda user: user.get_full_name() or user.username

    def save(self, commit=True):
        meeting = super().save(commit=False)
        meeting.chair, meeting.chair_name = agenda.resolve_person(self.cleaned_data["chair_text"])
        if commit:
            meeting.save()
            self.save_m2m()
        return meeting


class ItemForm(forms.ModelForm):
    """One agenda item: its line on the agenda and what is written under it."""

    lead_text = forms.CharField(required=False, max_length=120, label="Led by", widget=forms.TextInput(attrs=PICK))

    class Meta:
        model = AgendaItem
        fields = ["title", "kind", "minutes_allotted", "notes", "minutes", "decision", "carry_over", "confidential"]
        labels = {
            "minutes_allotted": "Time (min)", "notes": "Background notes", "kind": "Type",
            "minutes": "Minutes", "decision": "Decision", "carry_over": "Bring back next meeting",
            "confidential": "Confidential",
        }
        # data-rich: edited as formatted text, tables included (rich-editor.js).
        widgets = {
            "notes": forms.Textarea(attrs={
                "rows": 2, "data-rich": "", "data-mention": "",
                "placeholder": "What the committee needs to know beforehand"}),
            "minutes": forms.Textarea(attrs={
                "rows": 4, "data-rich": "", "data-mention": "",
                "placeholder": "What was said. Type @ to name someone"}),
            "decision": forms.Textarea(attrs={
                "rows": 1, "data-rich": "", "data-mention": "",
                "placeholder": "What was decided, in a sentence"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        item = self.instance
        self.fields["lead_text"].initial = agenda.person_label(item.lead) if item.lead else item.lead_name
        for name in html_fields():
            self.fields[name].help_text = ""
            # Text from before the editor is shown formatted, ready to edit.
            value = getattr(item, name)
            if value and not html.is_html(value):
                self.initial[name] = html.clean(value)

    def _clean_html(self, name):
        text = self.cleaned_data.get(name, "")
        trouble = html.problem(text)
        if trouble:
            raise forms.ValidationError(f"This can't be saved: {trouble}.")
        cleaned = html.clean(text)
        # The same text sent back (the page saves as people type) keeps its
        # stored form, so it is never recorded as a change.
        original = getattr(self.instance, name) or ""
        if original and html.clean(original) == cleaned:
            return original
        return cleaned

    def clean_notes(self):
        return self._clean_html("notes")

    def clean_minutes(self):
        return self._clean_html("minutes")

    def clean_decision(self):
        return self._clean_html("decision")

    def save(self, commit=True):
        item = super().save(commit=False)
        item.lead, item.lead_name = agenda.resolve_person(self.cleaned_data["lead_text"])
        if commit:
            item.save()
        return item


def html_fields():
    """The boxes of an item that hold formatted text (HTML)."""
    return ("notes", "minutes", "decision")


class ActionForm(forms.Form):
    """One line: what will be done, with whoever agreed to do it tagged
    by an @ in the words ("@Jess to book the room")."""

    text = forms.CharField(max_length=300, label="Action")
    due = forms.DateField(required=False, label="By", widget=forms.DateInput(attrs={"type": "date"}))

    def clean_text(self):
        text, people = agenda.split_mentions(self.cleaned_data["text"])
        if not text:
            raise forms.ValidationError("Say what the action is, as well as who.")
        self.people = people
        return text

    def create(self, meeting, item, user):
        """One action for each person tagged; one with nobody yet if none was."""
        return [
            Action.objects.create(
                meeting=meeting, item=item, text=self.cleaned_data["text"],
                owner=owner, owner_name=owner_name, due=self.cleaned_data["due"], created_by=user,
            )
            for owner, owner_name in (self.people or [(None, "")])
        ]
