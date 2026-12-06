from django.urls import path

from . import views_university as v

app_name = "university"

urlpatterns = [
    path("", v.dashboard, name="dashboard"),
    path("accounts/", v.accounts_list, name="accounts"),
]
