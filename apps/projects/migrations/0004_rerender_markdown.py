# Render stored project descriptions through apps/core/markdown.py.
# Re-run (copy this migration) whenever the sanitizer changes.

from django.db import migrations

from apps.core.markdown import render_markdown


def rerender(apps, schema_editor):
    Project = apps.get_model("projects", "Project")
    rows = list(Project.objects.all())  # historical manager: deleted rows too
    for row in rows:
        row.description_html = render_markdown(row.description_md)
    Project.objects.bulk_update(rows, ["description_html"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0003_alter_project_options"),
    ]

    operations = [
        migrations.RunPython(rerender, migrations.RunPython.noop),
    ]
