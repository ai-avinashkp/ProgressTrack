"""The "Are you sure?" step in front of consequential actions.

Which actions get one (architecture.md §6.3): anything that removes access or
work — delete, unassign, cancel or close, deactivate, change a role, hand a
project over — and anything that *grants* access, which here means assignment.
Creating a project or task does not ask; it grants nothing on its own.

How it works, without JavaScript:

    if not is_confirmed(request):
        return confirmation_page(request, title=..., summary=..., ...)
    ...perform the action...

The first POST (from the button on the detail page, or a submitted form)
renders a page describing exactly what will happen, carrying the original
POST fields as hidden inputs. Its button re-POSTs them plus `confirmed=1`.
Because the view runs again from the top, every policy and form check is
re-evaluated on the confirming request — the confirmation page grants nothing.

This is a guard against mistakes, not an authorization layer. The policy check
has already run before a confirmation page can render.
"""

from django.shortcuts import render

CONFIRM_FIELD = "confirmed"

#: Never echoed back into the hidden inputs: CSRF gets a fresh token from the
#: template tag, and the confirm flag is what this step adds.
_NOT_CARRIED = {"csrfmiddlewaretoken", CONFIRM_FIELD}


def is_confirmed(request):
    return request.method == "POST" and request.POST.get(CONFIRM_FIELD) == "1"


def confirmation_page(
    request,
    *,
    title,
    summary,
    consequences=(),
    action_label,
    cancel_url,
    danger=True,
):
    """Render the confirmation step for the current POST.

    `summary` is one sentence saying what will happen; `consequences` is a list
    of plain-language effects ("They lose access to this project immediately").
    """
    carried = [
        (name, value)
        for name, values in request.POST.lists()
        if name not in _NOT_CARRIED
        for value in values
    ]
    return render(
        request,
        "confirm.html",
        {
            "title": title,
            "summary": summary,
            "consequences": [c for c in consequences if c],
            "action_label": action_label,
            "cancel_url": cancel_url,
            "danger": danger,
            "carried": carried,
            "confirm_field": CONFIRM_FIELD,
            "action_url": request.get_full_path(),
        },
    )
