"""People management — the in-app Users page (Phase 4c).

Covers: who may reach it, inviting a person (and that the invite activates
nothing on its own), role changes, the self-protection rules, and offboarding
with a hand-over so a departing manager leaves nobody reporting to an empty seat
(architecture.md §6.4).
"""

import pytest
from django.urls import reverse

from apps.accounts.models import PasswordResetToken, Role, User
from apps.accounts.services import vacancies
from apps.core.models import AuditAction, AuditEvent
from apps.projects.models import Project
from tests.conftest import extract_link
from tests.factories import (
    CONFIRM,
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


def refetch(user):
    return User.objects.get(pk=user.pk)


def invite_payload(**overrides):
    payload = {
        "full_name": "Nadia Okafor",
        "email": "Nadia@Example.com",
        "role": Role.EMPLOYEE,
        "manager": "",
        "job_title": "Analyst",
    }
    payload.update(overrides)
    return payload


def edit_payload(target, **overrides):
    payload = {
        "full_name": target.full_name,
        "job_title": "",
        "role": target.role,
        "manager": str(target.manager_id) if target.manager_id else "",
    }
    payload.update(overrides)
    return payload


class TestAccess:
    @pytest.mark.parametrize("name", ["user_list", "user_create"])
    def test_only_administrators_reach_people_pages(
        self, client, employee, manager, director, administrator, name
    ):
        url = reverse(f"accounts:{name}")
        for person, status in [
            (employee, 403),
            (manager, 403),
            (director, 403),
            (administrator, 200),
        ]:
            client.force_login(person)
            assert client.get(url).status_code == status, person.role

    def test_nav_link_appears_for_administrators_only(self, client, manager, administrator):
        client.force_login(manager)
        assert "People</a>" not in client.get(reverse("dashboard:home")).content.decode()

        client.force_login(administrator)
        assert "People</a>" in client.get(reverse("dashboard:home")).content.decode()

    def test_list_filters(self, client, administrator):
        UserFactory(full_name="Findable Person")
        gone = UserFactory(full_name="Gone Person")
        gone.deactivated_at = gone.date_joined
        gone.is_active = False
        gone.save()
        client.force_login(administrator)

        found = client.get(reverse("accounts:user_list"), {"q": "findable"}).context["people"]
        by_role = client.get(reverse("accounts:user_list"), {"role": Role.ADMIN}).context["people"]
        off = client.get(reverse("accounts:user_list"), {"state": "deactivated"}).context["people"]
        on = client.get(reverse("accounts:user_list"), {"state": "active"}).context["people"]
        pending = client.get(reverse("accounts:user_list"), {"state": "pending"}).context["people"]

        assert [p.full_name for p in found] == ["Findable Person"]
        assert list(by_role) == [administrator]
        assert list(off) == [gone]
        assert gone not in on
        assert gone not in pending


class TestInvite:
    def test_invite_creates_an_inactive_account_and_emails_a_link(
        self, client, administrator, mailbox
    ):
        client.force_login(administrator)

        client.post(reverse("accounts:user_create"), invite_payload())

        user = User.objects.get(email="nadia@example.com")
        assert user.is_active is False
        assert user.is_email_verified is False
        assert user.has_usable_password() is False
        assert user.profile.job_title == "Analyst"
        assert len(mailbox) == 1
        assert administrator.full_name in mailbox[0].body
        assert AuditEvent.objects.filter(action=AuditAction.USER_CREATED).exists()

    def test_the_invite_link_sets_a_password_and_activates(
        self, client, administrator, mailbox, password
    ):
        client.force_login(administrator)
        client.post(reverse("accounts:user_create"), invite_payload())
        link = extract_link(mailbox[0], "/accounts/password-reset/")
        client.logout()

        client.post(link, {"new_password1": password, "new_password2": password})

        user = User.objects.get(email="nadia@example.com")
        assert user.is_active and user.is_email_verified
        assert client.login(email="nadia@example.com", password=password)

    def test_invite_link_outlives_a_normal_reset_link(self, client, administrator, mailbox):
        client.force_login(administrator)
        client.post(reverse("accounts:user_create"), invite_payload())

        token = PasswordResetToken.objects.get(user__email="nadia@example.com")

        assert (token.expires_at - token.created_at).total_seconds() > 48 * 3600

    def test_an_invited_person_still_sees_nothing(self, client, administrator, mailbox):
        """Zero default access: an account — even one an admin made — grants no visibility."""
        ProjectFactory()
        client.force_login(administrator)
        client.post(reverse("accounts:user_create"), invite_payload(role=Role.MANAGER))

        user = User.objects.get(email="nadia@example.com")
        user.mark_email_verified()

        assert Project.objects.visible_to(refetch(user)).count() == 0

    def test_duplicate_email_is_refused(self, client, administrator, employee):
        client.force_login(administrator)

        response = client.post(
            reverse("accounts:user_create"), invite_payload(email=employee.email)
        )

        assert "already exists" in response.content.decode()

    def test_reporting_line_must_make_sense(self, client, administrator, manager):
        client.force_login(administrator)

        response = client.post(
            reverse("accounts:user_create"),
            invite_payload(role=Role.DIRECTOR, manager=str(manager.pk)),
        )

        assert "cannot report to" in response.content.decode()
        assert not User.objects.filter(email="nadia@example.com").exists()

    def test_inviting_an_administrator_grants_django_admin_access(self, client, administrator):
        client.force_login(administrator)

        client.post(reverse("accounts:user_create"), invite_payload(role=Role.ADMIN))

        assert User.objects.get(email="nadia@example.com").is_staff is True

    def test_resend_invite_only_for_pending_people(self, client, administrator, employee, mailbox):
        client.force_login(administrator)
        client.post(reverse("accounts:user_create"), invite_payload())
        pending = User.objects.get(email="nadia@example.com")
        mailbox.clear()

        client.post(reverse("accounts:user_resend_invite", args=[pending.pk]))
        client.post(reverse("accounts:user_resend_invite", args=[employee.pk]))

        assert [m.to for m in mailbox] == [[pending.email]]


class TestEdit:
    def test_role_change_needs_confirmation_then_applies(self, client, administrator, employee):
        client.force_login(administrator)
        url = reverse("accounts:user_edit", args=[employee.pk])

        first = client.post(url, edit_payload(employee, role=Role.MANAGER))
        assert "Change role" in first.content.decode()
        assert refetch(employee).role == Role.EMPLOYEE

        client.post(url, {**edit_payload(employee, role=Role.MANAGER), **CONFIRM})

        changed = refetch(employee)
        assert changed.role == Role.MANAGER
        assert list(changed.groups.values_list("name", flat=True)) == [Role.MANAGER]
        assert AuditEvent.objects.filter(action=AuditAction.ROLE_CHANGED).exists()

    def test_promoting_to_admin_grants_staff_and_demoting_removes_it(
        self, client, administrator, employee
    ):
        client.force_login(administrator)
        url = reverse("accounts:user_edit", args=[employee.pk])

        client.post(url, {**edit_payload(employee, role=Role.ADMIN), **CONFIRM})
        assert refetch(employee).is_staff is True

        client.post(url, {**edit_payload(refetch(employee), role=Role.EMPLOYEE), **CONFIRM})
        assert refetch(employee).is_staff is False

    def test_an_administrator_cannot_change_their_own_role(self, client, administrator):
        """The field is removed, so a crafted POST has nothing to bind to."""
        client.force_login(administrator)
        url = reverse("accounts:user_edit", args=[administrator.pk])

        form = client.get(url).context["form"]
        client.post(url, {**edit_payload(administrator, role=Role.EMPLOYEE), **CONFIRM})

        assert "role" not in form.fields
        assert refetch(administrator).role == Role.ADMIN

    def test_reporting_line_change_is_audited(self, client, administrator, employee, manager):
        client.force_login(administrator)

        client.post(
            reverse("accounts:user_edit", args=[employee.pk]),
            edit_payload(employee, manager=str(manager.pk), job_title="Lead QA"),
        )

        changed = refetch(employee)
        assert changed.manager == manager
        assert changed.profile.job_title == "Lead QA"
        assert AuditEvent.objects.filter(action=AuditAction.REPORTING_LINE_CHANGED).exists()

    def test_cannot_create_a_reporting_cycle(self, client, administrator):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        client.force_login(administrator)

        form = client.get(reverse("accounts:user_edit", args=[director.pk])).context["form"]

        assert manager not in form.fields["manager"].queryset

    def test_demoting_someone_with_reports_is_refused(self, client, administrator, manager):
        UserFactory(manager=manager)
        client.force_login(administrator)

        response = client.post(
            reverse("accounts:user_edit", args=[manager.pk]),
            {**edit_payload(manager, role=Role.EMPLOYEE), **CONFIRM},
        )

        assert "Hand their reports over first" in response.content.decode()
        assert refetch(manager).role == Role.MANAGER

    def test_demoting_a_director_below_their_managers_is_refused(self, client, administrator):
        director = DirectorFactory()
        DirectorFactory(manager=director)
        client.force_login(administrator)

        response = client.post(
            reverse("accounts:user_edit", args=[director.pk]),
            {**edit_payload(director, role=Role.MANAGER), **CONFIRM},
        )

        assert refetch(director).role == Role.DIRECTOR
        assert "could not keep doing so" in response.content.decode()


class TestOffboarding:
    """When a manager leaves, nobody may be left reporting to an empty seat."""

    @pytest.fixture
    def line(self):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        report_a = UserFactory(manager=manager)
        report_b = UserFactory(manager=manager)
        project = ProjectFactory(owner=manager)
        return director, manager, [report_a, report_b], project

    def test_a_successor_is_required_when_they_manage_people(self, client, administrator, line):
        _director, manager, _reports, _project = line
        client.force_login(administrator)
        url = reverse("accounts:user_deactivate", args=[manager.pk])

        page = client.get(url)
        refused = client.post(url, {"successor": "", **CONFIRM})

        assert page.context["needs_successor"] is True
        assert refused.status_code == 200
        assert refetch(manager).is_active is True

    def test_successor_defaults_to_their_own_manager(self, client, administrator, line):
        director, manager, _reports, _project = line
        client.force_login(administrator)

        form = client.get(reverse("accounts:user_deactivate", args=[manager.pk])).context["form"]

        assert form.fields["successor"].initial == director.pk

    def test_deactivation_moves_reports_and_projects(self, client, administrator, line):
        director, manager, reports, project = line
        client.force_login(administrator)

        client.post(
            reverse("accounts:user_deactivate", args=[manager.pk]),
            {"successor": str(director.pk), **CONFIRM},
        )

        gone = refetch(manager)
        assert gone.is_active is False
        assert gone.is_deactivated
        assert {refetch(r).manager_id for r in reports} == {director.pk}
        assert Project.objects.get(pk=project.pk).owner == director
        event = AuditEvent.objects.get(action=AuditAction.USER_DEACTIVATED)
        assert event.metadata["reports_moved"] == 2
        assert event.metadata["projects_moved"] == 1

    def test_first_post_only_shows_what_will_happen(self, client, administrator, line):
        director, manager, _reports, _project = line
        client.force_login(administrator)

        response = client.post(
            reverse("accounts:user_deactivate", args=[manager.pk]), {"successor": str(director.pk)}
        )

        body = response.content.decode()
        assert "2 people will report to" in body
        assert "1 project will be owned by" in body
        assert refetch(manager).is_active is True

    def test_an_interim_cover_can_hand_over_to_the_permanent_hire(
        self, client, administrator, line
    ):
        """The vacancy case: work goes to a stand-in first, then on to the new hire."""
        director, manager, reports, project = line
        client.force_login(administrator)
        client.post(
            reverse("accounts:user_deactivate", args=[manager.pk]),
            {"successor": str(director.pk), **CONFIRM},
        )
        new_hire = ManagerFactory(manager=director)
        other_manager = ManagerFactory(manager=director)  # the director's own, unaffected

        client.post(
            reverse("accounts:user_handover", args=[director.pk]),
            {
                "successor": str(new_hire.pk),
                "reports": [str(r.pk) for r in reports],
                "projects": [str(project.pk)],
                **CONFIRM,
            },
        )

        assert {refetch(r).manager_id for r in reports} == {new_hire.pk}
        assert Project.objects.get(pk=project.pk).owner == new_hire
        # The new hire was one of the director's reports, and stays there...
        assert refetch(new_hire).manager_id == director.pk
        # ...and nobody the director did not tick moves.
        assert refetch(other_manager).manager_id == director.pk

    def test_a_hand_over_must_move_something(self, client, administrator, line):
        director, _manager, _reports, _project = line
        client.force_login(administrator)

        response = client.post(
            reverse("accounts:user_handover", args=[director.pk]),
            {"successor": str(ManagerFactory().pk), **CONFIRM},
        )

        assert "Tick at least one" in response.content.decode()

    def test_a_direct_report_can_be_promoted_into_the_seat(self, client, administrator, line):
        director, manager, reports, _project = line
        promoted = reports[0]
        promoted.role = Role.MANAGER
        promoted.save()
        client.force_login(administrator)

        client.post(
            reverse("accounts:user_deactivate", args=[manager.pk]),
            {"successor": str(promoted.pk), **CONFIRM},
        )

        assert refetch(reports[1]).manager_id == promoted.pk
        # They take the leaver's place in the line, rather than reporting to them.
        assert refetch(promoted).manager_id == director.pk

    def test_successor_must_be_senior_enough_for_the_reports(self, client, administrator):
        director = DirectorFactory()
        DirectorFactory(manager=director)  # a director reporting to the leaver
        stand_in = ManagerFactory()
        client.force_login(administrator)

        response = client.post(
            reverse("accounts:user_deactivate", args=[director.pk]),
            {"successor": str(stand_in.pk), **CONFIRM},
        )

        assert "Choose someone at least as senior" in response.content.decode()
        assert refetch(director).is_active is True

    def test_someone_with_no_responsibilities_needs_no_successor(
        self, client, administrator, employee
    ):
        task = TaskFactory()
        assign_to_task(employee, task)
        client.force_login(administrator)
        url = reverse("accounts:user_deactivate", args=[employee.pk])

        preview = client.post(url, {})
        client.post(url, CONFIRM)

        assert "1 open task" in preview.content.decode()
        assert refetch(employee).is_active is False
        # Their assignment is kept as history; _active() is what stops them acting.
        assert task.is_assigned_to(employee)

    def test_deactivation_burns_outstanding_links(self, client, administrator, employee):
        PasswordResetToken.issue(employee)
        client.force_login(administrator)

        client.post(reverse("accounts:user_deactivate", args=[employee.pk]), CONFIRM)

        assert not PasswordResetToken.objects.filter(user=employee, used_at__isnull=True).exists()

    def test_an_emailed_link_cannot_undo_a_deactivation(self, employee):
        employee.email_verified_at = None
        employee.is_active = False
        employee.deactivated_at = employee.date_joined
        employee.save()

        employee.mark_email_verified()

        assert refetch(employee).is_active is False

    def test_nobody_deactivates_themselves(self, client, administrator):
        client.force_login(administrator)

        response = client.get(reverse("accounts:user_deactivate", args=[administrator.pk]))

        assert response.status_code == 403

    def test_deactivating_twice_is_a_no_op(self, client, administrator, employee):
        client.force_login(administrator)
        url = reverse("accounts:user_deactivate", args=[employee.pk])
        client.post(url, CONFIRM)

        client.post(url, CONFIRM)

        assert AuditEvent.objects.filter(action=AuditAction.USER_DEACTIVATED).count() == 1

    def test_reactivation_is_confirmed_and_restores_sign_in(self, client, administrator, employee):
        client.force_login(administrator)
        client.post(reverse("accounts:user_deactivate", args=[employee.pk]), CONFIRM)
        url = reverse("accounts:user_reactivate", args=[employee.pk])

        preview = client.post(url)
        assert refetch(employee).is_active is False
        assert "Reactivate" in preview.content.decode()

        client.post(url, CONFIRM)
        back = refetch(employee)
        assert back.is_active is True
        assert back.is_deactivated is False

    def test_reactivating_someone_never_set_up_leaves_them_pending(
        self, client, administrator, unverified_user
    ):
        client.force_login(administrator)
        client.post(reverse("accounts:user_deactivate", args=[unverified_user.pk]), CONFIRM)

        client.post(reverse("accounts:user_reactivate", args=[unverified_user.pk]), CONFIRM)

        back = refetch(unverified_user)
        assert back.is_active is False
        assert back.is_pending_invite is True

    def test_reactivating_an_active_person_does_nothing(self, client, administrator, employee):
        client.force_login(administrator)

        client.post(reverse("accounts:user_reactivate", args=[employee.pk]), CONFIRM)

        assert not AuditEvent.objects.filter(action=AuditAction.USER_REACTIVATED).exists()


class TestVacancies:
    def test_a_blunt_deactivation_is_surfaced(self, client, administrator):
        """The Django admin's bulk action skips the hand-over; People must show the gap."""
        manager = ManagerFactory()
        report = UserFactory(manager=manager)
        project = ProjectFactory(owner=manager)
        User.objects.filter(pk=manager.pk).update(is_active=False)

        found = vacancies()

        assert list(found["orphaned_reports"]) == [report]
        assert list(found["orphaned_projects"]) == [project]

        client.force_login(administrator)
        assert "Needs a hand-over" in client.get(reverse("accounts:user_list")).content.decode()
        assert "can no longer act" in client.get(reverse("dashboard:home")).content.decode()

    def test_a_proper_offboarding_leaves_no_vacancy(self, client, administrator):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        UserFactory(manager=manager)
        ProjectFactory(owner=manager)
        client.force_login(administrator)

        client.post(
            reverse("accounts:user_deactivate", args=[manager.pk]),
            {"successor": str(director.pk), **CONFIRM},
        )

        found = vacancies()
        assert not found["orphaned_reports"].exists()
        assert not found["orphaned_projects"].exists()
