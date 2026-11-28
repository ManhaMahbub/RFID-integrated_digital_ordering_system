from django.urls import path

from . import views_kiosk as v

app_name = "kiosk"

urlpatterns = [
    path("", v.welcome, name="welcome"),
    path("menu/", v.menu, name="menu"),
    path("cart/", v.cart, name="cart"),
    path("cart/add/<int:item_id>/", v.cart_add, name="cart_add"),
    path("cart/remove/<int:item_id>/", v.cart_remove, name="cart_remove"),
    path("cart/update/<int:item_id>/", v.cart_update, name="cart_update"),
    path("cart/clear/", v.cart_clear, name="cart_clear"),
    path("pay/", v.pay, name="pay"),
    path("pin/", v.pin, name="pin"),
    path("receipt/<int:order_id>/", v.receipt, name="receipt"),
    path("api/order/<int:order_id>/status/", v.api_order_status, name="api_order_status"),
]
