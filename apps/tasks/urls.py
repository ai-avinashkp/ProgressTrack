from django.urls import path

from . import editor_views, screenshot_views, update_views, views

app_name = "tasks"

urlpatterns = [
    path("", views.my_tasks, name="mine"),
    path("new/<uuid:project_pk>/", views.task_create, name="create"),
    path("<uuid:pk>/", views.task_detail, name="detail"),
    path("<uuid:pk>/edit/", views.task_update, name="update"),
    path("<uuid:pk>/status/", views.task_status, name="status"),
    path("<uuid:pk>/reopen/", views.task_reopen, name="reopen"),
    path("<uuid:pk>/delete/", views.task_delete, name="delete"),
    path("<uuid:pk>/assign/", views.task_assign, name="assign"),
    path("<uuid:pk>/unassign/<uuid:assignment_pk>/", views.task_unassign, name="unassign"),
    path("<uuid:pk>/branch/", views.task_branch, name="branch"),
    # Subtasks
    path("<uuid:pk>/subtasks/new/", views.subtask_create, name="subtask_create"),
    path("subtasks/<uuid:pk>/edit/", views.subtask_update, name="subtask_update"),
    path("subtasks/<uuid:pk>/done/", views.subtask_complete, name="subtask_complete"),
    path("subtasks/<uuid:pk>/toggle/", views.subtask_toggle, name="subtask_toggle"),
    path("subtasks/<uuid:pk>/delete/", views.subtask_delete, name="subtask_delete"),
    # Updates
    path("<uuid:pk>/updates/new/", update_views.update_create, name="update_create"),
    path("updates/<uuid:pk>/", update_views.update_detail, name="update_detail"),
    path("updates/<uuid:pk>/edit/", update_views.update_edit, name="update_edit"),
    path("updates/<uuid:pk>/discard/", update_views.update_discard, name="update_discard"),
    path("<uuid:pk>/updates/autosave/", editor_views.update_autosave, name="update_autosave"),
    path("markdown/preview/", editor_views.markdown_preview, name="markdown_preview"),
    # Screenshots — served only through the permission-checked view
    path("updates/<uuid:pk>/screenshots/", screenshot_views.attach_to_update, name="attach_update"),
    path(
        "subtasks/<uuid:pk>/screenshots/", screenshot_views.attach_to_subtask, name="attach_subtask"
    ),
    path("screenshots/<uuid:pk>/", screenshot_views.screenshot_file, name="screenshot"),
    path(
        "screenshots/<uuid:pk>/thumb/",
        screenshot_views.screenshot_file,
        {"thumb": True},
        name="screenshot_thumb",
    ),
    path(
        "screenshots/<uuid:pk>/remove/",
        screenshot_views.screenshot_remove,
        name="screenshot_remove",
    ),
]
