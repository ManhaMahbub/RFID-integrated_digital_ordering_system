"""Kiosk views — no authentication required. Public-facing."""
import uuid
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import CardForm, PinForm
from .models import Account, MenuItem, Order
from .services import (
    AccountLocked,
    AlreadyPaid,
    InsufficientBalance,
    InvalidPin,
    ItemPriceChanged,
    ItemUnavailable,
    create_order,
    pay_order,
)

CART_KEY = "kiosk_cart"


def _get_cart(session):
    """Return the kiosk cart dict (creates if absent)."""
    if CART_KEY not in session:
        session[CART_KEY] = {}
    return session[CART_KEY]


def _cart_count(cart):
    return sum(d["qty"] for d in cart.values())


def _cart_total(cart):
    return sum(Decimal(d["unit_price"]) * d["qty"] for d in cart.values())


# ── Kiosk pages ──────────────────────────────────────────────────────────────

def welcome(request):
    return render(request, "kiosk/welcome.html")


def menu(request):
    items = (
        MenuItem.objects
        .filter(available=True, archived=False)
        .order_by("category", "name")
    )
    categories = sorted({item.category for item in items if item.category})
    cart = _get_cart(request.session)
    # Build a set of item IDs already in cart for button state
    cart_ids = {int(k) for k in cart}
    return render(request, "kiosk/menu.html", {
        "items": items,
        "categories": categories,
        "cart_count": _cart_count(cart),
        "cart_total": _cart_total(cart),
        "cart_ids": cart_ids,
        "cart_qty": {int(k): v["qty"] for k, v in cart.items()},
    })


def cart(request):
    raw = _get_cart(request.session)
    cart_items = []
    for item_id, data in raw.items():
        try:
            mi = MenuItem.objects.get(pk=item_id)
            cart_items.append({
                "id": item_id,
                "name": mi.name,
                "menu_item": mi,
                "qty": data["qty"],
                "unit_price": Decimal(data["unit_price"]),
                "subtotal": Decimal(data["unit_price"]) * data["qty"],
            })
        except MenuItem.DoesNotExist:
            pass
    total = sum(c["subtotal"] for c in cart_items)
    return render(request, "kiosk/cart.html", {
        "cart_items": cart_items,
        "total": total,
    })


@require_POST
def cart_add(request, item_id):
    item = get_object_or_404(MenuItem, pk=item_id, available=True, archived=False)
    cart = _get_cart(request.session)
    key = str(item_id)
    if key in cart:
        cart[key]["qty"] += 1
    else:
        cart[key] = {"name": item.name, "qty": 1, "unit_price": str(item.price)}
    request.session.modified = True
    return redirect("kiosk:menu")


@require_POST
def cart_remove(request, item_id):
    cart = _get_cart(request.session)
    cart.pop(str(item_id), None)
    request.session.modified = True
    return redirect("kiosk:cart")


@require_POST
def cart_update(request, item_id):
    cart = _get_cart(request.session)
    key = str(item_id)
    try:
        qty = max(0, int(request.POST.get("qty", 0)))
    except (ValueError, TypeError):
        qty = 1
    if qty == 0:
        cart.pop(key, None)
    elif key in cart:
        cart[key]["qty"] = qty
    request.session.modified = True
    return redirect("kiosk:cart")


@require_POST
def cart_clear(request):
    request.session[CART_KEY] = {}
    return redirect("kiosk:welcome")


# ── Payment flow ─────────────────────────────────────────────────────────────

def pay(request):
    """Step 1: enter card ID."""
    cart = _get_cart(request.session)
    if not cart:
        messages.warning(request, "Your cart is empty.")
        return redirect("kiosk:menu")

    if request.method == "POST":
        form = CardForm(request.POST)
        if form.is_valid():
            card_uid = form.cleaned_data["card_uid"].strip().upper()
            try:
                Account.objects.get(card_uid=card_uid, active=True)
                request.session["kiosk_card_uid"] = card_uid
                return redirect("kiosk:pin")
            except Account.DoesNotExist:
                form.add_error("card_uid", "Card not recognised or account inactive.")
    else:
        form = CardForm()

    return render(request, "kiosk/pay.html", {
        "form": form,
        "cart_count": _cart_count(cart),
    })


def pin(request):
    """Step 2: enter PIN, then create + pay order atomically."""
    cart = _get_cart(request.session)
    card_uid = request.session.get("kiosk_card_uid")

    if not cart or not card_uid:
        return redirect("kiosk:welcome")

    # Validate cart against live DB state before showing PIN entry
    stale = False
    fresh_cart = {}
    stale_msgs = []
    for item_id, data in cart.items():
        try:
            mi = MenuItem.objects.get(pk=item_id)
            if not mi.available or mi.archived:
                stale_msgs.append(f"'{data['name']}' is no longer available and was removed from your cart.")
                stale = True
            elif str(mi.price) != data["unit_price"]:
                stale_msgs.append(
                    f"'{data['name']}' price changed to ৳{mi.price}. Please review your cart."
                )
                data["unit_price"] = str(mi.price)
                fresh_cart[item_id] = data
                stale = True
            else:
                fresh_cart[item_id] = data
        except MenuItem.DoesNotExist:
            stale_msgs.append("An item was removed from the menu.")
            stale = True

    if stale:
        request.session[CART_KEY] = fresh_cart
        for msg in stale_msgs:
            messages.error(request, msg)
        return redirect("kiosk:cart")

    # Build cart summary for display
    cart_items = [
        {
            "name": d["name"],
            "qty": d["qty"],
            "unit_price": Decimal(d["unit_price"]),
            "subtotal": Decimal(d["unit_price"]) * d["qty"],
        }
        for d in cart.values()
    ]
    total = sum(c["subtotal"] for c in cart_items)

    try:
        account = Account.objects.get(card_uid=card_uid, active=True)
    except Account.DoesNotExist:
        messages.error(request, "Card not recognised. Please scan again.")
        return redirect("kiosk:pay")

    if request.method == "POST":
        form = PinForm(request.POST)
        if form.is_valid():
            pin_raw = form.cleaned_data["pin"]
            lines = [(int(k), v["qty"]) for k, v in cart.items()]
            idempotency_key = str(uuid.uuid4())
            try:
                with transaction.atomic():
                    order = create_order(account, lines)
                    pay_order(order.pk, pin_raw, idempotency_key)
            except InvalidPin:
                account.refresh_from_db()
                account.record_failed_pin()
                if account.is_locked():
                    messages.error(request, "Too many incorrect PIN attempts. This card is locked for 15 minutes.")
                else:
                    form.add_error("pin", "Incorrect PIN. Please try again.")
            except AccountLocked as exc:
                messages.error(request, str(exc))
                return render(request, "kiosk/pin.html", {
                    "form": form,
                    "cart_items": cart_items,
                    "total": total,
                    "masked_card": account.masked_card,
                })
            except InsufficientBalance:
                messages.error(request, f"Insufficient balance. Required: ৳{total}.")
                return render(request, "kiosk/pin.html", {
                    "form": form,
                    "cart_items": cart_items,
                    "total": total,
                    "masked_card": account.masked_card,
                })
            except (ItemUnavailable, ItemPriceChanged) as exc:
                messages.error(request, str(exc))
                return redirect("kiosk:cart")
            else:
                # Success — clear payment state
                request.session[CART_KEY] = {}
                request.session.pop("kiosk_card_uid", None)
                return redirect("kiosk:receipt", order.pk)
    else:
        form = PinForm()

    return render(request, "kiosk/pin.html", {
        "form": form,
        "cart_items": cart_items,
        "total": total,
        "masked_card": account.masked_card,
    })


def receipt(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    events = order.status_events.select_related("changed_by").order_by("changed_at")
    return render(request, "kiosk/receipt.html", {
        "order": order,
        "events": events,
    })


def api_order_status(request, order_id):
    """JSON endpoint polled by the receipt page every 5 s."""
    order = get_object_or_404(Order, pk=order_id)
    events = [
        {
            "status": e.status,
            "display": dict(Order.STATUS_CHOICES).get(e.status, e.status),
            "changed_at": e.changed_at.isoformat(),
        }
        for e in order.status_events.order_by("changed_at")
    ]
    return JsonResponse({
        "status": order.status,
        "display": dict(Order.STATUS_CHOICES).get(order.status, order.status),
        "events": events,
    })
