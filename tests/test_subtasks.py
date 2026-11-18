"""Subtasks, derived progress, and manually-entered repository links.

The headline behaviour: `Task.progress_percent` is *counted* from finished
subtasks, never claimed. See references/architecture.md §5.3.1.
"""

import pytest
from django.core.exceptions import ValidationError
from django.db.utils import IntegrityError
from django.urls import reverse

from apps.core.models import AuditAction, AuditEvent
from apps.projects.forms import ProjectRepositoryForm
from apps.projects.repos import RepoProvider, validate_branch_name, validate_repo_url
from apps.tasks.forms import SubtaskCompletionForm, SubtaskStatusForm
from apps.tasks.models import Screenshot, Subtask, SubtaskStatus, TaskStatus, UpdateStatus
from tests.factories import (
    ManagerFactory,
    ProjectFactory,
    ProjectRepositoryFactory,
    SubtaskFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db

DID_THE_WORK = "Added the endpoint, hashed the token, wrote two tests."


# ---------------------------------------------------------------------------
# Derived progress
# ---------------------------------------------------------------------------


class TestDerivedProgress:
    def test_a_task_with_no_subtasks_starts_at_zero(self):
        assert TaskFactory().progress_percent == 0

    def test_progress_counts_finished_subtasks(self):
        task = TaskFactory()
        SubtaskFactory.create_batch(4, task=task)

        task.subtasks.first().mark_done(by=task.project.owner)
        task.refresh_from_db()

        assert task.progress_percent == 25

    def test_progress_rounds_sensibly(self):
        task = TaskFactory()
        subtasks = SubtaskFactory.create_batch(3, task=task)
        subtasks[0].completion_md = DID_THE_WORK
        subtasks[0].mark_done(by=task.project.owner)

        task.refresh_from_db()

        assert task.progress_percent == 33

    def test_all_done_is_one_hundred(self):
        task = TaskFactory()
        for subtask in SubtaskFactory.create_batch(3, task=task):
            subtask.completion_md = DID_THE_WORK
            subtask.mark_done(by=task.project.owner)

        task.refresh_from_db()

        assert task.progress_percent == 100

    def test_unticking_moves_progress_back_down(self):
        """A person must be able to correct themselves, and the number must follow."""
        task = TaskFactory()
        subtasks = SubtaskFactory.create_batch(2, task=task)
        for subtask in subtasks:
            subtask.completion_md = DID_THE_WORK
            subtask.mark_done(by=task.project.owner)
        task.refresh_from_db()
        assert task.progress_percent == 100

        subtasks[0].reopen()
        task.refresh_from_db()

        assert task.progress_percent == 50

    def test_adding_a_subtask_dilutes_progress(self):
        task = TaskFactory()
        first = SubtaskFactory(task=task)
        first.completion_md = DID_THE_WORK
        first.mark_done(by=task.project.owner)
        task.refresh_from_db()
        assert task.progress_percent == 100

        SubtaskFactory(task=task)
        task.refresh_from_db()

        assert task.progress_percent == 50

    def test_removing_a_subtask_recounts(self):
        task = TaskFactory()
        done = SubtaskFactory(task=task, completion_md=DID_THE_WORK, status=SubtaskStatus.DONE)
        spare = SubtaskFactory(task=task)
        task.refresh_from_db()
        assert task.progress_percent == 50

        spare.delete()
        task.recalculate_progress()
        task.refresh_from_db()

        assert task.progress_percent == 100
        assert done.pk

    def test_a_task_without_subtasks_falls_back_to_the_approved_update(self):
        """Work tracked the old way must not silently reset to zero."""
        task = TaskFactory()
        TaskUpdateFactory(task=task, status=UpdateStatus.APPROVED, progress_percent=70)

        task.recalculate_progress()

        assert task.progress_percent == 70

    def test_subtasks_win_over_the_approved_update(self):
        task = TaskFactory()
        TaskUpdateFactory(task=task, status=UpdateStatus.APPROVED, progress_percent=90)
        SubtaskFactory.create_batch(4, task=task)

        task.recalculate_progress()

        assert task.progress_percent == 0


# ---------------------------------------------------------------------------
# "Ticking the box requires the explanation"
# ---------------------------------------------------------------------------


class TestCompletionRequiresExplanation:
    def test_the_model_refuses_done_with_no_account_of_the_work(self):
        subtask = SubtaskFactory(status=SubtaskStatus.DONE, completion_md="")

        with pytest.raises(ValidationError, match="Say what you did"):
            subtask.full_clean()

    def test_whitespace_is_not_an_explanation(self):
        form = SubtaskCompletionForm(
            {"completion_md": "   \n  ", "mark_done": True},
            instance=SubtaskFactory(),
        )

        assert not form.is_valid()
        assert "completion_md" in form.errors

    def test_saving_notes_without_ticking_is_allowed(self):
        """Progress notes mid-work are useful and must not demand completion."""
        form = SubtaskCompletionForm(
            {"completion_md": "Halfway; blocked on the API contract.", "mark_done": False},
            instance=SubtaskFactory(),
        )

        assert form.is_valid(), form.errors

    def test_the_status_form_closes_the_same_loophole(self):
        """Otherwise re-statusing is a way around the completion form."""
        subtask = SubtaskFactory(completion_md="")

        form = SubtaskStatusForm({"status": SubtaskStatus.DONE}, subtask=subtask)

        assert not form.is_valid()

    def test_the_status_form_allows_done_once_documented(self):
        subtask = SubtaskFactory(completion_md=DID_THE_WORK)

        form = SubtaskStatusForm({"status": SubtaskStatus.DONE}, subtask=subtask)

        assert form.is_valid(), form.errors


# ---------------------------------------------------------------------------
# The checkbox
# ---------------------------------------------------------------------------


class TestSubtaskToggle:
    def test_ticking_an_undocumented_subtask_asks_for_the_write_up(self, client, employee):
        """Not a silent refusal — a checkbox that does nothing is a bug report."""
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task, completion_md="")
        client.force_login(employee)

        response = client.post(reverse("tasks:subtask_toggle", args=[subtask.pk]))

        assert response.status_code == 302
        assert reverse("tasks:subtask_complete", args=[subtask.pk]) in response.url
        subtask.refresh_from_db()
        assert not subtask.is_done

    def test_ticking_a_documented_subtask_completes_it(self, client, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task, completion_md=DID_THE_WORK)
        client.force_login(employee)

        client.post(reverse("tasks:subtask_toggle", args=[subtask.pk]))

        subtask.refresh_from_db()
        assert subtask.is_done
        assert subtask.completed_by == employee
        assert subtask.completed_at is not None

    def test_ticking_moves_the_task_progress_bar(self, client, employee):
        """The whole point: a bar moves because a subtask was ticked."""
        task = TaskFactory()
        assign_to_task(employee, task)
        SubtaskFactory.create_batch(3, task=task)
        subtask = SubtaskFactory(task=task, completion_md=DID_THE_WORK)
        client.force_login(employee)

        client.post(reverse("tasks:subtask_toggle", args=[subtask.pk]))

        task.refresh_from_db()
        assert task.progress_percent == 25

    def test_ticking_again_unticks(self, client, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task, completion_md=DID_THE_WORK, status=SubtaskStatus.DONE)
        client.force_login(employee)

        client.post(reverse("tasks:subtask_toggle", args=[subtask.pk]))

        subtask.refresh_from_db()
        assert not subtask.is_done
        assert subtask.completed_by is None

    def test_unticking_keeps_the_write_up(self):
        """It is still a true account of the work that was done."""
        subtask = SubtaskFactory(completion_md=DID_THE_WORK, status=SubtaskStatus.DONE)

        subtask.reopen()

        assert subtask.completion_md == DID_THE_WORK

    def test_completion_is_audited(self, client, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task, completion_md=DID_THE_WORK)
        client.force_login(employee)

        client.post(reverse("tasks:subtask_toggle", args=[subtask.pk]))

        event = AuditEvent.objects.get(action=AuditAction.SUBTASK_COMPLETED)
        assert event.actor == employee
        assert event.metadata["progress_after"] == 100

    def test_toggle_requires_post(self, client, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task)
        client.force_login(employee)

        assert client.get(reverse("tasks:subtask_toggle", args=[subtask.pk])).status_code == 405


# ---------------------------------------------------------------------------
# Who may do what
# ---------------------------------------------------------------------------


class TestSubtaskPermissions:
    def test_a_stranger_cannot_tick_someone_elses_subtask(self, client, employee):
        subtask = SubtaskFactory()
        client.force_login(employee)

        response = client.post(reverse("tasks:subtask_toggle", args=[subtask.pk]))

        assert response.status_code == 403

    def test_project_membership_alone_does_not_grant_it(self, client, employee):
        from tests.factories import assign_to_project

        task = TaskFactory()
        assign_to_project(employee, task.project)
        subtask = SubtaskFactory(task=task, completion_md=DID_THE_WORK)
        client.force_login(employee)

        assert client.post(reverse("tasks:subtask_toggle", args=[subtask.pk])).status_code == 403

    def test_an_employee_cannot_rewrite_the_managers_brief(self, client, employee):
        """Rewriting your own instructions rewrites the standard you are judged against."""
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task)
        client.force_login(employee)

        response = client.get(reverse("tasks:subtask_update", args=[subtask.pk]))

        assert response.status_code == 403

    def test_the_manager_writes_the_brief(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager))
        client.force_login(manager)

        client.post(
            reverse("tasks:subtask_create", args=[task.pk]),
            {"title": "Write the migration", "guidance_md": "Reversible, please.", "order": 1},
        )

        subtask = Subtask.objects.get(title="Write the migration")
        assert subtask.created_by == manager
        assert subtask.guidance_md == "Reversible, please."

    def test_a_manager_may_also_complete_a_subtask(self, client, manager):
        """Someone must be able to correct the record when the employee has left."""
        task = TaskFactory(project=ProjectFactory(owner=manager))
        subtask = SubtaskFactory(task=task, completion_md=DID_THE_WORK)
        client.force_login(manager)

        client.post(reverse("tasks:subtask_toggle", args=[subtask.pk]))

        subtask.refresh_from_db()
        assert subtask.is_done

    def test_a_closed_task_freezes_its_subtasks(self, client, employee):
        task = TaskFactory(status=TaskStatus.DONE)
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task, completion_md=DID_THE_WORK)
        client.force_login(employee)

        assert client.post(reverse("tasks:subtask_toggle", args=[subtask.pk])).status_code == 403

    def test_an_employee_cannot_delete_a_subtask(self, client, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task)
        client.force_login(employee)

        assert client.post(reverse("tasks:subtask_delete", args=[subtask.pk])).status_code == 403


class TestCompletionView:
    def test_the_employee_writes_and_ticks_in_one_go(self, client, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task)
        client.force_login(employee)

        client.post(
            reverse("tasks:subtask_complete", args=[subtask.pk]),
            {"completion_md": DID_THE_WORK, "mark_done": "on"},
        )

        subtask.refresh_from_db()
        assert subtask.is_done
        assert subtask.completion_md == DID_THE_WORK

    def test_writing_notes_moves_a_todo_into_progress(self, client, employee):
        """Writing about work implies it has started."""
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task, status=SubtaskStatus.TODO)
        client.force_login(employee)

        client.post(
            reverse("tasks:subtask_complete", args=[subtask.pk]),
            {"completion_md": "Started, halfway through."},
        )

        subtask.refresh_from_db()
        assert subtask.status == SubtaskStatus.IN_PROGRESS

    def test_the_manager_guidance_is_shown_while_writing(self, client, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        subtask = SubtaskFactory(task=task, guidance_md="Mind the N+1.")
        client.force_login(employee)

        body = client.get(reverse("tasks:subtask_complete", args=[subtask.pk])).content.decode()

        assert "Mind the N+1." in body


# ---------------------------------------------------------------------------
# Repository links (manually entered — nothing is ever fetched)
# ---------------------------------------------------------------------------


class TestRepoUrlValidation:
    @pytest.mark.parametrize(
        "url",
        [
            "javascript:alert(document.cookie)",
            "data:text/html,<script>alert(1)</script>",
            "http://github.com/acme/portal",
            "ftp://github.com/acme/portal",
        ],
    )
    def test_dangerous_or_insecure_schemes_are_rejected(self, url):
        """This value ends up in an href; a javascript: URL here is stored XSS."""
        with pytest.raises(ValidationError):
            validate_repo_url(url, RepoProvider.GITHUB)

    def test_a_github_provider_must_be_on_github(self):
        """A link labelled GitHub must not quietly point somewhere else."""
        with pytest.raises(ValidationError, match=r"must be on github\.com"):
            validate_repo_url("https://evil.example.com/acme/portal", RepoProvider.GITHUB)

    def test_other_accepts_any_https_host(self):
        """Self-hosted GitLab, Gitea, anything — still https-only."""
        url = validate_repo_url("https://git.internal.example.com/acme/portal", RepoProvider.OTHER)

        assert url.startswith("https://")

    def test_a_valid_url_is_normalised(self):
        assert (
            validate_repo_url("https://github.com/acme/portal/", RepoProvider.GITHUB)
            == "https://github.com/acme/portal"
        )

    @pytest.mark.parametrize(
        "branch",
        ["feat/login flow", "/leading", "trailing/", "..", "a..b", "with~tilde", "car^et"],
    )
    def test_invalid_branch_names_are_rejected(self, branch):
        with pytest.raises(ValidationError):
            validate_branch_name(branch)

    @pytest.mark.parametrize("branch", ["main", "feat/login-flow", "release/1.2.3", "fix_42"])
    def test_valid_branch_names_pass(self, branch):
        assert validate_branch_name(branch) == branch

    def test_the_form_rejects_a_javascript_url(self, manager):
        project = ProjectFactory(owner=manager)

        form = ProjectRepositoryForm(
            {
                "provider": "OTHER",
                "url": "javascript:alert(1)",
                "default_branch": "main",
                "is_primary": True,
            },
            project=project,
        )

        assert not form.is_valid()
        assert "url" in form.errors


class TestRepoLinks:
    def test_github_links(self):
        repo = ProjectRepositoryFactory(
            provider="GITHUB", url="https://github.com/acme/portal", default_branch="main"
        )

        assert repo.branch_link("feat/x") == "https://github.com/acme/portal/tree/feat/x"
        assert repo.compare_link("feat/x") == "https://github.com/acme/portal/compare/main...feat/x"
        assert repo.pull_request_link("feat/x").endswith("?expand=1")

    def test_gitlab_links_use_the_dash_prefix(self):
        repo = ProjectRepositoryFactory(
            provider="GITLAB", url="https://gitlab.com/acme/portal", default_branch="develop"
        )

        assert repo.branch_link("feat/x") == "https://gitlab.com/acme/portal/-/tree/feat/x"
        assert "/-/compare/develop...feat/x" in repo.compare_link("feat/x")

    def test_no_compare_link_against_the_default_branch_itself(self):
        repo = ProjectRepositoryFactory(default_branch="main")

        assert repo.compare_link("main") is None

    def test_no_links_without_a_branch(self):
        repo = ProjectRepositoryFactory()

        assert repo.branch_link("") is None

    def test_other_provider_gets_no_derived_links(self):
        """We cannot know a self-hosted server's URL scheme, so we don't guess."""
        repo = ProjectRepositoryFactory(
            provider="OTHER", url="https://git.internal.example.com/acme/portal"
        )

        assert repo.branch_link("feat/x") is None

    def test_short_name_is_the_path(self):
        repo = ProjectRepositoryFactory(url="https://github.com/acme/portal")

        assert repo.short_name == "acme/portal"

    def test_a_task_resolves_links_through_the_primary_repository(self):
        project = ProjectFactory()
        ProjectRepositoryFactory(project=project, url="https://github.com/acme/portal")
        task = TaskFactory(project=project, branch_name="feat/login")

        links = task.branch_links()

        assert links["branch"] == "https://github.com/acme/portal/tree/feat/login"
        assert links["compare"]

    def test_a_task_with_no_repository_yields_no_links(self):
        task = TaskFactory(branch_name="feat/login")

        assert task.branch_links()["branch"] is None


class TestRepositoryViews:
    def test_a_manager_links_a_repository(self, client, manager):
        project = ProjectFactory(owner=manager)
        client.force_login(manager)

        client.post(
            reverse("projects:repository_add", args=[project.pk]),
            {
                "provider": "GITHUB",
                "url": "https://github.com/acme/portal",
                "default_branch": "main",
                "is_primary": "on",
            },
        )

        assert project.repositories.filter(url="https://github.com/acme/portal").exists()

    def test_an_employee_cannot_link_a_repository(self, client, employee):
        from tests.factories import assign_to_project

        project = ProjectFactory()
        assign_to_project(employee, project)
        client.force_login(employee)

        assert client.get(reverse("projects:repository_add", args=[project.pk])).status_code == 403

    def test_only_one_repository_stays_primary(self):
        """Two primaries would make a task's branch resolution arbitrary."""
        project = ProjectFactory()
        first = ProjectRepositoryFactory(project=project, is_primary=True)

        form = ProjectRepositoryForm(
            {
                "provider": "GITHUB",
                "url": "https://github.com/acme/second",
                "default_branch": "main",
                "is_primary": True,
            },
            project=project,
        )
        assert form.is_valid(), form.errors
        form.save()

        first.refresh_from_db()
        assert first.is_primary is False

    def test_the_same_repository_cannot_be_linked_twice(self):
        project = ProjectFactory()
        ProjectRepositoryFactory(project=project, url="https://github.com/acme/portal")

        form = ProjectRepositoryForm(
            {
                "provider": "GITHUB",
                "url": "https://github.com/acme/portal",
                "default_branch": "main",
                "is_primary": False,
            },
            project=project,
        )

        assert not form.is_valid()

    def test_a_manager_sets_a_task_branch(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager))
        client.force_login(manager)

        client.post(reverse("tasks:branch", args=[task.pk]), {"branch_name": "feat/login-flow"})

        task.refresh_from_db()
        assert task.branch_name == "feat/login-flow"

    def test_an_invalid_branch_name_is_refused(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager))
        client.force_login(manager)

        client.post(reverse("tasks:branch", args=[task.pk]), {"branch_name": "has spaces"})

        task.refresh_from_db()
        assert task.branch_name == ""


class TestScreenshotParent:
    def test_a_screenshot_needs_exactly_one_parent(self):
        """Both parents would make the permission question ambiguous."""
        with pytest.raises(IntegrityError):
            Screenshot.objects.create(
                subtask=SubtaskFactory(), update=TaskUpdateFactory(), image="x.png"
            )

    def test_a_screenshot_needs_at_least_one_parent(self):
        with pytest.raises(IntegrityError):
            Screenshot.objects.create(image="x.png")

    def test_a_subtask_screenshot_resolves_its_task(self):
        subtask = SubtaskFactory()
        shot = Screenshot.objects.create(subtask=subtask, image="x.png")

        assert shot.parent_task == subtask.task


class TestPolicyAdditions:
    """Keeps apps/core/policy.py at 100%."""

    def test_can_view_subtask_follows_the_task(self, employee):
        from apps.core import policy

        subtask = SubtaskFactory()
        assert policy.can_view_subtask(employee, subtask) is False

        assign_to_task(employee, subtask.task)
        fresh = type(employee).objects.get(pk=employee.pk)
        assert policy.can_view_subtask(fresh, subtask) is True

    def test_can_view_subtask_handles_none(self, employee):
        from apps.core import policy

        assert policy.can_view_subtask(employee, None) is False

    def test_can_work_subtask_handles_none(self, employee):
        from apps.core import policy

        assert policy.can_work_subtask(employee, None) is False

    def test_can_manage_subtasks_is_the_managers(self, manager, employee):
        from apps.core import policy

        task = TaskFactory(project=ProjectFactory(owner=manager))

        assert policy.can_manage_subtasks(type(manager).objects.get(pk=manager.pk), task) is True
        assert policy.can_manage_subtasks(employee, task) is False

    def test_can_manage_repositories_matches_editing_the_project(self, manager, employee):
        from apps.core import policy

        project = ProjectFactory(owner=manager)

        assert (
            policy.can_manage_repositories(type(manager).objects.get(pk=manager.pk), project)
            is True
        )
        assert policy.can_manage_repositories(employee, project) is False
        assert policy.can_manage_repositories(ManagerFactory(), project) is False

    def test_an_inactive_user_cannot_work_a_subtask(self, employee):
        from apps.core import policy

        subtask = SubtaskFactory()
        assign_to_task(employee, subtask.task)
        stale = type(employee).objects.get(pk=employee.pk)
        stale.is_active = False

        assert policy.can_work_subtask(stale, subtask) is False


class TestUserFactoryUnused:
    """UserFactory is imported for parity with the other suites."""

    def test_placeholder(self):
        assert UserFactory is not None
