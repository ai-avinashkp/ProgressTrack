"""Authentication forms.

Registration is open to anyone, but grants nothing — see
references/architecture.md §6.1.
"""

from django import forms
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.forms import SetPasswordForm as DjangoSetPasswordForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

User = get_user_model()


class RegistrationForm(forms.Form):
    """Self-service registration.

    Deliberately a plain Form rather than a ModelForm: a ModelForm on User makes
    `role` reachable, and a single mis-specified `fields` list would then let a
    POST body set its own role. Here the field simply does not exist, so
    `role=ADMIN` in the request is structurally impossible to honor.
    """

    full_name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(attrs={"autocomplete": "name", "autofocus": True}),
    )
    email = forms.EmailField(
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="At least 12 characters. Not similar to your name or email.",
    )
    password2 = forms.CharField(
        label="Confirm password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        # __iexact rather than exact: the model lowercases on save, but an
        # existing row from a fixture or the admin might not have been.
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email already exists.")
        return email

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")

        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two password fields do not match.")
            return cleaned

        if p1:
            # Run validators against an unsaved instance so
            # UserAttributeSimilarityValidator can compare against name/email.
            probe = User(
                email=cleaned.get("email", ""),
                full_name=cleaned.get("full_name", ""),
            )
            try:
                validate_password(p1, probe)
            except ValidationError as exc:
                self.add_error("password1", exc)

        return cleaned

    def save(self):
        """Create an inactive, unverified EMPLOYEE.

        Role is not taken from input. create_user() defaults is_active=False;
        only clicking the emailed link activates the account.
        """
        return User.objects.create_user(
            email=self.cleaned_data["email"],
            password=self.cleaned_data["password1"],
            full_name=self.cleaned_data["full_name"],
        )


class EmailLoginForm(forms.Form):
    """Email + password login."""

    email = forms.EmailField(
        widget=forms.EmailInput(attrs={"autocomplete": "email", "autofocus": True}),
    )
    password = forms.CharField(
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        email = (cleaned.get("email") or "").lower().strip()
        password = cleaned.get("password")

        if not (email and password):
            return cleaned

        self.user = authenticate(self.request, username=email, password=password)

        if self.user is None:
            # authenticate() returns None both for bad credentials and for
            # inactive users. Distinguish the "correct password, not yet
            # verified" case so we can send them somewhere useful — but only
            # after the password checks out, so this cannot be used to probe
            # which addresses have accounts.
            if self._is_unverified_but_correct(email, password):
                raise ValidationError(
                    "Your email address is not verified yet. "
                    "Check your inbox for the verification link, or request a new one.",
                    code="unverified",
                )
            raise ValidationError("Incorrect email or password.", code="invalid_login")

        return cleaned

    @staticmethod
    def _is_unverified_but_correct(email, password):
        try:
            candidate = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            return False
        return candidate.check_password(password) and not candidate.is_email_verified

    def get_user(self):
        return self.user


class ResendVerificationForm(forms.Form):
    email = forms.EmailField(
        widget=forms.EmailInput(attrs={"autocomplete": "email", "autofocus": True})
    )

    def clean_email(self):
        return self.cleaned_data["email"].lower().strip()


class PasswordResetRequestForm(forms.Form):
    """Request a reset link.

    Does not validate that the address exists. The view responds identically
    either way, so this form cannot be used to enumerate accounts.
    """

    email = forms.EmailField(
        widget=forms.EmailInput(attrs={"autocomplete": "email", "autofocus": True})
    )

    def clean_email(self):
        return self.cleaned_data["email"].lower().strip()


class SetPasswordForm(DjangoSetPasswordForm):
    """Django's, with autofocus. Validators come from AUTH_PASSWORD_VALIDATORS."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_password1"].widget.attrs["autofocus"] = True


# ---------------------------------------------------------------------------
# People management — administrators only (policy.can_create_user and friends).
# Plain Forms, not ModelForms, for the same reason as RegistrationForm: the set
# of writable fields is spelled out here and nowhere else.
# ---------------------------------------------------------------------------


def supervisor_choices(exclude=None):
    """Everyone who could be a line manager: active, and not an employee.

    `exclude` (a user) removes them and everyone below them, so the dropdown
    cannot offer a choice that would make the reporting line a loop.
    """
    from .models import Role

    people = User.objects.filter(is_active=True).exclude(role=Role.EMPLOYEE)
    if exclude is not None and exclude.pk:
        people = people.exclude(pk__in={exclude.pk, *exclude.reporting_chain_ids()})
    return people.order_by("full_name")


class UserCreateForm(forms.Form):
    full_name = forms.CharField(max_length=150)
    email = forms.EmailField()
    role = forms.ChoiceField(help_text="What they may do. Seeing anything still needs assignment.")
    manager = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        label="Reports to",
        help_text="Their line manager. Directors see everything down their line.",
    )
    job_title = forms.CharField(max_length=120, required=False)

    def __init__(self, *args, **kwargs):
        from .models import Role

        super().__init__(*args, **kwargs)
        self.fields["role"].choices = Role.choices
        self.fields["role"].initial = Role.EMPLOYEE
        self.fields["manager"].queryset = supervisor_choices()

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email already exists.")
        return email

    def clean(self):
        from apps.core import policy

        cleaned = super().clean()
        role, manager = cleaned.get("role"), cleaned.get("manager")
        if role and manager and not policy.can_report_to(User(), manager, target_role=role):
            self.add_error(
                "manager",
                f"A {dict(self.fields['role'].choices)[role]} cannot report to "
                f"{manager.full_name} ({manager.get_role_display()}).",
            )
        return cleaned


class UserEditForm(forms.Form):
    """Name, title, reporting line — and role, when the actor may change it.

    The role field is removed entirely (not disabled) for someone editing
    themselves: a disabled field is still a POST parameter away.
    """

    full_name = forms.CharField(max_length=150)
    job_title = forms.CharField(max_length=120, required=False)
    role = forms.ChoiceField()
    manager = forms.ModelChoiceField(
        queryset=User.objects.none(), required=False, label="Reports to"
    )

    def __init__(self, *args, target, actor, **kwargs):
        from apps.core import policy

        from .models import Role

        super().__init__(*args, **kwargs)
        self.target = target
        self.fields["full_name"].initial = target.full_name
        self.fields["job_title"].initial = (
            getattr(target, "profile", None) and target.profile.job_title
        )
        self.fields["manager"].queryset = supervisor_choices(exclude=target)
        self.fields["manager"].initial = target.manager_id

        if policy.can_manage_roles(actor, target):
            self.fields["role"].choices = Role.choices
            self.fields["role"].initial = target.role
        else:
            del self.fields["role"]

    @property
    def new_role(self):
        return self.cleaned_data.get("role", self.target.role)

    @property
    def role_changing(self):
        return self.new_role != self.target.role

    def clean(self):
        from apps.core import policy

        from .models import ROLE_RANK, Role

        cleaned = super().clean()
        role = self.new_role
        manager = cleaned.get("manager")

        if manager and not policy.can_report_to(self.target, manager, target_role=role):
            self.add_error(
                "manager",
                f"{self.target.full_name} cannot report to {manager.full_name} "
                f"({manager.get_role_display()}) as a {Role(role).label}.",
            )

        # Demoting someone must not leave people reporting to an employee, or
        # to someone now junior to them. Moving them is an explicit hand-over.
        if self.role_changing:
            stranded = [
                r
                for r in self.target.reports.all()
                if ROLE_RANK[Role(r.role)] > ROLE_RANK[Role(role)]
            ]
            if role == Role.EMPLOYEE:
                stranded = list(self.target.reports.all())
            if stranded:
                self.add_error(
                    "role",
                    f"{len(stranded)} "
                    f"{'person reports' if len(stranded) == 1 else 'people report'} "
                    f"to {self.target.full_name} and could not keep doing so. "
                    "Hand their reports over first.",
                )
        return cleaned


class HandOverForm(forms.Form):
    """Pick who takes over someone's reports and projects.

    Two uses. On deactivation (`selectable=False`) everything moves and a
    successor is required whenever there is anything to move — the step HR
    systems insist on so that nobody reports to an empty seat (architecture.md
    §6.4). On its own (`selectable=True`) — filling a vacancy after an interim
    cover — the administrator picks which people and projects move, since the
    cover may have their own team that stays put.
    """

    successor = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label="Hand over to",
        help_text=(
            "Defaults to the person they report to. Pick someone as interim cover if "
            "the role is vacant; you can hand over again when it is filled."
        ),
    )

    def __init__(self, *args, leaver, required=True, selectable=False, **kwargs):
        from apps.projects.models import Project

        from .models import OWNER_ROLES

        super().__init__(*args, **kwargs)
        self.leaver = leaver
        self.selectable = selectable

        if selectable:
            self.fields["reports"] = forms.ModelMultipleChoiceField(
                queryset=leaver.reports.order_by("full_name"),
                required=False,
                widget=forms.CheckboxSelectMultiple,
                label="People who move",
            )
            self.fields["projects"] = forms.ModelMultipleChoiceField(
                queryset=Project.objects.filter(owner=leaver).order_by("code"),
                required=False,
                widget=forms.CheckboxSelectMultiple,
                label="Projects that move",
            )
            self.fields["successor"].help_text = "Usually the permanent hire for the role."
        below = leaver.reporting_chain_ids()
        direct = set(leaver.reports.values_list("pk", flat=True))

        # Their own manager, a peer, or someone promoted from their direct
        # reports — never someone deeper down, which would put a person above
        # their own manager.
        self.fields["successor"].queryset = (
            User.objects.filter(
                is_active=True, email_verified_at__isnull=False, role__in=OWNER_ROLES
            )
            .exclude(pk=leaver.pk)
            .exclude(pk__in=below - direct)
            .order_by("full_name")
        )
        self.fields["successor"].required = required
        if (
            leaver.manager_id
            and self.fields["successor"].queryset.filter(pk=leaver.manager_id).exists()
        ):
            self.fields["successor"].initial = leaver.manager_id

    @property
    def moving_reports(self):
        if self.selectable:
            return list(self.cleaned_data.get("reports") or [])
        return list(self.leaver.reports.all())

    @property
    def moving_projects(self):
        from apps.projects.models import Project

        if self.selectable:
            return list(self.cleaned_data.get("projects") or [])
        return list(Project.objects.filter(owner=self.leaver))

    def clean(self):
        from apps.core import policy

        cleaned = super().clean()
        successor = cleaned.get("successor")
        if successor is None:
            return cleaned

        if self.selectable and not (self.moving_reports or self.moving_projects):
            raise ValidationError("Tick at least one person or project to hand over.")

        blocked = [
            r.full_name
            for r in self.moving_reports
            if r.pk != successor.pk and not policy.can_report_to(r, successor)
        ]
        if blocked:
            self.add_error(
                "successor",
                f"{', '.join(blocked)} cannot report to {successor.full_name} "
                f"({successor.get_role_display()}). Choose someone at least as senior.",
            )
        return cleaned
