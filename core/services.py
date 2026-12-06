"""Money-moving operations. Every function here is the ONLY way balances change."""
from decimal import Decimal

from django.db import transaction

from .models import Account, LedgerEntry, MenuItem, Order, OrderItem, OrderStatusEvent


class PaymentError(Exception):
    """Base class for rejected payments."""


class InvalidPin(PaymentError):
    pass


class InsufficientBalance(PaymentError):
    pass


class AlreadyPaid(PaymentError):
    pass


class AccountInactive(PaymentError):
    pass


class AccountLocked(PaymentError):
    pass


class ItemPriceChanged(PaymentError):
    pass


class ItemUnavailable(Exception):
    pass


class InvalidStatusTransition(Exception):
    pass


@transaction.atomic
def create_order(account, lines):
    """lines = [(menu_item_id, quantity), ...]. Returns an unpaid Order."""
    if not lines:
        raise ValueError("An order needs at least one item.")
    total = Decimal("0")
    order = Order.objects.create(account=account, total=Decimal("0"))
    for menu_item_id, quantity in lines:
        item = MenuItem.objects.get(pk=menu_item_id)
        if not item.available:
            raise ItemUnavailable(f"{item.name} is not available.")
        OrderItem.objects.create(
            order=order, menu_item=item, quantity=quantity, unit_price=item.price
        )
        total += item.price * quantity
    order.total = total
    order.save(update_fields=["total"])
    return order


@transaction.atomic
def top_up(account, amount, idempotency_key, reference="", note="", actor=None):
    """Credit an account. Stands in for the university recharge process."""
    amount = Decimal(amount)
    if amount <= 0:
        raise ValueError("Top-up must be positive.")
    existing = LedgerEntry.objects.filter(idempotency_key=idempotency_key).first()
    if existing:
        return existing
    return LedgerEntry.objects.create(
        account=account,
        amount=amount,
        kind=LedgerEntry.TOPUP,
        reference=reference,
        note=note,
        actor=actor,
        idempotency_key=idempotency_key,
    )


def pay_order(order_id, pin, idempotency_key):
    """Pay for an order from the account balance, exactly once.

    - Retrying with the same key returns the already-paid order (no second charge).
    - Paying an already-paid order with a different key is rejected.
    - Wrong PIN, inactive account or low balance leave everything unchanged.
    - 5 incorrect PIN attempts locks the card for 15 minutes.
    - The server recomputes the total from OrderItem rows; if any item's price
      changed or became unavailable since the order was created, payment is blocked.
    """
    order = Order.objects.get(pk=order_id)

    paid = LedgerEntry.objects.filter(order=order, kind=LedgerEntry.PURCHASE).first()
    if paid:
        if paid.idempotency_key == idempotency_key:
            return order
        raise AlreadyPaid(f"Order {order.number} is already paid.")

    if order.status != Order.PENDING_PAYMENT:
        raise PaymentError(f"Order {order.number} is not awaiting payment.")

    # Recompute total from DB — never trust client or stored total.
    items = list(order.items.select_related("menu_item").all())
    for oi in items:
        if not oi.menu_item.available:
            raise ItemUnavailable(
                f"'{oi.menu_item.name}' is no longer available."
            )
        if oi.menu_item.price != oi.unit_price:
            raise ItemPriceChanged(
                f"Price of '{oi.menu_item.name}' changed from "
                f"{oi.unit_price} to {oi.menu_item.price}."
            )
    computed_total = sum(oi.unit_price * oi.quantity for oi in items)

    account = Account.objects.get(pk=order.account_id)
    if not account.active:
        raise AccountInactive("This account is deactivated.")
    if account.is_locked():
        raise AccountLocked(
            "This card is temporarily locked due to 5 incorrect PIN attempts. Try again in 15 minutes."
        )
    if not account.check_pin(pin):
        account.record_failed_pin()
        raise InvalidPin("Wrong PIN.")
    account.reset_pin_lockout()

    # Money debit and order state transition performed in atomic transaction
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_id)
        account = Account.objects.select_for_update().get(pk=order.account_id)
        if account.balance < computed_total:
            raise InsufficientBalance("Balance is too low for this order.")

        LedgerEntry.objects.create(
            account=account, amount=-computed_total, kind=LedgerEntry.PURCHASE,
            order=order, idempotency_key=idempotency_key,
        )
        order.status = Order.RECEIVED
        order.total = computed_total
        order.payment_key = idempotency_key
        order.save(update_fields=["status", "total", "payment_key"])
        OrderStatusEvent.objects.create(order=order, status=Order.RECEIVED, changed_by=None)

    return order


@transaction.atomic
def update_order_status(order, new_status, actor=None):
    """Advance order to new_status. Forward-only transitions only.

    Raises InvalidStatusTransition if the transition is not permitted.
    Actor is the staff Django User making the change, or None for system transitions.
    """
    order = Order.objects.select_for_update().get(pk=order.pk)

    allowed_next = Order.NEXT_STATUS.get(order.status)
    if new_status is None or new_status != allowed_next:
        raise InvalidStatusTransition(
            f"Cannot move '{order.status}' → '{new_status}'. "
            f"Allowed next: '{allowed_next}'."
        )

    order.status = new_status
    order.save(update_fields=["status"])
    OrderStatusEvent.objects.create(order=order, status=new_status, changed_by=actor)
    return order


# ── Rent calculations (P3) ────────────────────────────────────────────────────

import calendar
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP
import zoneinfo
from django.db.models import Sum

DHAKA_TZ = zoneinfo.ZoneInfo("Asia/Dhaka")


def get_daily_rent(day):
    """Calculate rent for a single calendar day (date object) in Asia/Dhaka time.

    - Day boundary is Asia/Dhaka midnight to next midnight.
    - Sales = sum of absolute purchase amounts on that day.
    - Rule = latest RentRule with effective_from <= day.
    - Rent = max(floor, percent x sales), rounded to whole BDT.
    """
    from .models import RentRule

    day_start = datetime.combine(day, time.min).replace(tzinfo=DHAKA_TZ)
    day_end = day_start + timedelta(days=1)

    purchases = LedgerEntry.objects.filter(
        kind=LedgerEntry.PURCHASE,
        created_at__gte=day_start,
        created_at__lt=day_end,
    )
    raw_sales = purchases.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    sales = abs(raw_sales)

    rule = RentRule.objects.filter(effective_from__lte=day).first()
    if rule:
        floor = rule.floor_bdt_per_day
        percent = rule.percent
        rate = percent / Decimal("100") if percent >= Decimal("1") else percent
    else:
        floor = Decimal("0")
        percent = Decimal("0")
        rate = Decimal("0")

    percent_rent = rate * sales
    raw_rent = max(floor, percent_rent)
    rent = raw_rent.quantize(Decimal("1"), rounding=ROUND_HALF_UP)

    return {
        "date": day,
        "sales": sales,
        "rule": rule,
        "floor": floor,
        "percent": percent,
        "rent": rent,
    }


def calculate_month_rent(year, month):
    """Return daily breakdown and monthly summary for a given year and month."""
    num_days = calendar.monthrange(year, month)[1]
    days = []
    total_sales = Decimal("0")
    total_rent = Decimal("0")

    for d in range(1, num_days + 1):
        day_date = date(year, month, d)
        day_data = get_daily_rent(day_date)
        days.append(day_data)
        total_sales += day_data["sales"]
        total_rent += day_data["rent"]

    return {
        "year": year,
        "month": month,
        "month_name": calendar.month_name[month],
        "days": days,
        "total_sales": total_sales,
        "total_rent": total_rent,
    }

