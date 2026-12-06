import io
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from PIL import Image

from .admin import OrderStatusEventAdmin, PriceChangeAdmin
from .forms import MenuItemForm
from .models import (
    Account,
    LedgerEntry,
    MenuItem,
    Order,
    OrderItem,
    OrderStatusEvent,
    PriceChange,
    RentRule,
)
from .services import (
    AccountLocked,
    AlreadyPaid,
    DHAKA_TZ,
    InsufficientBalance,
    InvalidPin,
    InvalidStatusTransition,
    ItemPriceChanged,
    ItemUnavailable,
    calculate_month_rent,
    create_order,
    get_daily_rent,
    pay_order,
    top_up,
    update_order_status,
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


class PaymentGuardTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("guard_user")
        self.account = Account.objects.create(user=user, card_uid="CARD-GUARD")
        self.account.set_pin("1111")
        self.account.save()
        top_up(self.account, "1000", "guard-topup")
        self.item = MenuItem.objects.create(name="Burger", price=Decimal("140.00"), available=True)

    def test_price_snapshot_after_price_change(self):
        order = create_order(self.account, [(self.item.pk, 2)])
        self.item.price = Decimal("160.00")
        self.item.save()
        order_item = order.items.first()
        self.assertEqual(order_item.unit_price, Decimal("140.00"))
        self.assertEqual(order.total, Decimal("280.00"))

    def test_payment_blocks_if_price_changed_before_payment(self):
        order = create_order(self.account, [(self.item.pk, 1)])
        self.item.price = Decimal("150.00")
        self.item.save()
        with self.assertRaises(ItemPriceChanged):
            pay_order(order.pk, "1111", "key-price-changed")

    def test_payment_blocks_if_item_made_unavailable_before_payment(self):
        order = create_order(self.account, [(self.item.pk, 1)])
        self.item.available = False
        self.item.save()
        with self.assertRaises(ItemUnavailable):
            pay_order(order.pk, "1111", "key-item-unavailable")


class StatusTransitionTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("staff_trans", is_staff=True)
        self.staff_user = user
        account = Account.objects.create(
            user=get_user_model().objects.create_user("student_trans"),
            card_uid="CARD-TRANS",
        )
        account.set_pin("1111")
        account.save()
        top_up(account, "500", "topup-trans")
        item = MenuItem.objects.create(name="Tea", price=Decimal("20.00"))
        self.order = create_order(account, [(item.pk, 1)])
        pay_order(self.order.pk, "1111", "pay-trans")
        self.order.refresh_from_db()

    def test_valid_forward_transitions(self):
        self.assertEqual(self.order.status, Order.RECEIVED)
        update_order_status(self.order, Order.PREPARING, actor=self.staff_user)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.PREPARING)

        update_order_status(self.order, Order.READY, actor=self.staff_user)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.READY)

        update_order_status(self.order, Order.SERVED, actor=self.staff_user)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.SERVED)

    def test_backward_transition_rejected(self):
        update_order_status(self.order, Order.PREPARING, actor=self.staff_user)
        with self.assertRaises(InvalidStatusTransition):
            update_order_status(self.order, Order.RECEIVED, actor=self.staff_user)

    def test_skip_transition_rejected(self):
        with self.assertRaises(InvalidStatusTransition):
            update_order_status(self.order, Order.READY, actor=self.staff_user)

    def test_transition_from_served_rejected(self):
        update_order_status(self.order, Order.PREPARING, actor=self.staff_user)
        update_order_status(self.order, Order.READY, actor=self.staff_user)
        update_order_status(self.order, Order.SERVED, actor=self.staff_user)
        with self.assertRaises(InvalidStatusTransition):
            update_order_status(self.order, Order.PREPARING, actor=self.staff_user)

    def test_order_status_event_logged(self):
        update_order_status(self.order, Order.PREPARING, actor=self.staff_user)
        event = self.order.status_events.filter(status=Order.PREPARING).first()
        self.assertIsNotNone(event)
        self.assertEqual(event.changed_by, self.staff_user)


class PinHashTests(TestCase):
    def test_pin_is_not_stored_as_plaintext(self):
        user = get_user_model().objects.create_user("pin_user")
        account = Account(user=user, card_uid="CARD-PIN1")
        account.set_pin("1234")
        account.save()
        self.assertNotEqual(account.pin_hash, "1234")
        self.assertNotIn("1234", account.pin_hash)
        self.assertTrue(account.pin_hash.startswith("pbkdf2_"))

    def test_pin_check_succeeds_and_fails_appropriately(self):
        user = get_user_model().objects.create_user("pin_user_2")
        account = Account(user=user, card_uid="CARD-PIN2")
        account.set_pin("5678")
        account.save()
        self.assertTrue(account.check_pin("5678"))
        self.assertFalse(account.check_pin("0000"))


class MaskedCardTests(TestCase):
    def test_masked_card_shows_last_four(self):
        user = get_user_model().objects.create_user("mask_u1")
        account = Account(user=user, card_uid="CARD0001")
        self.assertEqual(account.masked_card, "****0001")

    def test_short_card_masking(self):
        user = get_user_model().objects.create_user("mask_u2")
        account = Account(user=user, card_uid="12")
        self.assertEqual(account.masked_card, "****")


class AccessControlTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.student = get_user_model().objects.create_user("student_acl", password="pass")
        self.staff = get_user_model().objects.create_user("staff_acl", password="pass", is_staff=True)

    def test_anonymous_user_redirected_from_staff_orders(self):
        response = self.client.get(reverse("staff:orders"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_anonymous_user_redirected_from_staff_menu(self):
        response = self.client.get(reverse("staff:menu_list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_non_staff_user_gets_403_on_staff_orders(self):
        self.client.login(username="student_acl", password="pass")
        response = self.client.get(reverse("staff:orders"))
        self.assertEqual(response.status_code, 403)

    def test_staff_user_can_access_staff_pages(self):
        self.client.login(username="staff_acl", password="pass")
        response = self.client.get(reverse("staff:orders"))
        self.assertEqual(response.status_code, 200)


class KioskViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.item = MenuItem.objects.create(name="Kiosk Burger", price=Decimal("150.00"), available=True)
        self.archived_item = MenuItem.objects.create(name="Old Item", price=Decimal("100.00"), archived=True)
        user = get_user_model().objects.create_user("kiosk_cust")
        self.account = Account.objects.create(user=user, card_uid="CARD-KIOSK")
        self.account.set_pin("1111")
        self.account.save()
        top_up(self.account, "500.00", "kiosk-topup")

    def test_welcome_page_renders(self):
        response = self.client.get(reverse("kiosk:welcome"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Hungry? Order in Seconds")

    def test_menu_page_shows_only_available_unarchived_items(self):
        response = self.client.get(reverse("kiosk:menu"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kiosk Burger")
        self.assertNotContains(response, "Old Item")

    def test_cart_add_and_view(self):
        self.client.post(reverse("kiosk:cart_add", args=[self.item.pk]))
        response = self.client.get(reverse("kiosk:cart"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kiosk Burger")
        self.assertContains(response, "150.00")

    def test_cart_clear(self):
        self.client.post(reverse("kiosk:cart_add", args=[self.item.pk]))
        response = self.client.post(reverse("kiosk:cart_clear"))
        self.assertRedirects(response, reverse("kiosk:welcome"))
        cart_resp = self.client.get(reverse("kiosk:cart"))
        self.assertContains(cart_resp, "Your cart is currently empty")

    def test_order_created_only_when_payment_succeeds(self):
        # Add to cart
        self.client.post(reverse("kiosk:cart_add", args=[self.item.pk]))
        # Submit card
        self.client.post(reverse("kiosk:pay"), {"card_uid": "CARD-KIOSK"})
        # Wrong pin -> no order created
        self.client.post(reverse("kiosk:pin"), {"pin": "0000"})
        self.assertEqual(Order.objects.count(), 0)
        # Correct pin -> order created and paid
        self.client.post(reverse("kiosk:pin"), {"pin": "1111"})
        self.assertEqual(Order.objects.count(), 1)
        order = Order.objects.first()
        self.assertEqual(order.status, Order.RECEIVED)

    def test_receipt_live_status_api(self):
        order = create_order(self.account, [(self.item.pk, 1)])
        pay_order(order.pk, "1111", "key-receipt-test")
        response = self.client.get(reverse("kiosk:api_order_status", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], Order.RECEIVED)
        self.assertEqual(len(data["events"]), 1)


class HistoryFilterTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.staff = get_user_model().objects.create_user("staff_hist", password="pass", is_staff=True)
        user = get_user_model().objects.create_user("stud_hist")
        account = Account.objects.create(user=user, card_uid="CARD-HIST")
        account.set_pin("1111")
        account.save()
        top_up(account, "1000", "hist-topup")
        item = MenuItem.objects.create(name="Roll", price=Decimal("60.00"))
        self.order1 = create_order(account, [(item.pk, 1)])
        pay_order(self.order1.pk, "1111", "hist-pay-1")

    def test_history_requires_staff(self):
        response = self.client.get(reverse("staff:history"))
        self.assertEqual(response.status_code, 302)

    def test_history_filters_by_order_number(self):
        self.client.login(username="staff_hist", password="pass")
        response = self.client.get(reverse("staff:history"), {"order_number": self.order1.number})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.order1.number)

    def test_history_filters_by_status(self):
        self.client.login(username="staff_hist", password="pass")
        response = self.client.get(reverse("staff:history"), {"status": Order.RECEIVED})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.order1.number)

    def test_history_csv_export(self):
        self.client.login(username="staff_hist", password="pass")
        response = self.client.get(reverse("staff:history_csv"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        content = b"".join(response.streaming_content).decode("utf-8")
        self.assertIn("Order #", content)
        self.assertIn(self.order1.number, content)


class ImageValidationTests(TestCase):
    def make_image_file(self, fmt="JPEG", size=(100, 100)):
        buf = io.BytesIO()
        img = Image.new("RGB", size, color="blue")
        img.save(buf, format=fmt)
        ext = "jpg" if fmt == "JPEG" else fmt.lower()
        return SimpleUploadedFile(f"test.{ext}", buf.getvalue(), content_type=f"image/{fmt.lower()}")

    def test_valid_jpeg_png_webp_accepted(self):
        for fmt, ct in [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp")]:
            img_file = self.make_image_file(fmt)
            form = MenuItemForm(
                data={"name": f"Item {fmt}", "price": "100.00", "available": True},
                files={"image": img_file},
            )
            self.assertTrue(form.is_valid(), f"{fmt} should be accepted: {form.errors}")

    def test_invalid_image_type_rejected(self):
        bad_file = SimpleUploadedFile("test.txt", b"plain text", content_type="text/plain")
        form = MenuItemForm(
            data={"name": "Bad File", "price": "50.00"},
            files={"image": bad_file},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("image", form.errors)

    def test_image_exceeding_2mb_rejected(self):
        large_bytes = b"0" * (2 * 1024 * 1024 + 100)
        oversized = SimpleUploadedFile("big.jpg", large_bytes, content_type="image/jpeg")
        form = MenuItemForm(
            data={"name": "Big Image", "price": "50.00"},
            files={"image": oversized},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("image", form.errors)


class AuditModelTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("audit_user", is_staff=True)
        self.item = MenuItem.objects.create(name="Audit Item", price=Decimal("100.00"))

    def test_price_change_model_records_edit(self):
        pc = PriceChange.objects.create(
            item=self.item,
            old_price=Decimal("100.00"),
            new_price=Decimal("120.00"),
            changed_by=self.user,
        )
        self.assertEqual(pc.old_price, Decimal("100.00"))
        self.assertEqual(pc.new_price, Decimal("120.00"))
        self.assertEqual(pc.changed_by, self.user)

    def test_price_change_readonly_in_admin(self):
        admin_instance = PriceChangeAdmin(PriceChange, None)
        self.assertFalse(admin_instance.has_add_permission(None))
        self.assertFalse(admin_instance.has_delete_permission(None))

    def test_order_status_event_readonly_in_admin(self):
        admin_instance = OrderStatusEventAdmin(OrderStatusEvent, None)
        self.assertFalse(admin_instance.has_add_permission(None))
        self.assertFalse(admin_instance.has_delete_permission(None))


class StudentBalanceTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = get_user_model().objects.create_user("student_me")
        self.account = Account.objects.create(user=user, card_uid="CARD9999")
        self.account.set_pin("4321")
        self.account.save()
        top_up(self.account, "750.00", "topup-me-test")

    def test_me_login_success(self):
        response = self.client.post(reverse("me:index"), {
            "card_uid": "CARD9999",
            "pin": "4321",
        })
        self.assertRedirects(response, reverse("me:balance"))
        self.assertIn("me_account_id", self.client.session)
        self.assertEqual(self.client.session["me_account_id"], self.account.pk)

    def test_me_login_wrong_pin(self):
        response = self.client.post(reverse("me:index"), {
            "card_uid": "CARD9999",
            "pin": "0000",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Incorrect PIN")
        self.assertNotIn("me_account_id", self.client.session)

    def test_me_login_unknown_card(self):
        response = self.client.post(reverse("me:index"), {
            "card_uid": "CARDUNKNOWN",
            "pin": "1234",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Card not found or account inactive")

    def test_me_balance_requires_session(self):
        response = self.client.get(reverse("me:balance"))
        self.assertRedirects(response, reverse("me:index"))

    def test_me_balance_shows_balance_and_masked_card(self):
        self.client.post(reverse("me:index"), {"card_uid": "CARD9999", "pin": "4321"})
        response = self.client.get(reverse("me:balance"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "750.00")
        self.assertContains(response, "****9999")

    def test_me_balance_expires_after_2_minutes(self):
        from datetime import datetime, timedelta
        from django.utils import timezone

        self.client.post(reverse("me:index"), {"card_uid": "CARD9999", "pin": "4321"})
        session = self.client.session
        # Manually set session expiry to 5 minutes ago
        past = timezone.now() - timedelta(minutes=5)
        session["me_expires"] = past.isoformat()
        session.save()

        response = self.client.get(reverse("me:balance"))
        self.assertRedirects(response, reverse("me:index"))
        self.assertNotIn("me_account_id", self.client.session)

    def test_me_balance_limits_to_50_transactions(self):
        # Create 55 transactions
        for i in range(1, 56):
            top_up(self.account, "10.00", f"topup-extra-{i}")
        self.client.post(reverse("me:index"), {"card_uid": "CARD9999", "pin": "4321"})
        response = self.client.get(reverse("me:balance"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["entries"]), 50)

    def test_me_logout_clears_session(self):
        self.client.post(reverse("me:index"), {"card_uid": "CARD9999", "pin": "4321"})
        response = self.client.post(reverse("me:logout"))
        self.assertRedirects(response, reverse("me:index"))
        self.assertNotIn("me_account_id", self.client.session)


class RentStatementTests(TestCase):
    def setUp(self):
        from datetime import date
        self.rule = RentRule.objects.create(
            floor_bdt_per_day=Decimal("500.00"),
            percent=Decimal("10.00"),
            effective_from=date(2026, 1, 1),
        )
        user = get_user_model().objects.create_user("rent_student")
        self.account = Account.objects.create(user=user, card_uid="CARD-RENT")
        self.account.set_pin("1111")
        self.account.save()
        top_up(self.account, "50000.00", "rent-setup-topup")
        self.item = MenuItem.objects.create(name="Rent Item", price=Decimal("100.00"))

    def create_sale_at(self, amount, dt_dhaka, key):
        """Helper to create a PURCHASE ledger entry at a specific Asia/Dhaka datetime."""
        order = create_order(self.account, [(self.item.pk, 1)])
        entry = LedgerEntry.objects.create(
            account=self.account,
            amount=-Decimal(str(amount)),
            kind=LedgerEntry.PURCHASE,
            order=order,
            idempotency_key=key,
        )
        # Update created_at timestamp to target datetime
        LedgerEntry.objects.filter(pk=entry.pk).update(created_at=dt_dhaka)
        return entry

    def test_zero_sales_day(self):
        from datetime import date
        d = date(2026, 3, 10)
        res = get_daily_rent(d)
        self.assertEqual(res["sales"], Decimal("0"))
        self.assertEqual(res["rent"], Decimal("500"))  # Floor applied

    def test_crossover_point_floor_vs_percentage(self):
        from datetime import date, datetime
        # On 2026-03-15: Sales = 4,000 -> 10% = 400 < 500 floor -> rent is 500
        dt = datetime(2026, 3, 15, 12, 0, tzinfo=DHAKA_TZ)
        self.create_sale_at(4000, dt, "sale-cross-1")
        res1 = get_daily_rent(date(2026, 3, 15))
        self.assertEqual(res1["sales"], Decimal("4000"))
        self.assertEqual(res1["rent"], Decimal("500"))

        # On 2026-03-16: Sales = 6,000 -> 10% = 600 > 500 floor -> rent is 600
        dt2 = datetime(2026, 3, 16, 12, 0, tzinfo=DHAKA_TZ)
        self.create_sale_at(6000, dt2, "sale-cross-2")
        res2 = get_daily_rent(date(2026, 3, 16))
        self.assertEqual(res2["sales"], Decimal("6000"))
        self.assertEqual(res2["rent"], Decimal("600"))

    def test_rounding_to_whole_bdt(self):
        from datetime import date, datetime
        # Sales = 5015 -> 10% = 501.50 -> rounded to 502
        dt = datetime(2026, 3, 20, 14, 0, tzinfo=DHAKA_TZ)
        self.create_sale_at(5015, dt, "sale-round-test")
        res = get_daily_rent(date(2026, 3, 20))
        self.assertEqual(res["rent"], Decimal("502"))

    def test_day_boundary_dhaka_midnight(self):
        from datetime import date, datetime
        # Day 1: 2026-04-01 23:59 Asia/Dhaka
        dt_day1 = datetime(2026, 4, 1, 23, 59, 0, tzinfo=DHAKA_TZ)
        self.create_sale_at(3000, dt_day1, "sale-boundary-day1")

        # Day 2: 2026-04-02 00:01 Asia/Dhaka
        dt_day2 = datetime(2026, 4, 2, 0, 1, 0, tzinfo=DHAKA_TZ)
        self.create_sale_at(7000, dt_day2, "sale-boundary-day2")

        res_day1 = get_daily_rent(date(2026, 4, 1))
        res_day2 = get_daily_rent(date(2026, 4, 2))

        self.assertEqual(res_day1["sales"], Decimal("3000"))
        self.assertEqual(res_day1["rent"], Decimal("500"))  # 10% = 300 < 500

        self.assertEqual(res_day2["sales"], Decimal("7000"))
        self.assertEqual(res_day2["rent"], Decimal("700"))  # 10% = 700 > 500

    def test_spreadsheet_fixture(self):
        from datetime import datetime
        # Spreadsheet Fixture across May 2026:
        # Day 1: 0 sales -> floor 500 -> rent 500
        # Day 2: 3,500 sales -> 10% = 350 < 500 -> rent 500
        # Day 3: 5,000 sales -> 10% = 500 == 500 -> rent 500
        # Day 4: 7,500 sales -> 10% = 750 > 500 -> rent 750
        # Day 5: 12,345 sales -> 10% = 1234.50 -> rent 1235
        # Total expected rent for these 5 days = 500 + 500 + 500 + 750 + 1235 = 3485
        fixture = [
            (1, 0, 500),
            (2, 3500, 500),
            (3, 5000, 500),
            (4, 7500, 750),
            (5, 12345, 1235),
        ]
        for d, sales, expected_rent in fixture:
            if sales > 0:
                dt = datetime(2026, 5, d, 12, 0, tzinfo=DHAKA_TZ)
                self.create_sale_at(sales, dt, f"fixture-sale-{d}")

        statement = calculate_month_rent(2026, 5)
        for d, expected_sales, expected_rent in fixture:
            day_result = statement["days"][d - 1]
            self.assertEqual(day_result["sales"], Decimal(str(expected_sales)))
            self.assertEqual(day_result["rent"], Decimal(str(expected_rent)))

    def test_staff_rent_view_and_csv_export(self):
        client = Client()
        staff = get_user_model().objects.create_user("rent_staff", password="password", is_staff=True)
        client.login(username="rent_staff", password="password")

        # HTML page
        resp = client.get(reverse("staff:rent_statement"), {"year": 2026, "month": 3})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Rent Statement (Asia/Dhaka)")
        self.assertContains(resp, "TOTAL MONTH RENT")

        # CSV export
        csv_resp = client.get(reverse("staff:rent_statement_csv"), {"year": 2026, "month": 3})
        self.assertEqual(csv_resp.status_code, 200)
        self.assertEqual(csv_resp["Content-Type"], "text/csv; charset=utf-8")
        content = b"".join(csv_resp.streaming_content).decode("utf-8")
        self.assertIn("Canteen Rent Statement - March 2026", content)
        self.assertIn("Daily Sales (BDT)", content)
        self.assertIn("TOTAL", content)


class LockoutTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = get_user_model().objects.create_user("lockout_user")
        self.account = Account.objects.create(user=user, card_uid="CARD-LOCK")
        self.account.set_pin("1234")
        self.account.save()
        top_up(self.account, "5000.00", "topup-lockout")
        self.item = MenuItem.objects.create(name="Tea", price=Decimal("20.00"))

    def test_5_failed_pins_locks_account_in_kiosk_pay(self):
        order = create_order(self.account, [(self.item.pk, 1)])
        # 4 wrong pins: still raises InvalidPin
        for i in range(1, 5):
            with self.assertRaises(InvalidPin):
                pay_order(order.pk, "9999", f"lock-pay-{i}")
        self.account.refresh_from_db()
        self.assertFalse(self.account.is_locked())
        self.assertEqual(self.account.failed_pin_attempts, 4)

        # 5th wrong pin: triggers lockout
        with self.assertRaises(InvalidPin):
            pay_order(order.pk, "9999", "lock-pay-5")
        self.account.refresh_from_db()
        self.assertTrue(self.account.is_locked())
        self.assertEqual(self.account.failed_pin_attempts, 5)

        # 6th attempt: raises AccountLocked even with correct PIN
        with self.assertRaises(AccountLocked):
            pay_order(order.pk, "1234", "lock-pay-6")

    def test_5_failed_pins_locks_account_in_me(self):
        # Submit 5 wrong PINs to /me/
        for _ in range(5):
            self.client.post(reverse("me:index"), {"card_uid": "CARD-LOCK", "pin": "0000"})
        self.account.refresh_from_db()
        self.assertTrue(self.account.is_locked())

        # 6th attempt with correct PIN is blocked
        resp = self.client.post(reverse("me:index"), {"card_uid": "CARD-LOCK", "pin": "1234"})
        self.assertContains(resp, "temporarily locked")
        self.assertNotIn("me_account_id", self.client.session)

    def test_lockout_expires_after_15_minutes(self):
        from datetime import timedelta
        from django.utils import timezone

        order = create_order(self.account, [(self.item.pk, 1)])
        for i in range(5):
            try:
                pay_order(order.pk, "0000", f"exp-pay-{i}")
            except InvalidPin:
                pass
        self.account.refresh_from_db()
        self.assertTrue(self.account.is_locked())

        # Simulate 16 minutes passing
        self.account.locked_until = timezone.now() - timedelta(minutes=1)
        self.account.save(update_fields=["locked_until"])
        self.assertFalse(self.account.is_locked())

        # Now correct PIN succeeds
        paid = pay_order(order.pk, "1234", "exp-pay-success")
        self.assertEqual(paid.status, Order.RECEIVED)

    def test_successful_pin_resets_failure_counter(self):
        order1 = create_order(self.account, [(self.item.pk, 1)])
        # 2 wrong attempts
        with self.assertRaises(InvalidPin):
            pay_order(order1.pk, "0000", "rst-1")
        with self.assertRaises(InvalidPin):
            pay_order(order1.pk, "0000", "rst-2")
        self.account.refresh_from_db()
        self.assertEqual(self.account.failed_pin_attempts, 2)

        # 1 successful attempt
        pay_order(order1.pk, "1234", "rst-success")
        self.account.refresh_from_db()
        self.assertEqual(self.account.failed_pin_attempts, 0)
        self.assertIsNone(self.account.locked_until)


class Phase0ViewLockoutTests(TestCase):
    def setUp(self):
        self.client = Client()
        user = get_user_model().objects.create_user("p0_lock_user")
        self.account = Account.objects.create(user=user, card_uid="CARD-P0LOCK")
        self.account.set_pin("1234")
        self.account.save()
        top_up(self.account, "5000.00", "topup-p0-lock")
        self.item = MenuItem.objects.create(name="Coffee", price=Decimal("50.00"))

    def test_kiosk_view_5_wrong_pins_locks_and_creates_no_order_or_ledger(self):
        self.client.post(reverse("kiosk:cart_add", args=[self.item.pk]))
        resp = self.client.post(reverse("kiosk:pay"), {"card_uid": "CARD-P0LOCK"})
        self.assertRedirects(resp, reverse("kiosk:pin"))

        for _ in range(5):
            resp = self.client.post(reverse("kiosk:pin"), {"pin": "9999"})
            self.assertEqual(resp.status_code, 200)

        self.account.refresh_from_db()
        self.assertTrue(self.account.is_locked())
        self.assertEqual(self.account.failed_pin_attempts, 5)
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(LedgerEntry.objects.filter(kind=LedgerEntry.PURCHASE).count(), 0)

        # 6th attempt with correct PIN is refused
        resp = self.client.post(reverse("kiosk:pin"), {"pin": "1234"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "locked")
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(LedgerEntry.objects.filter(kind=LedgerEntry.PURCHASE).count(), 0)

    def test_me_view_5_wrong_pins_locks_and_creates_no_order_or_ledger(self):
        for _ in range(5):
            self.client.post(reverse("me:index"), {"card_uid": "CARD-P0LOCK", "pin": "9999"})

        self.account.refresh_from_db()
        self.assertTrue(self.account.is_locked())
        self.assertEqual(self.account.failed_pin_attempts, 5)

        resp = self.client.post(reverse("me:index"), {"card_uid": "CARD-P0LOCK", "pin": "1234"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "locked")
        self.assertNotIn("me_account_id", self.client.session)
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(LedgerEntry.objects.filter(kind=LedgerEntry.PURCHASE).count(), 0)


class Phase0CsrfMetaTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        user = get_user_model().objects.create_user("p0_csrf_user")
        self.account = Account.objects.create(user=user, card_uid="CARD-CSRF")
        self.account.set_pin("1234")
        self.account.save()
        self.item = MenuItem.objects.create(name="Bun", price=Decimal("15.00"))
        self.order = create_order(self.account, [(self.item.pk, 1)])

    def test_welcome_and_receipt_carry_csrf_token(self):
        import re

        for url in [reverse("kiosk:welcome"), reverse("kiosk:receipt", args=[self.order.pk])]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            html = resp.content.decode()
            match = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
            self.assertIsNotNone(match, f"Missing csrf-token meta tag on {url}")
            token = match.group(1)
            self.assertTrue(len(token) > 10)
            clear_resp = self.client.post(
                reverse("kiosk:cart_clear"),
                {"csrfmiddlewaretoken": token},
            )
            self.assertEqual(clear_resp.status_code, 302)


class Phase0MenuCartTotalTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.item1 = MenuItem.objects.create(name="Samosa", price=Decimal("25.00"))
        self.item2 = MenuItem.objects.create(name="Tea", price=Decimal("15.00"))

    def test_menu_passes_cart_total(self):
        self.client.post(reverse("kiosk:cart_add", args=[self.item1.pk]))
        self.client.post(reverse("kiosk:cart_add", args=[self.item1.pk]))
        self.client.post(reverse("kiosk:cart_add", args=[self.item2.pk]))
        resp = self.client.get(reverse("kiosk:menu"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["cart_total"], Decimal("65.00"))
        self.assertContains(resp, "65.00")


class Phase0HistoryPaginationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.staff = get_user_model().objects.create_user("p0_staff_page", is_staff=True)
        user = get_user_model().objects.create_user("p0_cust_page")
        self.account = Account.objects.create(user=user, card_uid="CARD-PAGE")
        self.item = MenuItem.objects.create(name="Roll", price=Decimal("30.00"))
        for _ in range(55):
            o = create_order(self.account, [(self.item.pk, 1)])
            o.status = Order.RECEIVED
            o.save(update_fields=["status"])

    def test_history_page_2_strips_existing_page_param(self):
        self.client.force_login(self.staff)
        resp = self.client.get(reverse("staff:history"), {"page": "2", "status": "RECEIVED"})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('href="?page=1&status=RECEIVED"', html)
        self.assertIn('href="?page=3&status=RECEIVED"', html)
        self.assertNotIn("page=1&page=2", html)
        self.assertNotIn("page=3&page=2", html)


class Phase0HistoryDateBoundaryTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.staff = get_user_model().objects.create_user("p0_staff_date", is_staff=True)
        user = get_user_model().objects.create_user("p0_cust_date")
        self.account = Account.objects.create(user=user, card_uid="CARD-DATE")
        self.item = MenuItem.objects.create(name="Toast", price=Decimal("20.00"))

    def test_dhaka_2359_and_0001_boundaries(self):
        from datetime import datetime
        from .services import DHAKA_TZ

        o_late = create_order(self.account, [(self.item.pk, 1)])
        o_late.status = Order.RECEIVED
        o_late.save(update_fields=["status"])
        Order.objects.filter(pk=o_late.pk).update(
            created_at=datetime(2026, 12, 6, 23, 59, tzinfo=DHAKA_TZ)
        )

        o_early = create_order(self.account, [(self.item.pk, 1)])
        o_early.status = Order.RECEIVED
        o_early.save(update_fields=["status"])
        Order.objects.filter(pk=o_early.pk).update(
            created_at=datetime(2026, 12, 7, 0, 1, tzinfo=DHAKA_TZ)
        )

        self.client.force_login(self.staff)

        resp_dec6 = self.client.get(reverse("staff:history"), {
            "date_from": "2026-12-06",
            "date_to": "2026-12-06",
        })
        self.assertEqual(resp_dec6.status_code, 200)
        ids_dec6 = [o.pk for o in resp_dec6.context["page_obj"]]
        self.assertIn(o_late.pk, ids_dec6)
        self.assertNotIn(o_early.pk, ids_dec6)

        resp_dec7 = self.client.get(reverse("staff:history"), {
            "date_from": "2026-12-07",
            "date_to": "2026-12-07",
        })
        self.assertEqual(resp_dec7.status_code, 200)
        ids_dec7 = [o.pk for o in resp_dec7.context["page_obj"]]
        self.assertNotIn(o_late.pk, ids_dec7)
        self.assertIn(o_early.pk, ids_dec7)


class Phase0MinorFixTests(TestCase):
    def test_account_admin_hides_pin_hash(self):
        from django.contrib import admin
        from .admin import AccountAdmin

        ma = AccountAdmin(Account, admin.site)
        self.assertIn("pin_hash", ma.exclude)

    def test_balance_countdown_submits_logout_form(self):
        user = get_user_model().objects.create_user("p0_bal_user")
        account = Account.objects.create(user=user, card_uid="CARD-BAL0")
        account.set_pin("1234")
        account.save()
        client = Client()
        client.post(reverse("me:index"), {"card_uid": "CARD-BAL0", "pin": "1234"})
        resp = client.get(reverse("me:balance"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="meLogoutForm"')
        self.assertContains(resp, "logoutForm.submit()")


class Phase1ATopRightHeaderTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.item = MenuItem.objects.create(name="Water", price=Decimal("20.00"))

    def test_welcome_has_no_check_balance_and_no_top_right_cart(self):
        resp = self.client.get(reverse("kiosk:welcome"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Check My Balance")
        self.assertNotContains(resp, reverse("me:index"))
        self.assertNotContains(resp, "kiosk-cart-pill")

    def test_kiosk_pages_have_no_top_right_cart_pill(self):
        self.client.post(reverse("kiosk:cart_add", args=[self.item.pk]))
        for url_name in ["kiosk:menu", "kiosk:cart", "kiosk:pay"]:
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, "kiosk-cart-pill")


class Phase1BMenuOrderPanelTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.item = MenuItem.objects.create(name="Biryani", category="Meals", price=Decimal("180.00"))

    def test_menu_renders_order_panel_and_buttons(self):
        resp = self.client.get(reverse("kiosk:menu"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Your Order")
        self.assertContains(resp, "View Cart")
        self.assertContains(resp, "Cancel order")

    def test_ajax_cart_endpoints_recompute_prices_from_server(self):
        headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        resp = self.client.post(reverse("kiosk:cart_add", args=[self.item.pk]), **headers)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["cart_count"], 1)
        self.assertEqual(data["cart_total"], "180.00")

        # Update price in DB; server must recompute on next update
        self.item.price = Decimal("200.00")
        self.item.save(update_fields=["price"])

        resp = self.client.post(
            reverse("kiosk:cart_update", args=[self.item.pk]),
            {"qty": 2},
            **headers,
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["cart_count"], 2)
        self.assertEqual(data["cart_total"], "400.00")
        self.assertEqual(data["items"][0]["unit_price"], "200.00")

        # Cart page stays consistent
        cart_resp = self.client.get(reverse("kiosk:cart"))
        self.assertContains(cart_resp, "400.00")

        # Remove via AJAX
        resp = self.client.post(reverse("kiosk:cart_remove", args=[self.item.pk]), **headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["cart_count"], 0)


class Phase1CSoldOutCardTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.avail = MenuItem.objects.create(name="Tea", category="Drinks", price=Decimal("20.00"), available=True)
        self.sold_out = MenuItem.objects.create(name="Cake", category="Snacks", price=Decimal("80.00"), available=False)

    def test_unavailable_item_shows_sold_out_badge_and_disabled_add(self):
        resp = self.client.get(reverse("kiosk:menu"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Cake")
        self.assertContains(resp, "Sold out")
        self.assertContains(resp, "sold-out")
        self.assertContains(resp, "disabled")


class Phase1DPayScanZoneTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.item = MenuItem.objects.create(name="Biryani", price=Decimal("180.00"))

    def test_pay_page_shows_scan_zone_total_and_back_button(self):
        self.client.post(reverse("kiosk:cart_add", args=[self.item.pk]))
        resp = self.client.get(reverse("kiosk:pay"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Tap your ID card here")
        self.assertContains(resp, "scan-zone")
        self.assertContains(resp, "180.00")
        self.assertContains(resp, "Back")


class Phase2Item1DashboardAndRoleAccessTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.client = Client()
        self.uni_group, _ = Group.objects.get_or_create(name="University Admin")
        self.catering_group, _ = Group.objects.get_or_create(name="Catering")

        User = get_user_model()
        self.uni_user = User.objects.create_user("uni_test", password="pw", is_staff=True)
        self.uni_user.groups.add(self.uni_group)

        self.catering_user = User.objects.create_user("cat_test", password="pw", is_staff=True)
        self.catering_user.groups.add(self.catering_group)

        self.superuser = User.objects.create_superuser("super_test", "s@example.com", "pw")
        self.plain_user = User.objects.create_user("plain_test", password="pw")

    def test_role_access_between_university_and_staff(self):
        # Anonymous -> login
        resp = self.client.get(reverse("university:dashboard"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/accounts/login/", resp.url)

        # Plain user -> 403
        self.client.force_login(self.plain_user)
        self.assertEqual(self.client.get(reverse("university:dashboard")).status_code, 403)

        # University Admin -> 200 on console, 403 on /staff/
        self.client.force_login(self.uni_user)
        self.assertEqual(self.client.get(reverse("university:dashboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("staff:orders")).status_code, 403)

        # Catering -> 200 on /staff/, 403 on console
        self.client.force_login(self.catering_user)
        self.assertEqual(self.client.get(reverse("staff:orders")).status_code, 200)
        self.assertEqual(self.client.get(reverse("university:dashboard")).status_code, 403)

        # Superuser -> 200 on both
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(reverse("university:dashboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("staff:orders")).status_code, 200)

    def test_dashboard_metrics(self):
        User = get_user_model()
        u1 = User.objects.create_user("dash_s1")
        a1 = Account.objects.create(
            user=u1, card_uid="CARD-D1", account_type=Account.STUDENT,
            full_name="Student One", university_id="S-001",
        )
        a1.set_pin("1234")
        a1.save()
        top_up(a1, "500.00", "dash-topup-1")
        item = MenuItem.objects.create(name="Tea", price=Decimal("20.00"))
        order = create_order(a1, [(item.pk, 2)])
        pay_order(order.pk, "1234", "dash-pay-1")

        self.client.force_login(self.uni_user)
        resp = self.client.get(reverse("university:dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["total_balances"], Decimal("460.00"))
        self.assertEqual(resp.context["today_topups"], Decimal("500.00"))
        self.assertEqual(resp.context["today_sales"], Decimal("40.00"))
        self.assertEqual(resp.context["total_accounts"], 1)


class Phase2Item2AccountsListTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.client = Client()
        uni_group, _ = Group.objects.get_or_create(name="University Admin")
        User = get_user_model()
        self.uni_user = User.objects.create_user("uni_acct_list", password="pw")
        self.uni_user.groups.add(uni_group)

        u1 = User.objects.create_user("st_list")
        self.a_student = Account.objects.create(
            user=u1, card_uid="CARD1001", account_type=Account.STUDENT,
            full_name="Amina Rahman", university_id="STU-101", active=True,
        )
        u2 = User.objects.create_user("tc_list")
        self.a_teacher = Account.objects.create(
            user=u2, card_uid="CARD1002", account_type=Account.TEACHER,
            full_name="Dr. Tariq Hasan", university_id="FAC-202", active=False,
        )

    def test_search_and_type_and_status_filters(self):
        self.client.force_login(self.uni_user)

        resp = self.client.get(reverse("university:accounts"), {"account_type": Account.TEACHER})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Dr. Tariq Hasan")
        self.assertNotContains(resp, "Amina Rahman")

        resp = self.client.get(reverse("university:accounts"), {"status": "active"})
        self.assertContains(resp, "Amina Rahman")
        self.assertNotContains(resp, "Dr. Tariq Hasan")

        resp = self.client.get(reverse("university:accounts"), {"q": "STU-101"})
        self.assertContains(resp, "Amina Rahman")
        self.assertNotContains(resp, "Dr. Tariq Hasan")

        resp = self.client.get(reverse("university:accounts"), {"q": "Tariq"})
        self.assertContains(resp, "Dr. Tariq Hasan")
        self.assertContains(resp, "****1002")
        self.assertNotContains(resp, "CARD1002")

        resp = self.client.get(reverse("university:accounts"), {"q": "CARD1002"})
        self.assertContains(resp, "Dr. Tariq Hasan")
        self.assertContains(resp, "****1002")


class Phase2Item3AccountDetailActionsTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.client = Client()
        uni_group, _ = Group.objects.get_or_create(name="University Admin")
        User = get_user_model()
        self.uni_user = User.objects.create_user("uni_detail", password="pw")
        self.uni_user.groups.add(uni_group)

        u = User.objects.create_user("st_detail")
        self.account = Account.objects.create(
            user=u, card_uid="CARD-DET1", account_type=Account.STUDENT,
            full_name="Rafiq Islam", university_id="STU-555", active=True,
        )
        self.account.set_pin("1111")
        self.account.save()
        top_up(self.account, "500.00", "det-topup-1", reference="REC-001", actor=self.uni_user)
        self.item = MenuItem.objects.create(name="Singara", price=Decimal("30.00"))

    def test_deactivated_card_cannot_pay(self):
        from .services import AccountInactive

        self.client.force_login(self.uni_user)
        resp = self.client.post(reverse("university:account_toggle_active", args=[self.account.pk]))
        self.assertEqual(resp.status_code, 302)
        self.account.refresh_from_db()
        self.assertFalse(self.account.active)

        order = create_order(self.account, [(self.item.pk, 1)])
        with self.assertRaises(AccountInactive):
            pay_order(order.pk, "1111", "deact-pay-1")

        # Kiosk /pay/ also rejects deactivated card
        kiosk_client = Client()
        kiosk_client.post(reverse("kiosk:cart_add", args=[self.item.pk]))
        pay_resp = kiosk_client.post(reverse("kiosk:pay"), {"card_uid": "CARD-DET1"})
        self.assertEqual(pay_resp.status_code, 200)
        self.assertContains(pay_resp, "inactive")

    def test_unlock_works(self):
        for _ in range(5):
            self.account.record_failed_pin()
        self.assertTrue(self.account.is_locked())

        self.client.force_login(self.uni_user)
        resp = self.client.post(reverse("university:account_unlock", args=[self.account.pk]))
        self.assertEqual(resp.status_code, 302)
        self.account.refresh_from_db()
        self.assertFalse(self.account.is_locked())
        self.assertEqual(self.account.failed_pin_attempts, 0)

    def test_pin_reset_stores_hashed_and_never_shown(self):
        self.client.force_login(self.uni_user)
        # Mismatch fails
        self.client.post(
            reverse("university:account_reset_pin", args=[self.account.pk]),
            {"pin1": "4321", "pin2": "9999"},
        )
        self.account.refresh_from_db()
        self.assertTrue(self.account.check_pin("1111"))

        # Matching succeeds and stores hashed
        self.client.post(
            reverse("university:account_reset_pin", args=[self.account.pk]),
            {"pin1": "4321", "pin2": "4321"},
        )
        self.account.refresh_from_db()
        self.assertTrue(self.account.check_pin("4321"))
        self.assertNotEqual(self.account.pin_hash, "4321")

        detail_resp = self.client.get(reverse("university:account_detail", args=[self.account.pk]))
        self.assertNotContains(detail_resp, "4321")
        self.assertNotContains(detail_resp, self.account.pin_hash)

    def test_card_replacement_moves_card_number_and_keeps_history(self):
        self.client.force_login(self.uni_user)
        resp = self.client.post(
            reverse("university:account_replace_card", args=[self.account.pk]),
            {"new_card_uid": "CARD-NEW9"},
        )
        self.assertEqual(resp.status_code, 302)
        self.account.refresh_from_db()
        self.assertEqual(self.account.card_uid, "CARD-NEW9")
        self.assertEqual(self.account.balance, Decimal("500.00"))
        self.assertEqual(self.account.entries.count(), 1)
        self.assertFalse(Account.objects.filter(card_uid="CARD-DET1").exists())

        # New card can pay
        order = create_order(self.account, [(self.item.pk, 1)])
        paid = pay_order(order.pk, "1111", "replace-pay-1")
        self.assertEqual(paid.status, Order.RECEIVED)


class Phase2Item4CreateAccountTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.client = Client()
        uni_group, _ = Group.objects.get_or_create(name="University Admin")
        self.uni_user = get_user_model().objects.create_user("uni_creator", password="pw")
        self.uni_user.groups.add(uni_group)

    def test_create_account_with_optional_topup_and_unique_card(self):
        self.client.force_login(self.uni_user)
        resp = self.client.post(reverse("university:account_create"), {
            "full_name": "Nadia Karim",
            "account_type": Account.TEACHER,
            "university_id": "FAC-888",
            "card_uid": "CARD8888",
            "pin1": "2468",
            "pin2": "2468",
            "initial_topup": "500",
            "initial_reference": "CASH-888",
        })
        self.assertEqual(resp.status_code, 302)
        acct = Account.objects.get(card_uid="CARD8888")
        self.assertEqual(acct.full_name, "Nadia Karim")
        self.assertEqual(acct.account_type, Account.TEACHER)
        self.assertTrue(acct.check_pin("2468"))
        self.assertEqual(acct.balance, Decimal("500.00"))

        # Duplicate card number rejected
        dup = self.client.post(reverse("university:account_create"), {
            "full_name": "Other User",
            "account_type": Account.STUDENT,
            "university_id": "STU-999",
            "card_uid": "CARD8888",
            "pin1": "1234",
            "pin2": "1234",
        })
        self.assertEqual(dup.status_code, 200)
        self.assertContains(dup, "already exists")


class Phase2Item5TopUpTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.client = Client()
        uni_group, _ = Group.objects.get_or_create(name="University Admin")
        self.uni_user = get_user_model().objects.create_user("uni_topup", password="pw")
        self.uni_user.groups.add(uni_group)

        u = get_user_model().objects.create_user("st_topup")
        self.account = Account.objects.create(
            user=u, card_uid="CARD-TOP1", account_type=Account.STUDENT,
            full_name="Karim Uddin", university_id="STU-777", active=True,
        )

    def test_topup_confirmation_double_submit_and_cap(self):
        self.client.force_login(self.uni_user)
        url = reverse("university:account_topup", args=[self.account.pk])

        # GET renders idempotency key
        get_resp = self.client.get(url)
        self.assertEqual(get_resp.status_code, 200)
        idem_key = get_resp.context["form"].initial["idempotency_key"]

        # Cap > 5000 rejected
        cap_resp = self.client.post(url, {
            "amount": "5001",
            "reference": "REF-CAP",
            "idempotency_key": idem_key,
        })
        self.assertEqual(cap_resp.status_code, 200)
        self.assertEqual(self.account.entries.count(), 0)

        # Min < 1 rejected
        min_resp = self.client.post(url, {
            "amount": "0",
            "reference": "REF-MIN",
            "idempotency_key": idem_key,
        })
        self.assertEqual(min_resp.status_code, 200)
        self.assertEqual(self.account.entries.count(), 0)

        # Step 1: Review confirmation
        rev_resp = self.client.post(url, {
            "amount": "1200",
            "reference": "CASH-1200",
            "note": "Counter",
            "idempotency_key": idem_key,
        })
        self.assertEqual(rev_resp.status_code, 200)
        self.assertContains(rev_resp, "Confirm Top-up")
        self.assertContains(rev_resp, "1200.00")

        # Step 2: Confirm twice (double submit) -> creates exactly 1 entry
        payload = {
            "confirm": "1",
            "amount": "1200",
            "reference": "CASH-1200",
            "note": "Counter",
            "idempotency_key": idem_key,
        }
        r1 = self.client.post(url, payload)
        r2 = self.client.post(url, payload)
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(self.account.entries.count(), 1)
        entry = self.account.entries.first()
        self.assertEqual(entry.amount, Decimal("1200.00"))
        self.assertEqual(entry.kind, LedgerEntry.TOPUP)
        self.assertEqual(entry.reference, "CASH-1200")
        self.assertEqual(entry.actor, self.uni_user)


class Phase2Item6CateringStaffTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.client = Client()
        uni_group, _ = Group.objects.get_or_create(name="University Admin")
        self.uni_user = get_user_model().objects.create_user("uni_staff_mgr", password="pw")
        self.uni_user.groups.add(uni_group)

    def test_create_deactivate_and_cannot_login(self):
        self.client.force_login(self.uni_user)
        resp = self.client.post(reverse("university:catering_staff_create"), {
            "username": "chef_farid",
            "name": "Farid Ahmed",
            "temporary_password": "temp1234",
        })
        self.assertEqual(resp.status_code, 302)
        staff = get_user_model().objects.get(username="chef_farid")
        self.assertTrue(staff.groups.filter(name="Catering").exists())
        self.assertTrue(staff.is_active)

        # Active staff can log in
        c2 = Client()
        self.assertTrue(c2.login(username="chef_farid", password="temp1234"))

        # Deactivate staff
        self.client.post(reverse("university:catering_staff_toggle", args=[staff.pk]))
        staff.refresh_from_db()
        self.assertFalse(staff.is_active)

        # Deactivated staff cannot log in
        c3 = Client()
        self.assertFalse(c3.login(username="chef_farid", password="temp1234"))
        login_resp = c3.post(reverse("login"), {"username": "chef_farid", "password": "temp1234"})
        self.assertEqual(login_resp.status_code, 200)

        # Reset password
        self.client.post(
            reverse("university:catering_staff_reset_password", args=[staff.pk]),
            {"new_password": "newpass99"},
        )
        staff.refresh_from_db()
        self.assertTrue(staff.check_password("newpass99"))


class Phase2Item7TransactionsTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.client = Client()
        uni_group, _ = Group.objects.get_or_create(name="University Admin")
        self.uni_user = get_user_model().objects.create_user("uni_txn", password="pw")
        self.uni_user.groups.add(uni_group)

        u1 = get_user_model().objects.create_user("tx_u1")
        self.a1 = Account.objects.create(user=u1, card_uid="CARD-TX1", full_name="Alice Test")
        self.a1.set_pin("1234")
        self.a1.save()
        top_up(self.a1, "300.00", "tx-topup-1", reference="REF-TX1", actor=self.uni_user)
        item = MenuItem.objects.create(name="Roll", price=Decimal("50.00"))
        order = create_order(self.a1, [(item.pk, 1)])
        pay_order(order.pk, "1234", "tx-pay-1")

    def test_transactions_filter_and_csv(self):
        self.client.force_login(self.uni_user)
        resp = self.client.get(reverse("university:transactions"), {"kind": LedgerEntry.TOPUP})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "REF-TX1")
        self.assertNotContains(resp, "CARD-TX1")
        self.assertContains(resp, "****-TX1")

        csv_resp = self.client.get(reverse("university:transactions_csv"), {"account": self.a1.pk})
        self.assertEqual(csv_resp.status_code, 200)
        body = b"".join(csv_resp.streaming_content).decode()
        self.assertIn("REF-TX1", body)
        self.assertIn("****-TX1", body)
        self.assertNotIn("CARD-TX1", body)


class Phase2Item8AuditLogAndImmutabilityTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.client = Client()
        uni_group, _ = Group.objects.get_or_create(name="University Admin")
        self.uni_user = get_user_model().objects.create_user("uni_audit", password="pw")
        self.uni_user.groups.add(uni_group)

        u = get_user_model().objects.create_user("aud_u1")
        self.account = Account.objects.create(user=u, card_uid="CARD-AUD1", full_name="Audit Student")
        self.account.set_pin("1234")
        self.account.save()

    def test_audit_log_records_actions_and_is_append_only(self):
        from .models import ConsoleAuditLog

        self.client.force_login(self.uni_user)
        self.client.post(reverse("university:account_toggle_active", args=[self.account.pk]))
        self.client.post(reverse("university:account_unlock", args=[self.account.pk]))
        self.client.post(
            reverse("university:account_reset_pin", args=[self.account.pk]),
            {"pin1": "5678", "pin2": "5678"},
        )
        self.client.post(
            reverse("university:account_replace_card", args=[self.account.pk]),
            {"new_card_uid": "CARD-AUD2"},
        )

        self.assertEqual(ConsoleAuditLog.objects.count(), 4)
        log = ConsoleAuditLog.objects.first()
        self.assertEqual(log.actor, self.uni_user)
        with self.assertRaises(RuntimeError):
            log.summary = "tampered"
            log.save()
        with self.assertRaises(RuntimeError):
            log.delete()

        # Ledger immutability unchanged
        entry = top_up(self.account, "100.00", "aud-immut-1", actor=self.uni_user)
        with self.assertRaises(RuntimeError):
            entry.amount = Decimal("999.00")
            entry.save()
        with self.assertRaises(RuntimeError):
            entry.delete()

        # Audit log page and rent statement link both return 200
        resp = self.client.get(reverse("university:audit_log"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, reverse("university:rent_statement"))
        rent_resp = self.client.get(reverse("university:rent_statement"))
        self.assertEqual(rent_resp.status_code, 200)


class Phase2SeedDemoTests(TestCase):
    def test_seed_demo_creates_roles_and_accounts(self):
        from django.core.management import call_command

        call_command("seed_demo")
        User = get_user_model()
        uni = User.objects.get(username="uni")
        self.assertTrue(uni.groups.filter(name="University Admin").exists())
        kitchen = User.objects.get(username="kitchen")
        self.assertTrue(kitchen.groups.filter(name="Catering").exists())

        self.assertEqual(Account.objects.filter(account_type=Account.STUDENT).count(), 3)
        self.assertEqual(Account.objects.filter(account_type=Account.TEACHER).count(), 2)
        self.assertEqual(Account.objects.filter(account_type=Account.UNIVERSITY_STAFF).count(), 1)
        self.assertTrue(Account.objects.filter(card_uid="CARD0006").exists())



