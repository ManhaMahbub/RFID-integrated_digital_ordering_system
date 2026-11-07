"""Money-moving operations. Every function here is the ONLY way balances change."""
from decimal import Decimal

from django.db import transaction

from .models import Account, LedgerEntry, MenuItem, Order, OrderItem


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


class ItemUnavailable(Exception):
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
def top_up(account, amount, idempotency_key):
    """Credit an account. Stands in for the university recharge process."""
    amount = Decimal(amount)
    if amount <= 0:
        raise ValueError("Top-up must be positive.")
    existing = LedgerEntry.objects.filter(idempotency_key=idempotency_key).first()
    if existing:
        return existing
    return LedgerEntry.objects.create(
        account=account, amount=amount, kind=LedgerEntry.TOPUP,
        idempotency_key=idempotency_key,
    )


@transaction.atomic
def pay_order(order_id, pin, idempotency_key):
    """Pay for an order from the account balance, exactly once.

    - Retrying with the same key returns the already-paid order (no second charge).
    - Paying an already-paid order with a different key is rejected.
    - Wrong PIN, inactive account or low balance leave everything unchanged.
    """
    order = Order.objects.select_for_update().get(pk=order_id)

    paid = LedgerEntry.objects.filter(order=order, kind=LedgerEntry.PURCHASE).first()
    if paid:
        if paid.idempotency_key == idempotency_key:
            return order
        raise AlreadyPaid(f"Order {order.number} is already paid.")

    if order.status != Order.PENDING_PAYMENT:
        raise PaymentError(f"Order {order.number} is not awaiting payment.")

    account = Account.objects.select_for_update().get(pk=order.account_id)
    if not account.active:
        raise AccountInactive("This account is deactivated.")
    if not account.check_pin(pin):
        raise InvalidPin("Wrong PIN.")
    if account.balance < order.total:
        raise InsufficientBalance("Balance is too low for this order.")

    LedgerEntry.objects.create(
        account=account, amount=-order.total, kind=LedgerEntry.PURCHASE,
        order=order, idempotency_key=idempotency_key,
    )
    order.status = Order.RECEIVED
    order.save(update_fields=["status"])
    return order
