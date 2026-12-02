from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.home, name="home"),
    path("reports/", views.report_page, name="reports"),
    path("reports/updates.csv", views.export_updates, name="export_updates"),
    path("search/", views.search_page, name="search"),
]
