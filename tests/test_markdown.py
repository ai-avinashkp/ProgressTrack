"""The Markdown pipeline and its XSS corpus (Phase 6 step 1).

The corpus is the "done when" of this phase: every payload below must come out
inert. Assertions are on the *output*, so they hold whichever stage — the
parser's html=False or nh3's allowlist — happened to stop the attack.
"""

import re
from html.parser import HTMLParser

import pytest

from apps.core.markdown import plain_text, render_markdown
from tests.factories import ProjectFactory, SubtaskFactory, TaskFactory, TaskUpdateFactory

XSS_CORPUS = [
    # Raw HTML in Markdown
    "<script>alert(1)</script>",
    "<SCRIPT SRC=//evil.example/x.js></SCRIPT>",
    "<img src=x onerror=alert(1)>",
    "<svg onload=alert(1)>",
    "<iframe src=https://evil.example></iframe>",
    "<style>body{display:none}</style>",
    '<a href="javascript:alert(1)">x</a>',
    '<div style="background:url(javascript:alert(1))">x</div>',
    "<details open ontoggle=alert(1)>",
    "<!-- <script>alert(1)</script> -->",
    '<object data="data:text/html,<script>alert(1)</script>"></object>',
    # Markdown links and images with hostile schemes
    "[x](javascript:alert(1))",
    "[x](JaVaScRiPt:alert(1))",
    "[x](  javascript:alert(1))",
    "[x](java\tscript:alert(1))",
    "[x](&#106;avascript:alert(1))",
    "[x](&#x6A;&#x61;vascript:alert(1))",
    "[x](vbscript:msgbox(1))",
    "[x](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)",
    "![x](javascript:alert(1))",
    "![x](data:image/svg+xml;base64,PHN2ZyBvbmxvYWQ9YWxlcnQoMSk+)",
    "<javascript:alert(1)>",
    "[x][ref]\n\n[ref]: javascript:alert(1)",
    '[x](https://ok.example "title\\" onmouseover=\\"alert(1)")',
    # Attribute and entity tricks
    "**bold** <b onmouseover=alert(1)>hover</b>",
    "`<script>alert(1)</script>`",
    "```html\n<script>alert(1)</script>\n```",
    "| a |\n|---|\n| <img src=x onerror=alert(1)> |",
    "- [ ] <input onfocus=alert(1) autofocus>",
]

#: Every element the pipeline may ever emit. Anything else is a failure.
SAFE_TAGS = {
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "del", "s",
    "code", "pre", "blockquote", "ul", "ol", "li", "input", "a", "img",
    "table", "thead", "tbody", "tr", "th", "td",
}  # fmt: skip
SAFE_URL = re.compile(r"^(https?:|mailto:|/(?!/))", re.I)


class _Inspector(HTMLParser):
    """Collect real elements and attributes — not text that merely looks like them.

    Escaped output such as `&lt;img onerror=…&gt;` is *text* to a browser and
    harmless; this checks what a browser would actually build.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.problems = []

    def handle_starttag(self, tag, attrs):
        if tag not in SAFE_TAGS:
            self.problems.append(f"element <{tag}>")
        for name, value in attrs:
            if name.startswith("on") or name == "style":
                self.problems.append(f"attribute {name} on <{tag}>")
            if name in ("href", "src") and not SAFE_URL.match((value or "").strip()):
                self.problems.append(f"{name}={value!r} on <{tag}>")
        if tag == "input" and dict(attrs).get("type") != "checkbox":
            self.problems.append("non-checkbox <input>")

    handle_startendtag = handle_starttag


@pytest.mark.parametrize("payload", XSS_CORPUS)
def test_xss_corpus_comes_out_inert(payload):
    html = render_markdown(payload)
    inspector = _Inspector()
    inspector.feed(html)

    assert inspector.problems == [], f"{inspector.problems} in {html!r}"


def test_the_inspector_would_catch_a_real_attack():
    """Guard the guard: the checker itself must flag genuine hostile markup."""
    inspector = _Inspector()
    inspector.feed('<a href="javascript:alert(1)" onclick="x">x</a><script></script>')

    assert len(inspector.problems) == 3


class TestWhatDoesRender:
    def test_common_markdown(self):
        html = render_markdown(
            "# Title\n\n**bold** _em_ ~~gone~~ `code`\n\n- one\n- two\n\n1. first\n\n> quoted"
        )

        for fragment in [
            "<h1>",
            "<strong>bold</strong>",
            "<em>em</em>",
            "<s>gone</s>",
            "<code>code</code>",
            "<ul>",
            "<ol>",
            "<blockquote>",
        ]:
            assert fragment in html

    def test_tables(self):
        html = render_markdown("| a | b |\n|:--|--:|\n| 1 | 2 |")

        assert "<table>" in html and "<td>1</td>" in html
        assert "style" not in html  # alignment dropped on purpose (CSP)

    def test_task_lists_are_read_only_checkboxes(self):
        html = render_markdown("- [x] done\n- [ ] todo")

        assert html.count('type="checkbox"') == 2
        assert html.count('disabled="disabled"') == 2
        assert 'checked="checked"' in html

    def test_links_get_rel_and_keep_safe_schemes(self):
        html = render_markdown("[a](https://example.com) [m](mailto:x@example.com)")

        assert 'href="https://example.com"' in html
        assert 'href="mailto:x@example.com"' in html
        assert html.count('rel="noopener noreferrer nofollow"') == 2

    def test_images_only_from_this_site(self):
        html = render_markdown(
            "![here](/media/a.png) ![there](https://cdn.example/b.png) "
            "![sneaky](//cdn.example/c.png)"
        )

        assert 'src="/media/a.png"' in html
        assert "cdn.example" not in html

    def test_typed_html_is_shown_as_text(self):
        """html=False: someone writing about <div> sees the characters they typed."""
        assert "&lt;div&gt;" in render_markdown("Use a <div> here")

    def test_empty_input(self):
        assert render_markdown("") == ""
        assert render_markdown("   \n  ") == ""
        assert render_markdown(None) == ""


class TestPlainText:
    # Typed HTML is not markup here (html=False) — "<b></b>" is visible text — so
    # only Markdown that renders to nothing counts as empty.
    @pytest.mark.parametrize("source", ["**  **", "  \n", "[]()", "***"])
    def test_markup_without_words_is_empty(self, source):
        assert plain_text(source) == ""

    def test_words_survive(self):
        assert plain_text("**Fixed** the `login` bug") == "Fixed the login bug"


@pytest.mark.django_db
class TestModelsKeepHtmlInStep:
    def test_project_description_is_rendered_on_save(self):
        project = ProjectFactory(description_md="**Goal**: <script>x</script>")

        assert "<strong>Goal</strong>" in project.description_html
        assert "<script" not in project.description_html

    def test_update_fields_save_rerenders_only_what_it_touches(self):
        task = TaskFactory(description_md="first")
        task.description_md = "*second*"
        task.save(update_fields=["description_md"])

        task.refresh_from_db()
        assert "<em>second</em>" in task.description_html

    def test_a_save_that_does_not_touch_the_source_leaves_html_alone(self):
        task = TaskFactory(description_md="kept")
        task.title = "renamed"
        task.save(update_fields=["title"])

        task.refresh_from_db()
        assert "kept" in task.description_html

    def test_subtask_and_update_fields(self):
        subtask = SubtaskFactory(guidance_md="- step", completion_md="done **well**")
        update = TaskUpdateFactory(body_md="did `x`", blockers_md="> waiting")

        assert "<li>step</li>" in subtask.guidance_html
        assert "<strong>well</strong>" in subtask.completion_html
        assert "<code>x</code>" in update.body_html
        assert "<blockquote>" in update.blockers_html

    def test_rendered_on_the_page(self, client):
        from django.urls import reverse

        project = ProjectFactory(description_md="**Important** [link](javascript:alert(1))")
        client.force_login(project.owner)

        body = client.get(reverse("projects:detail", args=[project.pk])).content.decode()

        assert "<strong>Important</strong>" in body
        # The refused link stays as visible text; what must never exist is a live one.
        assert 'href="javascript:' not in body
        assert "[link](javascript:alert(1))" in body


def test_templates_mark_only_html_fields_safe():
    """Hard rule 6: `|safe` may only follow a *_html field."""
    import pathlib

    from django.conf import settings

    offenders = []
    for path in (pathlib.Path(settings.BASE_DIR) / "templates").rglob("*.html"):
        for expr in re.findall(r"{{\s*([^}]*?)\|safe\s*}}", path.read_text(encoding="utf-8")):
            if not expr.strip().endswith("_html"):
                offenders.append(f"{path.name}: {expr}")

    assert offenders == []
