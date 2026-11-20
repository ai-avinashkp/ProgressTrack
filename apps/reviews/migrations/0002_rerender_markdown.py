# Render stored review comments through apps/core/markdown.py.
# Re-run (copy this migration) whenever the sanitizer changes.

from django.db import migrations

from apps.core.markdown import render_markdown


def rerender(apps, schema_editor):
    UpdateReview = apps.get_model("reviews", "UpdateReview")
    rows = list(UpdateReview.objects.all())
    for row in rows:
        row.comment_html = render_markdown(row.comment_md)
    UpdateReview.objects.bulk_update(rows, ["comment_html"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("reviews", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(rerender, migrations.RunPython.noop),
    ]
