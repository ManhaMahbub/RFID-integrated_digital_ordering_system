from django.urls import path

from . import views_university as v

app_name = "university"

urlpatterns = [
    path("", v.dashboard, name="dashboard"),
    path("accounts/", v.accounts_list, name="accounts"),
    path("accounts/create/", v.account_create, name="account_create"),
    path("accounts/<int:account_id>/", v.account_detail, name="account_detail"),
    path("accounts/<int:account_id>/topup/", v.account_topup, name="account_topup"),
    path("accounts/<int:account_id>/toggle-active/", v.account_toggle_active, name="account_toggle_active"),
    path("accounts/<int:account_id>/unlock/", v.account_unlock, name="account_unlock"),
    path("accounts/<int:account_id>/reset-pin/", v.account_reset_pin, name="account_reset_pin"),
    path("accounts/<int:account_id>/replace-card/", v.account_replace_card, name="account_replace_card"),
]
