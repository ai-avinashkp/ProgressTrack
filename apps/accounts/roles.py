"""The role -> permission map.

Layer 1 of the three-layer permission design (references/architecture.md §6):
Groups decide what a role may *ever* do. Layer 2 is the custom model permissions
named here; layer 3 is the object-level policy in apps/core/policy.py (Phase 2).

Permissions are written as "<app_label>.<codename>". Many of them belong to
models that later phases create — sync_roles tolerates the missing ones and
reports them, so this file can describe the finished system from the start.
"""

from .models import Role

# Everyone who can log in can do these.
COMMON = [
    "projects.view_project",
    "tasks.view_task",
    "tasks.add_taskupdate",
    "tasks.view_taskupdate",
    "tasks.change_taskupdate",  # own drafts only — enforced by policy, not here
]

EMPLOYEE = [*COMMON]

MANAGER = [
    *COMMON,
    # Projects
    "projects.add_project",
    "projects.change_project",
    "projects.assign_project",
    "projects.unassign_project",
    "projects.change_project_status",
    "projects.archive_project",
    "projects.add_milestone",
    "projects.change_milestone",
    "projects.view_milestone",
    # Tasks
    "tasks.add_task",
    "tasks.change_task",
    "tasks.assign_task",
    "tasks.reassign_task",
    "tasks.reopen_task",
    "tasks.view_team_tasks",
    # Reviews
    "tasks.review_update",
    "tasks.export_updates",
    "reviews.add_updatereview",
    "reviews.view_updatereview",
]

# Director / senior manager. Everything a manager can do, plus the oversight a
# manager of managers needs: handing a project to another manager, and deleting
# work outright rather than only cancelling it. *Where* they may do it — their
# own reporting line, never the whole company — is decided by policy.py.
# Deliberately absent: anything under accounts. Creating people and granting
# roles stays with administrators (least privilege; see architecture.md §6).
DIRECTOR = [
    *MANAGER,
    "projects.transfer_project",
    "projects.delete_project",
    "tasks.delete_task",
]

# Administrator / developer. Everything a director can do, everywhere, plus user
# and system management. Note this is still an allowlist — an ADMIN is not
# is_superuser, so a permission missing here is genuinely denied.
ADMIN = [
    *DIRECTOR,
    "projects.view_all_projects",
    "tasks.view_all_tasks",
    "tasks.view_all_updates",
    "accounts.add_user",
    "accounts.change_user",
    "accounts.view_user",
    "accounts.manage_roles",
    "accounts.deactivate_user",
    "accounts.view_audit_log",
    "accounts.impersonate_user",
]

ROLE_PERMISSIONS = {
    Role.EMPLOYEE: EMPLOYEE,
    Role.MANAGER: MANAGER,
    Role.DIRECTOR: DIRECTOR,
    Role.ADMIN: ADMIN,
}


def group_name(role):
    """Group names mirror the role values, so the mapping stays obvious."""
    return str(role)
