from django.urls import path
from . import views

urlpatterns = [
    path("user/", views.register_user),
    path("login/", views.login_user),
    path("password/", views.change_password),
    path("analyze/", views.analyze),
    path("reports/<int:user_id>/", views.reports),
    path("family/", views.family),
]
