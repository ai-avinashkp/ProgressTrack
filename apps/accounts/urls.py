from django.urls import path

from . import people_views, views

app_name = "accounts"

urlpatterns = [
    path("register/", views.register, name="register"),
    path("verify/resend/", views.resend_verification, name="resend_verification"),
    # <str:token> is the raw, single-use token; the database stores only its hash.
    path("verify/<str:token>/", views.verify_email, name="verify_email"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("password-reset/", views.password_reset_request, name="password_reset"),
    path(
        "password-reset/<str:token>/",
        views.password_reset_confirm,
        name="password_reset_confirm",
    ),
    # People management (administrators).
    path("people/", people_views.user_list, name="user_list"),
    path("people/new/", people_views.user_create, name="user_create"),
    path("people/<uuid:pk>/", people_views.user_edit, name="user_edit"),
    path("people/<uuid:pk>/deactivate/", people_views.user_deactivate, name="user_deactivate"),
    path("people/<uuid:pk>/reactivate/", people_views.user_reactivate, name="user_reactivate"),
    path("people/<uuid:pk>/handover/", people_views.user_handover, name="user_handover"),
    path("people/<uuid:pk>/invite/", people_views.user_resend_invite, name="user_resend_invite"),
    path("people/<uuid:pk>/unlock/", people_views.user_unlock, name="user_unlock"),
]
