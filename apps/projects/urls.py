from django.urls import path

from . import views

app_name = "projects"

urlpatterns = [
    path("", views.project_list, name="list"),
    path("new/", views.project_create, name="create"),
    path("<uuid:pk>/", views.project_detail, name="detail"),
    path("<uuid:pk>/edit/", views.project_update, name="update"),
    path("<uuid:pk>/status/", views.project_status, name="status"),
    path("<uuid:pk>/delete/", views.project_delete, name="delete"),
    path("<uuid:pk>/assign/", views.project_assign, name="assign"),
    path(
        "<uuid:pk>/unassign/<uuid:assignment_pk>/",
        views.project_unassign,
        name="unassign",
    ),
    path("<uuid:pk>/milestones/new/", views.milestone_create, name="milestone_create"),
    path("<uuid:pk>/repositories/new/", views.repository_add, name="repository_add"),
    path(
        "<uuid:pk>/repositories/<uuid:repo_pk>/delete/",
        views.repository_delete,
        name="repository_delete",
    ),
]
