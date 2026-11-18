"""Role -> Group -> permission wiring (layer 1 of architecture.md §6)."""

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command

from apps.accounts.models import Role
from apps.accounts.roles import ROLE_PERMISSIONS, group_name

pytestmark = pytest.mark.django_db


class TestRoleGroups:
    def test_a_group_exists_for_every_role(self):
        """Created by post_migrate, so a fresh clone needs no extra step."""
        for role in Role:
            assert Group.objects.filter(name=group_name(role)).exists()

    def test_every_role_has_a_permission_map(self):
        assert set(ROLE_PERMISSIONS) == set(Role)

    def test_users_land_in_exactly_one_group(self, employee, manager, administrator):
        for user, role in [
            (employee, Role.EMPLOYEE),
            (manager, Role.MANAGER),
            (administrator, Role.ADMIN),
        ]:
            assert list(user.groups.values_list("name", flat=True)) == [group_name(role)]

    def test_changing_role_moves_the_user_and_drops_the_old_group(self, employee):
        """A promoted user must not keep their old group; a demoted one must lose it."""
        employee.role = Role.MANAGER
        employee.save()

        assert list(employee.groups.values_list("name", flat=True)) == [group_name(Role.MANAGER)]


class TestPermissionAssignment:
    def test_administrator_can_manage_roles(self, administrator):
        assert administrator.has_perm("accounts.manage_roles")

    def test_employee_cannot_manage_roles(self, employee):
        assert not employee.has_perm("accounts.manage_roles")

    def test_manager_cannot_manage_roles(self, manager):
        """Managers assign work. Granting roles is an administrator action."""
        assert not manager.has_perm("accounts.manage_roles")

    @pytest.mark.parametrize(
        "codename",
        ["deactivate_user", "view_audit_log", "impersonate_user"],
    )
    def test_sensitive_permissions_are_administrator_only(
        self, employee, manager, administrator, codename
    ):
        label = f"accounts.{codename}"

        assert administrator.has_perm(label)
        assert not manager.has_perm(label)
        assert not employee.has_perm(label)

    def test_administrator_is_not_implicitly_a_superuser(self, administrator):
        """ADMIN is an allowlist. A permission missing from roles.py is denied."""
        assert administrator.is_superuser is False
        assert not administrator.has_perm("accounts.delete_user")


class TestSyncRolesCommand:
    def test_sync_roles_is_idempotent(self, employee):
        call_command("sync_roles", verbosity=0)
        first = set(
            Group.objects.get(name=group_name(Role.ADMIN)).permissions.values_list("id", flat=True)
        )

        call_command("sync_roles", verbosity=0)
        second = set(
            Group.objects.get(name=group_name(Role.ADMIN)).permissions.values_list("id", flat=True)
        )

        assert first == second

    def test_sync_roles_repairs_a_tampered_group(self, administrator):
        """Permissions live in roles.py; hand-edits to a Group must not survive."""
        group = Group.objects.get(name=group_name(Role.ADMIN))
        group.permissions.clear()

        call_command("sync_roles", verbosity=0)

        administrator = type(administrator).objects.get(pk=administrator.pk)
        assert administrator.has_perm("accounts.manage_roles")

    def test_sync_roles_reassigns_a_user_whose_group_drifted(self, employee):
        employee.groups.clear()

        call_command("sync_roles", verbosity=0)

        assert list(employee.groups.values_list("name", flat=True)) == [group_name(Role.EMPLOYEE)]

    def test_check_mode_changes_nothing(self, administrator):
        group = Group.objects.get(name=group_name(Role.ADMIN))
        group.permissions.clear()

        call_command("sync_roles", "--check", verbosity=0)

        assert group.permissions.count() == 0
