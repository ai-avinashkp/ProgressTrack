"""Template access to apps/core/policy.py.

    {% load policy_tags %}
    {% if user|can:"assign_task"|on:task %}...{% endif %}
    {% can "review_update" update as may_review %}

This layer hides controls. It is NOT enforcement — a hidden button is still a
reachable URL. The view must run the same policy (apps/core/mixins.py).
"""

from django import template

from apps.core import policy

register = template.Library()


@register.simple_tag
def can(policy_name, user, obj=None):
    """Evaluate a policy by name.

    An unknown name raises rather than returning False. A typo in a template
    would otherwise silently hide a control forever, and that failure is close
    to invisible in review.
    """
    policy_fn = getattr(policy, f"can_{policy_name}", None) or getattr(policy, policy_name, None)

    if policy_fn is None or not callable(policy_fn):
        raise template.TemplateSyntaxError(
            f"Unknown policy {policy_name!r}. Available policies live in apps/core/policy.py."
        )

    return policy_fn(user, obj) if obj is not None else policy_fn(user)


@register.filter(name="has_role")
def has_role(user, role_name):
    return getattr(user, "role", None) == role_name
