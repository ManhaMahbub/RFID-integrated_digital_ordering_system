from django.urls import path

from . import views_me as v

app_name = "me"

urlpatterns = [
    path("", v.me_index, name="index"),
    path("balance/", v.me_balance, name="balance"),
    path("logout/", v.me_logout, name="logout"),
]
