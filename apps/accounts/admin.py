from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import AdminPasswordChangeForm
from django.utils.timezone import now

from .models import EmailVerificationToken, PasswordResetToken, Profile, User


class ProfileInline(admin.StackedInline):
    model = Profile
    can_delete = False
    extra = 0


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    """Rebuilt from scratch — the default UserAdmin assumes a `username` field."""

    change_password_form = AdminPasswordChangeForm
    inlines = [ProfileInline]

    ordering = ["full_name", "email"]
    list_display = ["email", "full_name", "role", "is_active", "email_verified_at", "manager"]
    list_filter = ["role", "is_active", "is_staff", "is_superuser"]
    search_fields = ["email", "full_name"]
    readonly_fields = ["date_joined", "last_login", "last_login_ip", "email_verified_at"]
    autocomplete_fields = ["manager"]
    filter_horizontal = ["groups", "user_permissions"]

    fieldsets = [
        (None, {"fields": ["email", "password"]}),
        ("Personal", {"fields": ["full_name", "timezone", "manager"]}),
        (
            "Role & access",
            {
                "fields": ["role", "is_active", "is_staff", "is_superuser"],
                "description": (
                    "Changing <b>role</b> moves the user into that role's Group on save. "
                    "Group permissions themselves come from apps/accounts/roles.py — edit "
                    "that file and rerun <code>manage.py sync_roles</code> rather than "
                    "hand-editing groups here."
                ),
            },
        ),
        ("Permissions", {"classes": ["collapse"], "fields": ["groups", "user_permissions"]}),
        ("Audit", {"fields": ["date_joined", "last_login", "last_login_ip", "email_verified_at"]}),
    ]

    add_fieldsets = [
        (
            None,
            {
                "classes": ["wide"],
                "fields": ["email", "full_name", "role", "password1", "password2", "is_active"],
            },
        ),
    ]

    actions = ["mark_verified", "deactivate"]

    @admin.action(description="Mark selected users as email-verified and active")
    def mark_verified(self, request, queryset):
        # Escape hatch for the prototype: the console backend means a link can be
        # lost to a cleared terminal, with no way to recover it. Deliberately
        # skips deactivated accounts — those come back through Reactivate.
        updated = queryset.filter(deactivated_at__isnull=True).update(
            email_verified_at=now(), is_active=True
        )
        self.message_user(request, f"{updated} user(s) marked verified and active.")

    @admin.action(description="Deactivate selected users (no hand-over — prefer People)")
    def deactivate(self, request, queryset):
        # Bulk and blunt: reports and projects are not handed over. The People
        # page lists anything this leaves stranded, under "Needs a hand-over".
        updated = queryset.exclude(pk=request.user.pk).update(is_active=False, deactivated_at=now())
        self.message_user(
            request,
            f"{updated} user(s) deactivated. Check People for reports or projects "
            "that now need a hand-over.",
        )


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ["user", "job_title", "updated_at"]
    search_fields = ["user__email", "user__full_name", "job_title"]


class BaseTokenAdmin(admin.ModelAdmin):
    """Read-only. The raw token is never stored, so there is nothing to reveal —
    and editing hashes or expiry by hand would only corrupt the audit trail."""

    list_display = ["user", "created_at", "expires_at", "used_at", "requested_ip"]
    list_filter = ["created_at", "used_at"]
    search_fields = ["user__email"]
    readonly_fields = ["user", "token_hash", "expires_at", "used_at", "requested_ip", "created_at"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(EmailVerificationToken)
class EmailVerificationTokenAdmin(BaseTokenAdmin):
    pass


@admin.register(PasswordResetToken)
class PasswordResetTokenAdmin(BaseTokenAdmin):
    pass
