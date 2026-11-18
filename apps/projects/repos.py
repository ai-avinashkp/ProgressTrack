"""Repository URL handling.

Link-building only: no API calls, no tokens, no webhooks. Adding OAuth to read a
private repo would drag credential storage and rate limits into a prototype for
the sake of a hyperlink.

These URLs are attacker-influenced and end up in an `href`, so validation here is
security code, not tidiness — see references/architecture.md §5.7.
"""

import re
from urllib.parse import quote, urlparse

from django.core.exceptions import ValidationError
from django.db import models


class RepoProvider(models.TextChoices):
    GITHUB = "GITHUB", "GitHub"
    GITLAB = "GITLAB", "GitLab"
    BITBUCKET = "BITBUCKET", "Bitbucket"
    OTHER = "OTHER", "Other"


#: Host each provider's URLs must be on. OTHER is unconstrained and gets no
#: derived branch links, because we cannot know that host's URL scheme.
PROVIDER_HOSTS = {
    RepoProvider.GITHUB: {"github.com", "www.github.com"},
    RepoProvider.GITLAB: {"gitlab.com", "www.gitlab.com"},
    RepoProvider.BITBUCKET: {"bitbucket.org", "www.bitbucket.org"},
}

#: git's own rules, trimmed to what matters: no leading/trailing slash or dot, no
#: "..", no space, no ~^:?*[\ and no control characters.
BRANCH_RE = re.compile(r"^(?!/|\.)(?!.*\.\.)(?!.*//)[\w./+-]{1,255}(?<![/.])$")


def validate_repo_url(url, provider=None):
    """Reject anything that is not an https URL on the provider's own host.

    Scheme validation is the part that matters: without it a `javascript:` URL
    stored here becomes stored XSS the moment a template renders it as a link.
    """
    parsed = urlparse(url)

    if parsed.scheme != "https":
        raise ValidationError("Repository URLs must start with https://.")

    if not parsed.netloc:
        raise ValidationError("That does not look like a repository URL.")

    if provider and provider in PROVIDER_HOSTS:
        host = parsed.netloc.lower().split(":")[0]
        if host not in PROVIDER_HOSTS[provider]:
            expected = sorted(PROVIDER_HOSTS[provider])[0]
            raise ValidationError(
                f"A {RepoProvider(provider).label} URL must be on {expected}. "
                f"Choose “Other” for a self-hosted server."
            )

    return url.rstrip("/")


def validate_branch_name(name):
    """Validate against git's ref rules before it is interpolated into a path."""
    if not name:
        return name
    if not BRANCH_RE.match(name):
        raise ValidationError(
            "Not a valid branch name. Use letters, digits, and . _ / + - "
            "(no spaces, no leading or trailing / or .)."
        )
    return name


def _q(branch):
    """Quote for a path segment, keeping the slashes real branches contain."""
    return quote(branch, safe="/")


def branch_url(repo_url, provider, branch):
    """Link to a branch's file listing, or None if the provider is unknown."""
    if not branch:
        return None
    base, b = repo_url.rstrip("/"), _q(branch)

    if provider == RepoProvider.GITHUB:
        return f"{base}/tree/{b}"
    if provider == RepoProvider.GITLAB:
        return f"{base}/-/tree/{b}"
    if provider == RepoProvider.BITBUCKET:
        return f"{base}/src/{b}"
    return None


def compare_url(repo_url, provider, branch, default_branch):
    """Link to a diff of `branch` against the repo's default branch."""
    if not branch or branch == default_branch:
        return None
    base, b, d = repo_url.rstrip("/"), _q(branch), _q(default_branch)

    if provider == RepoProvider.GITHUB:
        return f"{base}/compare/{d}...{b}"
    if provider == RepoProvider.GITLAB:
        return f"{base}/-/compare/{d}...{b}"
    if provider == RepoProvider.BITBUCKET:
        return f"{base}/branches/compare/{b}%0D{d}"
    return None


def pull_request_url(repo_url, provider, branch, default_branch):
    """Link that opens a new PR/MR form with the branches prefilled."""
    if not branch or branch == default_branch:
        return None
    base, b, d = repo_url.rstrip("/"), _q(branch), _q(default_branch)

    if provider == RepoProvider.GITHUB:
        return f"{base}/compare/{d}...{b}?expand=1"
    if provider == RepoProvider.GITLAB:
        return (
            f"{base}/-/merge_requests/new"
            f"?merge_request%5Bsource_branch%5D={quote(branch, safe='')}"
            f"&merge_request%5Btarget_branch%5D={quote(default_branch, safe='')}"
        )
    if provider == RepoProvider.BITBUCKET:
        source, dest = quote(branch, safe=""), quote(default_branch, safe="")
        return f"{base}/pull-requests/new?source={source}&dest={dest}"
    return None
