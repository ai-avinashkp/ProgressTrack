"""View-level enforcement of apps/core/policy.py.

Layer 1 of the three enforcement points. This is the one that actually stops a
request; the form and template layers only shape what gets offered.
"""

import logging

from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from .models import AuditAction, record_audit

logger = logging.getLogger("security")


def deny(request, policy_name, target=None):
    """Refuse a request and leave a trail.

    Raises PermissionDenied (403) rather than returning 404. Hiding existence
    behind a 404 is a reasonable pattern elsewhere, but here the queryset
    narrowing in `visible_to()` already prevents enumeration, and a 403 tells an
    employee who followed a stale link something true instead of something
    confusing.
    """
    user = getattr(request, "user", None)
    logger.warning(
        "Permission denied: policy=%s user=%s target=%s",
        policy_name,
        getattr(user, "pk", None),
        getattr(target, "pk", None),
    )
    record_audit(
        AuditAction.PERMISSION_DENIED,
        actor=user if getattr(user, "is_authenticated", False) else None,
        target=target,
        request=request,
        policy=policy_name,
        path=request.path,
    )
    raise PermissionDenied


def policy_required(policy_fn, model=None, pk_kwarg="pk", queryset_attr="objects"):
    """Decorate a view so it cannot run without passing `policy_fn`.

    When `model` is given, the object is fetched and passed to both the policy
    and the view — which removes the failure mode this whole module exists to
    prevent: fetching with a bare `get_object_or_404(Model, pk=pk)` and only
    then remembering to check who is asking.

        # urls.py:  path("tasks/<uuid:pk>/", views.task_detail)
        @policy_required(policy.can_view_task, model=Task)
        def task_detail(request, task): ...

    The pk kwarg is consumed, not forwarded: the view receives the object, so
    re-passing the raw id would only invite someone to re-query with it and skip
    the narrowed manager.
    """

    def decorator(view):
        def wrapped(request, *args, **kwargs):
            if model is None:
                if not policy_fn(request.user):
                    deny(request, policy_fn.__name__)
                return view(request, *args, **kwargs)

            manager = getattr(model, queryset_attr)
            obj = get_object_or_404(manager.all(), pk=kwargs.pop(pk_kwarg, None))

            if not policy_fn(request.user, obj):
                deny(request, policy_fn.__name__, obj)

            return view(request, obj, *args, **kwargs)

        wrapped.__name__ = view.__name__
        wrapped.__doc__ = view.__doc__
        return wrapped

    return decorator


class PolicyRequiredMixin:
    """Class-based-view counterpart of `policy_required`.

        class TaskDetail(PolicyRequiredMixin, DetailView):
            model = Task
            policy = staticmethod(policy.can_view_task)

    Subclasses must set `policy`. A missing one raises rather than defaulting to
    allow: a view that forgot its policy must fail loudly in development, not
    quietly serve data in production.
    """

    policy = None

    def get_policy(self):
        if self.policy is None:
            raise ImproperlyConfiguredPolicy(
                f"{type(self).__name__} must set `policy` (see apps/core/policy.py)."
            )
        return self.policy

    def check_policy(self, obj=None):
        policy_fn = self.get_policy()
        allowed = (
            policy_fn(self.request.user, obj) if obj is not None else policy_fn(self.request.user)
        )
        if not allowed:
            deny(self.request, getattr(policy_fn, "__name__", "policy"), obj)

    def get_object(self, queryset=None):
        obj = super().get_object(queryset)
        self.check_policy(obj)
        return obj

    def dispatch(self, request, *args, **kwargs):
        # Detail/Update/Delete views check in get_object(); list and form views
        # have no object, so check here.
        if not hasattr(self, "get_object"):
            self.check_policy()
        return super().dispatch(request, *args, **kwargs)


class ImproperlyConfiguredPolicy(Exception):
    """A view subclassed PolicyRequiredMixin without declaring its policy."""


class VisibleToUserMixin:
    """Narrow a list view's queryset with `visible_to(request.user)`.

    Every list view uses this instead of `Model.objects.all()`. Filtering in the
    template, or paginating an unnarrowed queryset, leaks both rows and counts.
    """

    def get_queryset(self):
        return super().get_queryset().visible_to(self.request.user)
