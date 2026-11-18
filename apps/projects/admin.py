from django.contrib import admin

from .models import Milestone, Project, ProjectAssignment


class ProjectAssignmentInline(admin.TabularInline):
    model = ProjectAssignment
    extra = 0
    autocomplete_fields = ["employee", "assigned_by"]
    fields = ["employee", "role_on_project", "allocation_percent", "assigned_by", "unassigned_at"]


class MilestoneInline(admin.TabularInline):
    model = Milestone
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    inlines = [ProjectAssignmentInline, MilestoneInline]
    list_display = ["code", "name", "status", "owner", "due_date", "deleted_at"]
    search_fields = ["code", "name"]
    autocomplete_fields = ["owner", "created_by"]
    readonly_fields = ["description_html", "created_at", "updated_at"]

    list_filter = ["status", "created_at", ("deleted_at", admin.EmptyFieldListFilter)]
    actions = ["restore_selected"]

    def get_queryset(self, request):
        # Soft-deleted projects stay administrable — otherwise they could never
        # be restored, which defeats the point of soft deletion.
        return Project.all_objects.all()

    @admin.action(description="Restore selected deleted projects (and the tasks deleted with them)")
    def restore_selected(self, request, queryset):
        from .services import restore_project

        restored = 0
        for project in queryset.filter(deleted_at__isnull=False):
            restore_project(project, actor=request.user, request=request)
            restored += 1
        self.message_user(request, f"Restored {restored} project(s).")


@admin.register(ProjectAssignment)
class ProjectAssignmentAdmin(admin.ModelAdmin):
    list_display = [
        "project",
        "employee",
        "role_on_project",
        "allocation_percent",
        "assigned_at",
        "unassigned_at",
    ]
    list_filter = ["role_on_project", "assigned_at"]
    search_fields = ["project__code", "employee__email"]
    autocomplete_fields = ["project", "employee", "assigned_by"]


@admin.register(Milestone)
class MilestoneAdmin(admin.ModelAdmin):
    list_display = ["project", "name", "due_date", "order"]
    search_fields = ["name", "project__code"]
