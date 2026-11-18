from django.urls import path

from . import views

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
]
