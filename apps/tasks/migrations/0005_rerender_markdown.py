# Render every stored Markdown field through apps/core/markdown.py.
#
# Until Phase 6 the *_html columns were left empty and templates showed the
# escaped source. Re-run (copy this migration) whenever the sanitizer changes.

from django.db import migrations

from apps.core.markdown import render_markdown

FIELDS = {
    "Task": [("description_md", "description_html")],
    "Subtask": [("guidance_md", "guidance_html"), ("completion_md", "completion_html")],
    "TaskUpdate": [("body_md", "body_html"), ("blockers_md", "blockers_html")],
}


def rerender(apps, schema_editor):
    for model_name, pairs in FIELDS.items():
        # Historical managers are plain managers: soft-deleted rows are included.
        model = apps.get_model("tasks", model_name)
        rows = list(model.objects.all())
        for row in rows:
            for source, target in pairs:
                setattr(row, target, render_markdown(getattr(row, source)))
        model.objects.bulk_update(rows, [target for _, target in pairs], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("tasks", "0004_taskupdate_blockers_html"),
    ]

    operations = [
        migrations.RunPython(rerender, migrations.RunPython.noop),
    ]
