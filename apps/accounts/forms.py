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
