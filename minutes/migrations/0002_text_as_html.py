from django.db import migrations

FIELDS = ("notes", "minutes", "decision")


def to_html(apps, schema_editor):
    """Agenda and minutes boxes are now HTML (minutes/html.py). Text written
    before, which was Markdown, is turned into the same HTML the page showed."""
    from minutes import html

    AgendaItem = apps.get_model("minutes", "AgendaItem")
    for item in AgendaItem.objects.all():
        changed = []
        for name in FIELDS:
            value = getattr(item, name)
            if value and not html.is_html(value):
                setattr(item, name, html.clean(value))
                changed.append(name)
        if changed:
            item.save(update_fields=changed)


class Migration(migrations.Migration):

    dependencies = [("minutes", "0001_initial")]

    operations = [migrations.RunPython(to_html, migrations.RunPython.noop)]
