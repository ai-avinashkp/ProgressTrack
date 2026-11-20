"""Tiny helpers for views that answer HTMX with a fragment.

Every HTMX-enhanced view also works as a plain page — links and forms are the
fallback — so a view renders the full template normally and only a partial when
HTMX asked for one. Boosted requests want the whole page, so they get it.
"""


def is_htmx(request):
    return request.headers.get("HX-Request") == "true" and not request.headers.get("HX-Boosted")


def template_for(request, full, partial):
    return partial if is_htmx(request) else full
