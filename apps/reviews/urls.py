from django.urls import path

from . import views

app_name = "reviews"

urlpatterns = [
    path("", views.queue, name="queue"),
    path("sent-back/", views.sent_back_list, name="sent_back"),
    path("<uuid:pk>/", views.review_detail, name="detail"),
]
