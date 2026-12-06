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
    path("catering-staff/", v.catering_staff_list, name="catering_staff"),
    path("catering-staff/create/", v.catering_staff_create, name="catering_staff_create"),
    path("catering-staff/<int:user_id>/toggle-active/", v.catering_staff_toggle, name="catering_staff_toggle"),
    path("catering-staff/<int:user_id>/reset-password/", v.catering_staff_reset_password, name="catering_staff_reset_password"),
    path("transactions/", v.transactions_list, name="transactions"),
    path("transactions/csv/", v.transactions_csv, name="transactions_csv"),
    path("audit-log/", v.audit_log, name="audit_log"),
    path("rent/", v.rent_statement, name="rent_statement"),
    path("rent/csv/", v.rent_statement_csv, name="rent_statement_csv"),
]
