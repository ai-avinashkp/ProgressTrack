"""Keep Groups, permissions, and profiles in step with users automatically."""

import logging

from django.contrib.auth.models import Group, Permission
from django.db.models.signals import post_delete, post_migrate, post_save
from django.dispatch import receiver

from .models import Profile, Role, User, bump_org_chart_version
from .roles import ROLE_PERMISSIONS, group_name

logger = logging.getLogger(__name__)


def sync_role_groups():
    """Create the three role Groups and set their permissions.

    Safe to call repeatedly. Permissions belonging to models from later phases
    are skipped silently here — `manage.py sync_roles` is the surface that
    reports them.
    """
    for role, labels in ROLE_PERMISSIONS.items():
        group, _ = Group.objects.get_or_create(name=group_name(role))

        permissions = []
        for label in labels:
            app_label, codename = label.split(".", 1)
            permission = Permission.objects.filter(
                content_type__app_label=app_label, codename=codename
            ).first()
            if permission is not None:
                permissions.append(permission)

        group.permissions.set(permissions)


#: Every app that owns permissions named in roles.py. The receiver below re-runs
#: after each one, because an app's permissions do not exist until its own
#: post_migrate has fired — syncing only after `apps.accounts` (which migrates
#: first, as everything else depends on it) would resolve none of the project,
#: task, or review permissions.
PERMISSION_OWNING_APPS = frozenset({"apps.accounts", "apps.projects", "apps.tasks", "apps.reviews"})


@receiver(post_migrate)
def create_role_groups(sender, **kwargs):
    """Run after migrations so a fresh clone has correct Groups with no extra step.

    Hooked to post_migrate specifically because contrib.auth creates Permission
    rows in its own post_migrate receiver — a data migration would run before
    those rows exist and would find nothing to assign. contrib.auth connects its
    receiver before this one, so for any given sender its permissions are
    already in place by the time we look for them.
    """
    if sender.name not in PERMISSION_OWNING_APPS:
        return
    sync_role_groups()


@receiver(post_save, sender=User)
@receiver(post_delete, sender=User)
def invalidate_reporting_chains(sender, **kwargs):
    """Any user change may have moved someone in the org chart."""
    bump_org_chart_version()


@receiver(post_save, sender=User)
def ensure_profile_and_group(sender, instance, created, **kwargs):
    """Give every user a profile and exactly one role group.

    Membership is reconciled on every save, not just creation, so changing a
    role in the admin cannot leave the old group's privileges attached.
    """
    if created:
        Profile.objects.get_or_create(user=instance)

    try:
        target = Group.objects.get(name=group_name(Role(instance.role)))
    except Group.DoesNotExist:
        # Groups are created by post_migrate; during the very first migrate a
        # user can technically be created before that runs. sync_roles repairs it.
        logger.warning("Role group missing for %s; run manage.py sync_roles", instance.role)
        return

    if set(instance.groups.all()) != {target}:
        instance.groups.set([target])
