from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from .models import Account, LedgerEntry, MenuItem, Order
from .services import (
    AlreadyPaid, InsufficientBalance, InvalidPin, ItemUnavailable,
    create_order, pay_order, top_up,
)


class LedgerTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("s1")
        self.account = Account(user=user, card_uid="CARD-T1")
        self.account.set_pin("1234")
        self.account.save()
        top_up(self.account, "500", "topup-1")
        self.biryani = MenuItem.objects.create(name="Biryani", price=Decimal("180"))
        self.tea = MenuItem.objects.create(name="Tea", price=Decimal("20"))

    def make_order(self):
        return create_order(self.account, [(self.biryani.pk, 2), (self.tea.pk, 1)])  # 380

    def test_order_total_is_calculated(self):
        self.assertEqual(self.make_order().total, Decimal("380"))

    def test_payment_deducts_once_and_marks_received(self):
        order = self.make_order()
        pay_order(order.pk, "1234", "pay-1")
        order.refresh_from_db()
        self.assertEqual(order.status, Order.RECEIVED)
        self.assertEqual(self.account.balance, Decimal("120"))

    def test_same_key_retry_charges_only_once(self):
        order = self.make_order()
        pay_order(order.pk, "1234", "pay-1")
        pay_order(order.pk, "1234", "pay-1")  # network retry / double tap
        self.assertEqual(self.account.balance, Decimal("120"))
        self.assertEqual(LedgerEntry.objects.filter(kind="PURCHASE").count(), 1)

    def test_different_key_on_paid_order_is_rejected(self):
        order = self.make_order()
        pay_order(order.pk, "1234", "pay-1")
        with self.assertRaises(AlreadyPaid):
            pay_order(order.pk, "1234", "pay-2")
        self.assertEqual(self.account.balance, Decimal("120"))

    def test_insufficient_balance_is_rejected_and_nothing_changes(self):
        order = create_order(self.account, [(self.biryani.pk, 3)])  # 540 > 500
        with self.assertRaises(InsufficientBalance):
            pay_order(order.pk, "1234", "pay-1")
        order.refresh_from_db()
        self.assertEqual(order.status, Order.PENDING_PAYMENT)
        self.assertEqual(self.account.balance, Decimal("500"))

    def test_wrong_pin_is_rejected(self):
        order = self.make_order()
        with self.assertRaises(InvalidPin):
            pay_order(order.pk, "0000", "pay-1")
        self.assertEqual(self.account.balance, Decimal("500"))

    def test_unavailable_item_cannot_be_ordered(self):
        self.tea.available = False
        self.tea.save()
        with self.assertRaises(ItemUnavailable):
            create_order(self.account, [(self.tea.pk, 1)])

    def test_ledger_entries_cannot_be_edited_or_deleted(self):
        entry = LedgerEntry.objects.first()
        entry.amount = Decimal("999999")
        with self.assertRaises(RuntimeError):
            entry.save()
        with self.assertRaises(RuntimeError):
            entry.delete()

    def test_topup_retry_credits_once(self):
        top_up(self.account, "500", "topup-1")  # same key as setUp
        self.assertEqual(self.account.balance, Decimal("500"))
