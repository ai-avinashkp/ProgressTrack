"""Error pages."""

from django.shortcuts import render


def permission_denied(request, exception=None):
    """403 page.

    Deliberately says "not yours" rather than "does not exist". The narrowed
    querysets already stop enumeration, so a 404 here would only mislead an
    employee who followed a link to work that was reassigned away from them.
    """
    return render(request, "403.html", status=403)
