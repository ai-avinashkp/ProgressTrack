"""Markdown → safe HTML. The only producer of HTML a template may mark `|safe`.

Two stages, and both matter:

1. **markdown-it-py with `html=False`.** Raw HTML typed into Markdown is
   escaped, never passed through. CommonMark plus tables, strikethrough, and
   task lists (`- [ ]`).
2. **nh3 (ammonia) as an allowlist.** Whatever the parser emits — including
   anything a future parser bug or plugin lets through — is cut down to a fixed
   set of tags, attributes, and URL schemes. Stage 1 is the polite filter;
   stage 2 is the one that is allowed to be paranoid.

Rules this enforces (architecture.md §8, §10):

- **URL schemes**: links may be `https`, `http`, or `mailto`. `javascript:`,
  `data:`, `vbscript:` and everything else are removed, however they are cased
  or entity-encoded — nh3 decodes before it checks.
- **Images**: only site-relative URLs (`/…`). A remote image is a tracking
  pixel and a mixed-content risk, and the CSP (`img-src 'self'`) would refuse
  it anyway; screenshots are attached through the upload flow, not hot-linked.
- **No `style`, no `on*` handlers, no `<iframe>/<script>/<style>/<svg>`.** Table
  alignment (which markdown-it writes as `style=`) is dropped on purpose.
- Every link gets `rel="noopener noreferrer nofollow"`.

If any of this configuration changes, existing `_html` columns are stale: write
a data migration that re-renders them (see the *_rerender_markdown migrations).
"""

import nh3
from markdown_it import MarkdownIt
from mdit_py_plugins.tasklists import tasklists_plugin

_parser = (
    MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    .enable("table")
    .enable("strikethrough")
    .use(tasklists_plugin)
)

ALLOWED_TAGS = {
    "p", "br", "hr",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "strong", "em", "del", "s", "code", "pre", "blockquote",
    "ul", "ol", "li", "input",
    "a", "img",
    "table", "thead", "tbody", "tr", "th", "td",
}  # fmt: skip

ALLOWED_ATTRIBUTES = {
    "a": {"href", "title"},
    "img": {"src", "alt", "title"},
    "ol": {"start"},
    "input": {"type", "checked", "disabled"},
}

#: Task-list markup needs these classes to be styled; nothing else may carry one.
ALLOWED_CLASSES = {
    "ul": {"contains-task-list"},
    "li": {"task-list-item"},
    "input": {"task-list-item-checkbox"},
}

URL_SCHEMES = {"https", "http", "mailto"}


def _filter_attribute(tag, attribute, value):
    if tag == "img" and attribute == "src":
        # Site-relative only: "/media/...", never "//host/..." (protocol-relative).
        return value if value.startswith("/") and not value.startswith("//") else None
    if tag == "input":
        # The only <input> allowed is the read-only task-list checkbox.
        if attribute == "type":
            return "checkbox" if value == "checkbox" else None
        if attribute == "disabled":
            return "disabled"
    return value


def sanitize(html):
    return nh3.clean(
        html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        allowed_classes=ALLOWED_CLASSES,
        url_schemes=URL_SCHEMES,
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
        clean_content_tags={"script", "style"},
        attribute_filter=_filter_attribute,
    )


def render_markdown(text):
    """Markdown source → sanitized HTML. Empty in, empty out."""
    if not text or not text.strip():
        return ""
    return sanitize(_parser.render(text))


def plain_text(text):
    """What a reader would actually see, with all markup removed.

    For "is this update empty?" checks: `**  **` or `<!-- -->` is not content.
    """
    return nh3.clean(render_markdown(text), tags=set()).strip()
