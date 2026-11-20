"""Navigation, home page, breadcrumbs, and theme assets."""

import pytest
from django.contrib.staticfiles import finders
from django.urls import reverse

from apps.tasks.models import TaskStatus
from tests.factories import ProjectFactory, TaskFactory, assign_to_project, assign_to_task

pytestmark = pytest.mark.django_db


class TestNavigation:
    def test_nav_no_longer_carries_projects_or_my_tasks(self, client, manager):
        client.force_login(manager)

        header = client.get(reverse("dashboard:home")).content.decode().split("</header>")[0]

        assert ">My tasks<" not in header
        assert f'href="{reverse("projects:list")}"' not in header

    def test_old_project_list_url_redirects_home_keeping_the_filter(self, client, manager):
        client.force_login(manager)

        response = client.get(reverse("projects:list"), {"q": "portal"})

        assert response.status_code == 302
        assert response.url == f"{reverse('dashboard:home')}?q=portal"


class TestHomeIsTheProjectList:
    def test_lists_visible_projects_with_progress(self, client, manager):
        project = ProjectFactory(owner=manager, name="Portal Rebuild")
        TaskFactory(project=project, progress_percent=40)
        TaskFactory(project=project, progress_percent=60, status=TaskStatus.BLOCKED)
        ProjectFactory(name="Someone Else's")
        client.force_login(manager)

        response = client.get(reverse("dashboard:home"))
        body = response.content.decode()

        assert "Portal Rebuild" in body
        assert "Someone Else" not in body
        row = response.context["rows"][0]
        assert row["progress"] == 50
        assert row["open"] == 2
        assert row["waiting"] == 1
        assert "1 waiting" in body

    def test_counts_only_tasks_the_viewer_may_see(self, client, employee):
        """An employee's numbers match the tasks they can actually open (§6.1)."""
        project = ProjectFactory()
        assign_to_project(employee, project)
        mine = TaskFactory(project=project)
        TaskFactory(project=project)
        TaskFactory(project=project)
        assign_to_task(employee, mine)
        client.force_login(employee)

        row = client.get(reverse("dashboard:home")).context["rows"][0]

        assert row["open"] == 1

    def test_a_task_with_several_assignees_is_counted_once(self, client, manager, employee):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        assign_to_task(employee, task)
        from tests.factories import UserFactory

        assign_to_task(UserFactory(), task)
        client.force_login(manager)

        assert client.get(reverse("dashboard:home")).context["rows"][0]["open"] == 1

    def test_search_filters_and_explains_an_empty_result(self, client, manager):
        ProjectFactory(owner=manager, name="Alpha")
        ProjectFactory(owner=manager, name="Beta")
        client.force_login(manager)

        hit = client.get(reverse("dashboard:home"), {"q": "alp"})
        miss = client.get(reverse("dashboard:home"), {"q": "zzz"})

        assert [r["project"].name for r in hit.context["rows"]] == ["Alpha"]
        assert "Nothing matches" in miss.content.decode()


class TestBreadcrumbs:
    def test_task_page_shows_the_full_trail_below_its_title(self, client, manager):
        project = ProjectFactory(owner=manager, name="Customer Portal")
        task = TaskFactory(project=project, title="Login flow")
        client.force_login(manager)

        body = client.get(reverse("tasks:detail", args=[task.pk])).content.decode()
        trail = body.split('aria-label="Breadcrumb"')[1].split("</nav>")[0]

        assert body.index("<h1") < body.index('aria-label="Breadcrumb"')
        assert reverse("dashboard:home") in trail
        assert "Customer Portal" in trail
        assert f"{reverse('projects:detail', args=[project.pk])}#tasks" in trail
        assert '<span aria-current="page">Login flow</span>' in trail

    def test_project_page_marks_the_project_as_current(self, client, manager):
        project = ProjectFactory(owner=manager, name="Customer Portal")
        client.force_login(manager)

        body = client.get(reverse("projects:detail", args=[project.pk])).content.decode()

        assert '<span aria-current="page">Customer Portal</span>' in body
        assert 'id="tasks"' in body

    def test_sub_pages_link_back_to_the_task(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), title="Login flow")
        client.force_login(manager)

        body = client.get(reverse("tasks:status", args=[task.pk])).content.decode()

        assert f'<a href="{reverse("tasks:detail", args=[task.pk])}">Login flow</a>' in body

    def test_pages_without_a_project_show_no_trail(self, client, administrator):
        client.force_login(administrator)

        body = client.get(reverse("accounts:user_list")).content.decode()

        assert 'aria-label="Breadcrumb"' not in body


class TestTheme:
    def test_stylesheet_and_toggle_script_are_served_as_files(self, client, employee):
        """External files, not inline blocks, so a strict CSP needs no exceptions."""
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert "css/app.css" in body
        assert "js/theme.js" in body
        assert "<style" not in body
        assert 'id="theme-toggle"' in body
        assert finders.find("css/app.css") and finders.find("js/theme.js")

    def test_toggle_is_hidden_until_the_script_enables_it(self, client, employee):
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert 'id="theme-toggle" class="theme-toggle" hidden' in body

    def test_both_themes_define_three_tones_and_a_light_edge(self):
        with open(finders.find("css/app.css"), encoding="utf-8") as fh:
            css = fh.read()
        light = css.split(':root[data-theme="dark"]')[0]
        dark = css.split(':root[data-theme="dark"]')[1].split("}")[0]
        os_dark = css.split("prefers-color-scheme: dark")[1].split("}")[0]

        for token in ("--bg:", "--surface:", "--raised:", "--edge:"):
            assert token in light
            assert token in dark
            assert token in os_dark, f"{token} missing from the OS-preference dark block"

    def test_components_carry_the_edge(self):
        with open(finders.find("css/app.css"), encoding="utf-8") as fh:
            css = fh.read()
        surfaces = css.split(".card, .alert, table {")[1].split("}")[0]

        assert "border: 1px solid var(--edge)" in surfaces


class TestShell:
    """Phase 5 step 1: vendored JS, CSRF for HTMX, CSP-safe configuration."""

    def test_vendored_scripts_are_local_and_pinned(self, client, employee):
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert "vendor/htmx-2.0.4.min.js" in body
        assert "vendor/alpine-csp-3.14.8.min.js" in body
        assert "cdn." not in body and "unpkg" not in body
        for path in (
            "vendor/htmx-2.0.4.min.js",
            "vendor/alpine-csp-3.14.8.min.js",
            "js/components.js",
        ):
            assert finders.find(path), path

    def test_components_register_before_alpine_starts(self, client, employee):
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert body.index("js/components.js") < body.index("alpine-csp-3.14.8")

    def test_htmx_requests_carry_the_csrf_token(self, client, employee):
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert 'hx-headers=\'{"X-CSRFToken": "' in body

    def test_htmx_is_configured_for_a_strict_csp(self, client, employee):
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert '"includeIndicatorStyles": false' in body
        assert '"allowEval": false' in body
        assert "<script>" not in body  # every script is a src= file

    def test_flash_messages_are_dismissible_toasts(self, client, manager):
        project = ProjectFactory(owner=manager)
        client.force_login(manager)

        response = client.post(
            reverse("projects:milestone_create", args=[project.pk]),
            {"name": "Beta", "order": 1},
            follow=True,
        )
        body = response.content.decode()

        assert 'x-data="toast"' in body
        assert "Added milestone Beta" in body

    def test_skip_link_targets_main(self, client, employee):
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert 'href="#main"' in body and 'id="main"' in body


class TestCspReadyTemplates:
    """Guards for the Phase 10 CSP (`'self'` only): no inline code or styling."""

    @staticmethod
    def _templates():
        """Template sources with Django comments removed — prose may mention tags."""
        import pathlib
        import re

        from django.conf import settings

        root = pathlib.Path(settings.BASE_DIR) / "templates"
        strip = re.compile(r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}|{#.*?#}", re.S)
        return {
            p.relative_to(root): strip.sub("", p.read_text(encoding="utf-8"))
            for p in root.rglob("*.html")
        }

    def test_no_style_attributes(self):
        import re

        offenders = [
            str(name)
            for name, text in self._templates().items()
            if re.search(r"<[^>]*\sstyle=\"", text)
        ]

        assert offenders == [], "use the utility classes in static/css/app.css instead"

    def test_no_inline_scripts_or_style_blocks(self):
        import re

        offenders = [
            str(name)
            for name, text in self._templates().items()
            if re.search(r"<script(?![^>]*\ssrc=)[^>]*>|<style[\s>]", text)
        ]

        assert offenders == []

    def test_no_alpine_expressions_in_templates(self):
        """The CSP build of Alpine runs named components only — x-data must name one."""
        import re

        bad = []
        for name, text in self._templates().items():
            for value in re.findall(r'x-data="([^"]*)"', text):
                if not re.fullmatch(r"[A-Za-z]+", value):
                    bad.append(f"{name}: x-data={value!r}")

        assert bad == []

    def test_search_fields_are_labelled(self, client, employee):
        client.force_login(employee)
        assign_to_task(employee, TaskFactory())

        board = client.get(reverse("tasks:mine")).content.decode()

        assert 'class="sr-only" for="id_q">Search tasks' in board
