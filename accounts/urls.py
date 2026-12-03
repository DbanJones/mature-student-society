from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("login/dev/", views.dev_login, name="dev_login"),
    path("logout/", views.LogoutView.as_view(), name="logout"),
    path("raven/", views.raven, name="raven"),
    path("terms/", views.terms, name="terms"),
    path("profile/setup/", views.profile_setup, name="profile_setup"),
    path("profile/", views.profile, name="profile"),
    path("profile/password/", views.PasswordChangeView.as_view(), name="password_change"),
    path("waitlist/", views.waitlist, name="waitlist"),
    path("invite/", views.invite, name="invite"),
    path("join/<str:token>/", views.invite_accept, name="invite_accept"),
    path("waitlist/thanks/", views.waitlist_done, name="waitlist_done"),
    path("set-password/<uidb64>/<token>/", views.SetPasswordView.as_view(), name="set_password"),
    path("forgot-password/", views.forgot_password, name="forgot_password"),
    path("forgot-password/sent/", views.forgot_password_sent, name="forgot_password_sent"),
    path("whatsapp/", views.whatsapp, name="whatsapp"),
    path("flairs/<int:pk>/", views.flair_visibility, name="flair_visibility"),
]
