"""Keep Task.progress_percent in step with its subtasks.

Progress is counted, not claimed (references/architecture.md §5.3.1). That only
holds if the count is never stale, so recalculation hangs off the subtask's own
save and delete rather than being something callers must remember.
"""

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import Subtask


@receiver(post_save, sender=Subtask)
def recalculate_on_save(sender, instance, **kwargs):
    instance.task.recalculate_progress()


@receiver(post_delete, sender=Subtask)
def recalculate_on_delete(sender, instance, **kwargs):
    # Hard deletes only. A soft delete is an ordinary save, so it arrives via
    # the receiver above — and because Subtask's default manager hides deleted
    # rows, the count drops on its own.
    instance.task.recalculate_progress()
