from django.db import migrations, models

OLD = "Winter Ball"
NEW = "Bridgemas Formal"


def rename_in_page_text(apps, schema_editor):
    """The Winter Ball page is now the Bridgemas Formal page. Its built-in
    wording changed in core/blocks.py; this carries the new name into any
    wording an admin has already edited on that page."""
    TextBlock = apps.get_model("core", "TextBlock")
    for block in TextBlock.objects.filter(key__startswith="ball."):
        if OLD in block.text:
            block.text = block.text.replace(OLD, NEW)
            block.save(update_fields=["text"])


class Migration(migrations.Migration):

    dependencies = [("core", "0018_about_lede_block")]

    operations = [
        migrations.AddField(
            model_name="siteconfig",
            name="nav_labels",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(rename_in_page_text, migrations.RunPython.noop),
    ]
