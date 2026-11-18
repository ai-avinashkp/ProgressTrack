"""The Director / Senior manager role (Phase 4c).

A director oversees everything owned anywhere down their reporting line, with a
manager's full powers there — and nothing outside it. See architecture.md §6.2.

Shape used throughout:

    director
    ├── manager            owns `mine`
    │   └── employee
    └── (nothing else)
    stranger_manager       owns `theirs` — a different line entirely
"""

import pytest

from apps.accounts.models import Role, User
from apps.core import policy
from apps.projects.models import Project
from apps.projects.services import assignable_employees, eligible_owners
from apps.tasks.models import Task, TaskUpdate, UpdateStatus
from tests.factories import (
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UnverifiedUserFactory,
    UserFactory,
    assign_to_project,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


def refetch(user):
    return User.objects.get(pk=user.pk)


@pytest.fixture
def org():
    director = DirectorFactory()
    manager = ManagerFactory(manager=director)
    employee = UserFactory(manager=manager)
    stranger_manager = ManagerFactory()
    mine = ProjectFactory(owner=manager)
    theirs = ProjectFactory(owner=stranger_manager)
    return {
        "director": refetch(director),
        "manager": manager,
        "employee": employee,
        "stranger_manager": stranger_manager,
        "mine": mine,
        "theirs": theirs,
    }


class TestReportingChain:
    def test_chain_covers_every_level_below(self, org):
        chain = org["director"].reporting_chain_ids()

        assert chain == {org["manager"].pk, org["employee"].pk}

    def test_chain_excludes_people_in_other_lines(self, org):
        assert org["stranger_manager"].pk not in org["director"].reporting_chain_ids()

    def test_chain_terminates_on_a_cycle(self):
        """Bad data must not hang a request. The forms prevent cycles; raw SQL doesn't."""
        a = ManagerFactory()
        b = ManagerFactory(manager=a)
        User.objects.filter(pk=a.pk).update(manager=b)

        assert refetch(a).reporting_chain_ids() == {b.pk}

    def test_oversees(self, org):
        assert policy.oversees(org["director"], org["employee"]) is True
        assert policy.oversees(org["director"], org["stranger_manager"]) is False
        assert policy.oversees(org["director"], None) is False
        # Only directors oversee: a manager with reports does not "oversee".
        assert policy.oversees(refetch(org["manager"]), org["employee"]) is False


class TestDirectorVisibility:
    def test_sees_projects_owned_down_the_line_only(self, org):
        visible = set(Project.objects.visible_to(org["director"]))

        assert visible == {org["mine"]}

    def test_sees_their_own_projects(self, org):
        own = ProjectFactory(owner=org["director"])

        assert own in Project.objects.visible_to(org["director"])
        assert policy.can_view_project(org["director"], own) is True

    def test_sees_every_task_on_a_line_project(self, org):
        a = TaskFactory(project=org["mine"])
        b = TaskFactory(project=org["mine"])
        TaskFactory(project=org["theirs"])

        assert set(Task.objects.visible_to(org["director"])) == {a, b}

    def test_follows_a_line_members_task_on_another_project(self, org):
        """The employee is lent to a stranger's project; their director still sees the work."""
        task = TaskFactory(project=org["theirs"])
        assign_to_task(org["employee"], task)

        assert task in Task.objects.visible_to(org["director"])
        assert policy.can_view_task(org["director"], task) is True
        # ...but not the rest of that stranger's project.
        assert policy.can_view_project(org["director"], org["theirs"]) is False

    def test_sees_updates_on_line_projects(self, org):
        task = TaskFactory(project=org["mine"])
        update = TaskUpdateFactory(task=task)
        elsewhere = TaskUpdateFactory(task=TaskFactory(project=org["theirs"]))

        visible = set(TaskUpdate.objects.visible_to(org["director"]))

        assert update in visible
        assert elsewhere not in visible
        assert policy.can_view_update(org["director"], update) is True

    def test_a_director_with_no_line_sees_nothing(self):
        """Zero default access holds for a brand-new director too."""
        lonely = refetch(DirectorFactory())
        ProjectFactory()
        TaskFactory()

        assert Project.objects.visible_to(lonely).count() == 0
        assert Task.objects.visible_to(lonely).count() == 0


class TestDirectorPowers:
    def test_manages_line_projects_not_others(self, org):
        assert policy.manages_project(org["director"], org["mine"]) is True
        assert policy.manages_project(org["director"], org["theirs"]) is False
        assert policy.manages_project(org["director"], None) is False

    def test_has_a_managers_powers_on_line_projects(self, org):
        director, mine = org["director"], org["mine"]
        task = TaskFactory(project=mine)

        assert policy.can_edit_project(director, mine) is True
        assert policy.can_create_task(director, mine) is True
        assert policy.can_edit_task(director, task) is True
        assert policy.can_assign_project(director, mine, UserFactory()) is True

    def test_can_review_an_update_on_a_line_project(self, org):
        task = TaskFactory(project=org["mine"])
        assign_to_task(org["employee"], task)
        update = TaskUpdateFactory(task=task, author=org["employee"], status=UpdateStatus.SUBMITTED)

        assert policy.can_review_update(org["director"], update) is True

    def test_still_cannot_review_their_own_work(self, org):
        task = TaskFactory(project=org["mine"])
        update = TaskUpdateFactory(task=task, author=org["director"], status=UpdateStatus.SUBMITTED)

        assert policy.can_review_update(org["director"], update) is False

    def test_has_no_powers_on_another_line(self, org):
        theirs = org["theirs"]

        assert policy.can_edit_project(org["director"], theirs) is False
        assert policy.can_create_task(org["director"], theirs) is False
        assert policy.can_delete_project(org["director"], theirs) is False

    def test_can_put_a_line_manager_on_a_project_as_lead(self, org):
        """Rule 4, director branch: arranging their own managers is the job."""
        assert policy.can_assign_project(org["director"], org["mine"], org["manager"]) is True

    def test_cannot_put_another_lines_manager_on_a_project(self, org):
        target = org["stranger_manager"]

        assert policy.can_assign_project(org["director"], org["mine"], target) is False

    def test_cannot_put_another_director_on_a_project(self, org):
        peer = DirectorFactory(manager=org["director"])

        assert policy.can_assign_project(org["director"], org["mine"], peer) is False

    def test_assignment_dropdown_matches_the_policy(self, org):
        candidates = set(assignable_employees(org["mine"], org["director"]))

        assert org["manager"] in candidates
        assert org["stranger_manager"] not in candidates
        # A plain manager's dropdown still lists employees only.
        assert org["manager"] not in set(assignable_employees(org["mine"], org["manager"]))


class TestDeletion:
    def test_delete_is_director_and_administrator_only(self, org, administrator):
        manager = refetch(org["manager"])
        task = TaskFactory(project=org["mine"])

        assert policy.can_delete_project(org["director"], org["mine"]) is True
        assert policy.can_delete_project(refetch(administrator), org["mine"]) is True
        # The owner manager archives or cancels; deleting is a step above them.
        assert policy.can_delete_project(manager, org["mine"]) is False
        assert policy.can_delete_task(manager, task) is False
        assert policy.can_delete_task(org["director"], task) is True


class TestProjectOwnership:
    def test_director_may_hand_a_project_within_their_line(self, org):
        peer_manager = refetch(ManagerFactory(manager=org["director"]))

        allowed = policy.can_set_project_owner(org["director"], peer_manager, project=org["mine"])

        assert allowed is True

    def test_director_may_take_a_project_themselves(self, org):
        assert policy.can_set_project_owner(org["director"], org["director"], org["mine"]) is True

    def test_director_may_not_push_a_project_out_of_their_line(self, org):
        target = org["stranger_manager"]

        assert policy.can_set_project_owner(org["director"], target, project=org["mine"]) is False

    def test_director_may_not_hand_over_a_project_they_do_not_manage(self, org):
        target = refetch(ManagerFactory(manager=org["director"]))

        assert policy.can_set_project_owner(org["director"], target, project=org["theirs"]) is False

    def test_owner_must_be_a_usable_manager_level_account(self, org, administrator):
        admin = refetch(administrator)
        mine = org["mine"]

        assert policy.can_set_project_owner(admin, org["employee"], project=mine) is False
        assert (
            policy.can_set_project_owner(admin, UnverifiedUserFactory(role=Role.MANAGER)) is False
        )
        assert policy.can_set_project_owner(admin, org["stranger_manager"], project=mine) is True

    def test_managers_cannot_choose_owners_at_all(self, org):
        assert policy.can_set_project_owner(refetch(org["manager"])) is False

    def test_owner_dropdown_matches_the_policy(self, org, administrator):
        for_director = set(eligible_owners(org["director"]))

        assert for_director == {org["director"], org["manager"]}
        assert org["stranger_manager"] in set(eligible_owners(refetch(administrator)))


class TestLayersAgreeForDirectors:
    """visible_to() and can_view_* must give the same answer (see test_visibility)."""

    def test_projects(self, org):
        own = ProjectFactory(owner=org["director"])
        lent = ProjectFactory()
        assign_to_project(org["director"], lent)
        projects = [org["mine"], org["theirs"], own, lent]

        director = org["director"]
        visible = set(Project.objects.visible_to(director))
        allowed = {p for p in projects if policy.can_view_project(director, p)}

        assert visible == allowed == {org["mine"], own, lent}

    def test_tasks(self, org):
        on_line = TaskFactory(project=org["mine"])
        lent = TaskFactory(project=org["theirs"])
        assign_to_task(org["employee"], lent)
        unrelated = TaskFactory(project=org["theirs"])
        tasks = [on_line, lent, unrelated]

        director = org["director"]
        visible = set(Task.objects.visible_to(director))
        allowed = {t for t in tasks if policy.can_view_task(director, t)}

        assert visible == allowed == {on_line, lent}


class TestReportingLineRules:
    """policy.can_report_to keeps the org chart a tree, junior-under-senior."""

    def test_valid_lines(self, org):
        assert policy.can_report_to(org["employee"], org["manager"]) is True
        assert policy.can_report_to(org["manager"], org["director"]) is True
        assert policy.can_report_to(org["employee"], None) is True

    def test_nobody_reports_to_themselves(self, org):
        assert policy.can_report_to(org["manager"], org["manager"]) is False

    def test_nobody_reports_to_an_employee(self, org):
        assert policy.can_report_to(UserFactory(), org["employee"]) is False

    def test_nobody_reports_to_someone_junior(self, org):
        assert policy.can_report_to(org["director"], org["stranger_manager"]) is False

    def test_nobody_reports_to_a_deactivated_account(self, org):
        org["stranger_manager"].is_active = False

        assert policy.can_report_to(UserFactory(), org["stranger_manager"]) is False

    def test_no_cycles(self, org):
        """The director cannot be put under the manager who reports to them."""
        lower = DirectorFactory(manager=org["director"])

        assert policy.can_report_to(org["director"], lower) is False

    def test_judged_against_the_role_being_given(self, org):
        """Promoting an employee to director under a manager is refused."""
        target = org["employee"]

        assert policy.can_report_to(target, org["manager"], target_role=Role.DIRECTOR) is False
