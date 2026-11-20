"""People management: the in-app Users page. Administrators only.

Every view runs a policy from apps/core/policy.py first; the services in
.services do the writes and the auditing. Removing access (deactivation, a role
change) goes through the confirmation step in apps/core/confirm.py.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from apps.core import policy
from apps.core.confirm import confirmation_page, is_confirmed
from apps.core.htmx import is_htmx
from apps.core.mixins import policy_required
from apps.core.models import AuditAction, record_audit

from . import throttle
from .forms import HandOverForm, UserCreateForm, UserEditForm
from .models import Profile, Role, User
from .services import (
    change_manager,
    change_role,
    deactivate_user,
    hand_over,
    invite_user,
    reactivate_user,
    resend_invite,
    responsibilities,
    vacancies,
)

PEOPLE_PER_PAGE = 25


def _plural(n, word, plural=None):
    return f"{n} {word if n == 1 else plural or word + 's'}"


def _people(n):
    return _plural(n, "person", "people")


@login_required
@policy_required(policy.can_view_users)
@require_http_methods(["GET"])
def user_list(request):
    people = User.objects.select_related("manager").order_by("full_name")

    q = (request.GET.get("q") or "").strip()
    if q:
        people = people.filter(Q(full_name__icontains=q) | Q(email__icontains=q))
    role = request.GET.get("role")
    if role in Role.values:
        people = people.filter(role=role)
    state = request.GET.get("state")
    if state == "active":
        people = people.filter(is_active=True)
    elif state == "pending":
        people = people.filter(email_verified_at__isnull=True, deactivated_at__isnull=True)
    elif state == "deactivated":
        people = people.filter(deactivated_at__isnull=False)

    page = Paginator(people, PEOPLE_PER_PAGE).get_page(request.GET.get("page"))

    if is_htmx(request) and "page" in request.GET:
        # "Load more": just the next rows, plus the next button if any.
        return render(request, "accounts/people/_people_rows.html", {"page": page})

    return render(
        request,
        "accounts/people/user_list.html",
        {
            "page": page,
            "people": page.object_list,
            "q": q,
            "role": role,
            "state": state,
            "roles": Role.choices,
            "can_create": policy.can_create_user(request.user),
            "vacancies": vacancies(),
        },
    )


@login_required
@policy_required(policy.can_create_user)
@require_http_methods(["GET", "POST"])
def user_create(request):
    form = UserCreateForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        user = invite_user(
            email=data["email"],
            full_name=data["full_name"],
            role=data["role"],
            manager=data["manager"],
            job_title=data["job_title"],
            actor=request.user,
            request=request,
        )
        messages.success(
            request,
            f"Invited {user.full_name}. They'll get an email to set their password. "
            "They see nothing until someone assigns them work.",
        )
        return redirect("accounts:user_list")

    return render(request, "accounts/people/user_form.html", {"form": form, "target": None})


@login_required
@policy_required(policy.can_edit_user, model=User)
@require_http_methods(["GET", "POST"])
def user_edit(request, target):
    form = UserEditForm(request.POST or None, target=target, actor=request.user)

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data

        if form.role_changing and not is_confirmed(request):
            new_label = Role(form.new_role).label
            return confirmation_page(
                request,
                title=f"Make {target.full_name} a {new_label}?",
                summary=(
                    f"{target.full_name} changes from {target.get_role_display()} to {new_label}."
                ),
                consequences=[
                    "What they are allowed to do changes the moment you confirm.",
                    "What they can see still depends on assignment and reporting lines.",
                    "Django admin access is granted with this role and removed without it."
                    if Role.ADMIN in (form.new_role, target.role)
                    else "",
                ],
                action_label="Change role",
                cancel_url=reverse("accounts:user_list"),
            )

        target.full_name = data["full_name"]
        target.save(update_fields=["full_name"])
        Profile.objects.update_or_create(user=target, defaults={"job_title": data["job_title"]})
        change_manager(target, data["manager"], actor=request.user, request=request)
        if form.role_changing:
            change_role(target, form.new_role, actor=request.user, request=request)

        messages.success(request, f"Saved {target.full_name}.")
        return redirect("accounts:user_list")

    return render(
        request,
        "accounts/people/user_form.html",
        {
            "form": form,
            "target": target,
            "duties": responsibilities(target),
            "can_deactivate": policy.can_deactivate_user(request.user, target),
            "sign_in_locked": throttle.is_email_locked(target.email),
        },
    )


@login_required
@policy_required(policy.can_deactivate_user, model=User)
@require_http_methods(["GET", "POST"])
def user_deactivate(request, target):
    """Offboard someone. If they manage people or own projects, a successor is
    required in the same step, so nothing is left reporting to an empty seat."""
    if target.is_deactivated:
        messages.info(request, f"{target.full_name} is already deactivated.")
        return redirect("accounts:user_list")

    duties = responsibilities(target)
    needs_successor = bool(duties["reports"] or duties["projects"])
    # Not `request.POST or None`: with nothing to hand over the form has no
    # fields, and an empty POST must still count as submitted.
    form = HandOverForm(
        request.POST if request.method == "POST" else None,
        leaver=target,
        required=needs_successor,
    )

    if request.method == "POST" and form.is_valid():
        successor = form.cleaned_data.get("successor") if needs_successor else None

        if not is_confirmed(request):
            consequences = [
                f"{target.full_name} is signed out and cannot sign in again.",
                "Their past updates and assignments stay on the record.",
            ]
            if successor:
                consequences += [
                    f"{_people(len(duties['reports']))} will report to "
                    f"{successor.full_name} instead."
                    if duties["reports"]
                    else "",
                    f"{_plural(len(duties['projects']), 'project')} will be owned by "
                    f"{successor.full_name}."
                    if duties["projects"]
                    else "",
                ]
            if duties["open_tasks"]:
                consequences.append(
                    f"They still hold {_plural(duties['open_tasks'], 'open task')}. Those stay "
                    "assigned to them until a manager reassigns them."
                )
            consequences.append("You can reactivate the account later.")
            return confirmation_page(
                request,
                title=f"Deactivate {target.full_name}?",
                summary=f"{target.full_name} ({target.get_role_display()}) loses all access.",
                consequences=consequences,
                action_label="Deactivate",
                cancel_url=reverse("accounts:user_edit", args=[target.pk]),
            )

        deactivate_user(target, actor=request.user, successor=successor, request=request)
        messages.success(request, f"Deactivated {target.full_name}.")
        return redirect("accounts:user_list")

    return render(
        request,
        "accounts/people/user_deactivate.html",
        {"form": form, "target": target, "duties": duties, "needs_successor": needs_successor},
    )


@login_required
@policy_required(policy.can_edit_user, model=User)
@require_http_methods(["GET", "POST"])
def user_handover(request, target):
    """Pass someone's reports and projects to another person.

    For filling a vacancy: after a deactivation handed work to an interim
    cover, this moves it on to the permanent hire.
    """
    duties = responsibilities(target)
    form = HandOverForm(request.POST or None, leaver=target, selectable=True)

    if request.method == "POST" and form.is_valid():
        successor = form.cleaned_data["successor"]
        reports, projects = form.moving_reports, form.moving_projects
        if not is_confirmed(request):
            return confirmation_page(
                request,
                title=f"Hand over to {successor.full_name}?",
                summary=f"Chosen responsibilities move from {target.full_name} to "
                f"{successor.full_name}.",
                consequences=[
                    f"{_people(len(reports))} will report to {successor.full_name}: "
                    + ", ".join(r.full_name for r in reports)
                    + "."
                    if reports
                    else "",
                    f"{_plural(len(projects), 'project')} will be owned by "
                    f"{successor.full_name}: " + ", ".join(p.code for p in projects) + "."
                    if projects
                    else "",
                    f"{target.full_name} keeps their account, their role, and anything "
                    "you did not tick.",
                ],
                action_label="Hand over",
                cancel_url=reverse("accounts:user_edit", args=[target.pk]),
                danger=False,
            )
        moved = hand_over(
            target,
            successor,
            actor=request.user,
            request=request,
            reports=reports,
            projects=projects,
        )
        messages.success(
            request,
            f"Moved {_plural(moved['reports'], 'report')} and "
            f"{_plural(moved['projects'], 'project')} to {successor.full_name}.",
        )
        return redirect("accounts:user_list")

    return render(
        request,
        "accounts/people/user_handover.html",
        {"form": form, "target": target, "duties": duties},
    )


@login_required
@policy_required(policy.can_deactivate_user, model=User)
@require_http_methods(["POST"])
def user_reactivate(request, target):
    if not target.is_deactivated:
        messages.info(request, f"{target.full_name} is not deactivated.")
        return redirect("accounts:user_list")

    if not is_confirmed(request):
        return confirmation_page(
            request,
            title=f"Reactivate {target.full_name}?",
            summary=f"{target.full_name} can sign in again as {target.get_role_display()}.",
            consequences=[
                "They regain access to whatever they are still assigned to.",
                "Their old reports and projects do not come back automatically.",
                ""
                if target.is_email_verified
                else "They never set a password, so send them a fresh invitation afterwards.",
            ],
            action_label="Reactivate",
            cancel_url=reverse("accounts:user_list"),
            danger=False,
        )

    reactivate_user(target, actor=request.user, request=request)
    messages.success(request, f"Reactivated {target.full_name}.")
    return redirect("accounts:user_list")


@login_required
@policy_required(policy.can_edit_user, model=User)
@require_http_methods(["POST"])
def user_unlock(request, target):
    """Clear a sign-in lockout early, for someone who has called for help.

    Clears the per-email counter only. Their IP counter is shared with whoever
    else is on that network, and lifting it could also lift a lock on an attacker.
    """
    throttle.unlock(email=target.email)
    record_audit(AuditAction.LOGIN_UNLOCKED, actor=request.user, target=target, request=request)
    messages.success(request, f"{target.full_name} can try signing in again.")
    return redirect("accounts:user_edit", pk=target.pk)


@login_required
@policy_required(policy.can_edit_user, model=User)
@require_http_methods(["POST"])
def user_resend_invite(request, target):
    if not target.is_pending_invite:
        messages.info(request, f"{target.full_name} has already set up their account.")
    else:
        resend_invite(target, actor=request.user, request=request)
        messages.success(request, f"Sent a new invitation to {target.email}.")
    return redirect("accounts:user_list")
