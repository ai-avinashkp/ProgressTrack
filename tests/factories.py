"""Test object factories."""

import factory
from django.utils.timezone import now

from apps.accounts.models import Role, User
from apps.projects.models import (
    Milestone,
    Project,
    ProjectAssignment,
    ProjectRepository,
    ProjectStatus,
)
from apps.tasks.models import (
    Subtask,
    Task,
    TaskAssignment,
    TaskStatus,
    TaskUpdate,
    UpdateStatus,
)

DEFAULT_PASSWORD = "TestPassw0rd!2026"

#: Extra POST field that answers the "Are you sure?" step (apps/core/confirm.py).
CONFIRM = {"confirmed": "1"}


class UserFactory(factory.django.DjangoModelFactory):
    """A fully onboarded, verified employee.

    Verified-and-active by default because most tests are about what a user can
    *do*; the unverified path has its own explicit factories below.
    """

    class Meta:
        model = User
        skip_postgeneration_save = True

    email = factory.Sequence(lambda n: f"user{n}@example.com")
    full_name = factory.Sequence(lambda n: f"Test User {n}")
    role = Role.EMPLOYEE
    is_active = True
    email_verified_at = factory.LazyFunction(now)

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        # Route through create_user so passwords are hashed and email normalized.
        password = kwargs.pop("password", DEFAULT_PASSWORD)
        return model_class.objects.create_user(password=password, **kwargs)


class ManagerFactory(UserFactory):
    role = Role.MANAGER
    email = factory.Sequence(lambda n: f"manager{n}@example.com")


class DirectorFactory(UserFactory):
    role = Role.DIRECTOR
    email = factory.Sequence(lambda n: f"director{n}@example.com")


class AdminFactory(UserFactory):
    role = Role.ADMIN
    email = factory.Sequence(lambda n: f"admin{n}@example.com")
    is_staff = True


class UnverifiedUserFactory(UserFactory):
    """What registration actually produces: inactive until the link is clicked."""

    email = factory.Sequence(lambda n: f"pending{n}@example.com")
    is_active = False
    email_verified_at = None


class ProjectFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Project

    code = factory.Sequence(lambda n: f"EPP-2026-{n:04d}")
    name = factory.Sequence(lambda n: f"Project {n}")
    status = ProjectStatus.ACTIVE
    owner = factory.SubFactory(ManagerFactory)
    created_by = factory.LazyAttribute(lambda o: o.owner)


class ProjectAssignmentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = ProjectAssignment

    project = factory.SubFactory(ProjectFactory)
    employee = factory.SubFactory(UserFactory)
    assigned_by = factory.LazyAttribute(lambda o: o.project.owner)


class MilestoneFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Milestone

    project = factory.SubFactory(ProjectFactory)
    name = factory.Sequence(lambda n: f"Milestone {n}")


class TaskFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Task

    project = factory.SubFactory(ProjectFactory)
    title = factory.Sequence(lambda n: f"Task {n}")
    status = TaskStatus.TODO
    created_by = factory.LazyAttribute(lambda o: o.project.owner)


class TaskAssignmentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = TaskAssignment

    task = factory.SubFactory(TaskFactory)
    employee = factory.SubFactory(UserFactory)
    assigned_by = factory.LazyAttribute(lambda o: o.task.project.owner)


class TaskUpdateFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = TaskUpdate

    task = factory.SubFactory(TaskFactory)
    author = factory.SubFactory(UserFactory)
    body_md = "Did the thing.\n\n- step one\n- step two"
    status = UpdateStatus.SUBMITTED
    progress_percent = 50


class SubtaskFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Subtask

    task = factory.SubFactory(TaskFactory)
    title = factory.Sequence(lambda n: f"Subtask {n}")
    guidance_md = "Do the thing. Watch out for the other thing."
    created_by = factory.LazyAttribute(lambda o: o.task.project.owner)


class ProjectRepositoryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = ProjectRepository

    project = factory.SubFactory(ProjectFactory)
    provider = "GITHUB"
    url = factory.Sequence(lambda n: f"https://github.com/acme/repo{n}")
    default_branch = "main"
    created_by = factory.LazyAttribute(lambda o: o.project.owner)


def assign_to_project(employee, project, **kwargs):
    """Put an employee on a project the way the app will: an assignment row."""
    return ProjectAssignmentFactory(
        project=project,
        employee=employee,
        assigned_by=project.owner,
        **kwargs,
    )


def assign_to_task(employee, task, **kwargs):
    """Assign a task, honoring the project-membership invariant.

    Mirrors what the Phase 4 form will enforce: an employee cannot hold a task
    on a project they do not belong to.
    """
    if not task.project.is_member(employee):
        assign_to_project(employee, task.project)
    return TaskAssignmentFactory(
        task=task,
        employee=employee,
        assigned_by=task.project.owner,
        **kwargs,
    )
