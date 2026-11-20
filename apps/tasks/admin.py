from django.contrib import admin

from .models import Screenshot, Task, TaskAssignment, TaskBlock, TaskUpdate


class TaskAssignmentInline(admin.TabularInline):
    model = TaskAssignment
    extra = 0
    autocomplete_fields = ["employee", "assigned_by"]


class TaskBlockInline(admin.TabularInline):
    """Read-only: waits are opened and closed by status changes, never by hand."""

    model = TaskBlock
    extra = 0
    can_delete = False
    fields = ["reason", "note", "raised_by", "raised_at", "resolved_by", "resolved_at"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


class ScreenshotInline(admin.TabularInline):
    model = Screenshot
    extra = 0
    readonly_fields = ["width", "height", "byte_size", "checksum_sha256", "is_processed"]


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    inlines = [TaskAssignmentInline, TaskBlockInline]
    list_display = [
        "title",
        "project",
        "status",
        "priority",
        "progress_percent",
        "due_date",
        "deleted_at",
    ]
    list_filter = ["status", "priority", "created_at", ("deleted_at", admin.EmptyFieldListFilter)]
    search_fields = ["title", "project__code"]
    autocomplete_fields = ["project", "milestone", "created_by"]
    readonly_fields = ["description_html", "created_at", "updated_at"]
    actions = ["restore_selected"]

    def get_queryset(self, request):
        return Task.all_objects.all()

    @admin.action(description="Restore selected deleted tasks")
    def restore_selected(self, request, queryset):
        from .services import restore_task

        restored = sum(
            restore_task(task, actor=request.user, request=request)
            for task in queryset.filter(deleted_at__isnull=False).select_related("project")
            if task.project.deleted_at is None
        )
        self.message_user(
            request,
            f"Restored {restored} task(s). Tasks of a deleted project come back by "
            "restoring the project.",
        )


@admin.register(TaskUpdate)
class TaskUpdateAdmin(admin.ModelAdmin):
    inlines = [ScreenshotInline]
    list_display = ["task", "author", "status", "progress_percent", "hours_spent", "work_date"]
    list_filter = ["status", "work_date", "is_regression"]
    search_fields = ["task__title", "author__email"]
    autocomplete_fields = ["task", "author"]
    readonly_fields = ["body_html", "submitted_at", "created_at", "updated_at"]

    def get_queryset(self, request):
        return TaskUpdate.all_objects.all()

    def has_change_permission(self, request, obj=None):
        """Submitted updates are append-only in the admin too.

        A back door letting an administrator rewrite what an employee reported
        would undo the guarantee the whole progress log rests on.
        """
        if obj is not None and not obj.is_editable:
            return False
        return super().has_change_permission(request, obj)


@admin.register(TaskAssignment)
class TaskAssignmentAdmin(admin.ModelAdmin):
    list_display = ["task", "employee", "assigned_at", "unassigned_at"]
    search_fields = ["task__title", "employee__email"]
    autocomplete_fields = ["task", "employee", "assigned_by"]


@admin.register(Screenshot)
class ScreenshotAdmin(admin.ModelAdmin):
    list_display = ["update", "caption", "width", "height", "byte_size", "is_processed"]
    list_filter = ["is_processed"]
    readonly_fields = ["width", "height", "byte_size", "content_type", "checksum_sha256"]
