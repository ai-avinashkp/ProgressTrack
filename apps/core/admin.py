from django.contrib import admin

from .models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Read-only, by design.

    An audit trail that can be edited or tidied up is not evidence of anything.
    Deletion is refused here even for superusers; retention is a database
    operation, done deliberately, not a click in the admin.
    """

    list_display = [
        "created_at",
        "action",
        "actor_label",
        "target_type",
        "target_label",
        "ip_address",
    ]
    list_filter = ["action", "created_at", "target_type"]
    search_fields = ["actor_label", "target_label", "target_id"]
    date_hierarchy = "created_at"
    readonly_fields = [f.name for f in AuditEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
