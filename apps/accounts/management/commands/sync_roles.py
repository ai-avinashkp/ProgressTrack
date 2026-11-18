"""Create the role Groups and put every user in the right one.

Idempotent — rerun it after every migration that adds a model or a custom
permission. A data migration calls it too, so a fresh clone is correct without
anyone remembering to.

    uv run python manage.py sync_roles
    uv run python manage.py sync_roles --check   # report drift, change nothing
"""

from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.accounts.models import Role, User
from apps.accounts.roles import ROLE_PERMISSIONS, group_name


class Command(BaseCommand):
    help = "Create/refresh the role Groups and reassign users to them."

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help="Report what would change without writing anything.",
        )

    def handle(self, *args, **options):
        check_only = options["check"]
        missing = []

        with transaction.atomic():
            for role, permission_labels in ROLE_PERMISSIONS.items():
                group, created = Group.objects.get_or_create(name=group_name(role))

                resolved, absent = self._resolve(permission_labels)
                missing.extend(absent)

                if check_only:
                    current = set(group.permissions.values_list("id", flat=True))
                    target = {p.id for p in resolved}
                    if current != target:
                        self.stdout.write(
                            f"  would update {group.name}: "
                            f"+{len(target - current)} / -{len(current - target)}"
                        )
                    continue

                # set() rather than add(): a permission removed from roles.py must
                # actually be revoked, not linger from a previous run.
                group.permissions.set(resolved)
                verb = "created" if created else "updated"
                self.stdout.write(f"  {verb} group {group.name} ({len(resolved)} permissions)")

            moved = self._sync_memberships(check_only)

            if check_only:
                transaction.set_rollback(True)

        if missing:
            self.stdout.write(
                self.style.WARNING(
                    f"\n{len(missing)} permission(s) not found yet — expected while "
                    f"later phases are unbuilt:"
                )
            )
            for label in sorted(set(missing)):
                self.stdout.write(f"  - {label}")
            self.stdout.write("Rerun sync_roles after those models land.")

        summary = (
            f"{'Would move' if check_only else 'Moved'} {moved} user(s) into their role group."
        )
        self.stdout.write(self.style.SUCCESS(f"\n{summary}"))

    def _resolve(self, labels):
        """Turn "app.codename" strings into Permission rows.

        Unknown labels are reported rather than raised: roles.py intentionally
        describes the finished permission set, and models from later phases do
        not exist yet.
        """
        found, absent = [], []
        for label in labels:
            app_label, codename = label.split(".", 1)
            permission = Permission.objects.filter(
                content_type__app_label=app_label, codename=codename
            ).first()
            if permission is None:
                absent.append(label)
            else:
                found.append(permission)
        return found, absent

    def _sync_memberships(self, check_only):
        """Put each user in exactly one role group.

        Users are removed from the other two, so a role change through the admin
        cannot leave stale privileges behind.
        """
        groups = {role: Group.objects.get(name=group_name(role)) for role in Role}
        moved = 0

        for user in User.objects.all().prefetch_related("groups"):
            target = groups[Role(user.role)]
            current = set(user.groups.all())

            if current == {target}:
                continue

            moved += 1
            if not check_only:
                user.groups.set([target])

        return moved
