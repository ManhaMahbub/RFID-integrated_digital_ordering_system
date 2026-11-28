from django.urls import path

from . import views_staff as v

app_name = "staff"

urlpatterns = [
    # Orders queue
    path("", v.orders, name="orders"),
    path("orders/", v.orders, name="orders"),
    path("orders/<int:order_id>/advance/", v.order_advance, name="order_advance"),

    # Menu management
    path("menu/", v.menu_list, name="menu_list"),
    path("menu/add/", v.menu_add, name="menu_add"),
    path("menu/<int:item_id>/edit/", v.menu_edit, name="menu_edit"),
    path("menu/<int:item_id>/toggle/", v.menu_toggle, name="menu_toggle"),
    path("menu/<int:item_id>/archive/", v.menu_archive, name="menu_archive"),

    # Order history
    path("history/", v.history, name="history"),
    path("history/csv/", v.history_csv, name="history_csv"),

    # Rent statement (P3)
    path("rent/", v.rent_statement, name="rent_statement"),
    path("rent/csv/", v.rent_statement_csv, name="rent_statement_csv"),
]
