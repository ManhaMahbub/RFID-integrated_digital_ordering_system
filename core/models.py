from decimal import Decimal

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.db.models import Sum


class Account(models.Model):
    """A canteen account linked to one university RFID card.

    The balance is never stored. It is the sum of this account's ledger
    entries, so it cannot drift from the transaction history.
    """

    STUDENT = "STUDENT"
    TEACHER = "TEACHER"
    UNIVERSITY_STAFF = "UNIVERSITY_STAFF"
    ACCOUNT_TYPE_CHOICES = [
        (STUDENT, "Student"),
        (TEACHER, "Teacher"),
        (UNIVERSITY_STAFF, "University Staff"),
    ]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    account_type = models.CharField(
        max_length=20, choices=ACCOUNT_TYPE_CHOICES, default=STUDENT
    )
    full_name = models.CharField(max_length=120, blank=True, default="")
    university_id = models.CharField(max_length=40, blank=True, default="")
    card_uid = models.CharField(max_length=32, unique=True)
    pin_hash = models.CharField(max_length=128)
    active = models.BooleanField(default=True)
    failed_pin_attempts = models.IntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)

    def set_pin(self, raw_pin):
        self.pin_hash = make_password(raw_pin)

    def check_pin(self, raw_pin):
        return check_password(raw_pin, self.pin_hash)

    def is_locked(self):
        from django.utils import timezone
        return bool(self.locked_until and timezone.now() < self.locked_until)

    def record_failed_pin(self):
        from datetime import timedelta
        from django.utils import timezone
        self.failed_pin_attempts += 1
        if self.failed_pin_attempts >= 5:
            self.locked_until = timezone.now() + timedelta(minutes=15)
        self.save(update_fields=["failed_pin_attempts", "locked_until"])

    def reset_pin_lockout(self):
        if self.failed_pin_attempts > 0 or self.locked_until is not None:
            self.failed_pin_attempts = 0
            self.locked_until = None
            self.save(update_fields=["failed_pin_attempts", "locked_until"])

    @property
    def balance(self):
        return self.entries.aggregate(total=Sum("amount"))["total"] or Decimal("0")

    @property
    def masked_card(self):
        """Return card UID masked to last 4 characters."""
        uid = self.card_uid
        if len(uid) >= 4:
            return "****" + uid[-4:]
        return "****"

    def __str__(self):
        return f"{self.user} ({self.card_uid})"


class MenuItem(models.Model):
    name = models.CharField(max_length=80)
    category = models.CharField(max_length=40, blank=True, default="")
    price = models.DecimalField(max_digits=8, decimal_places=2)
    available = models.BooleanField(default=True)
    archived = models.BooleanField(default=False)
    image = models.ImageField(upload_to="menu/", blank=True)
    thumbnail = models.ImageField(upload_to="menu/thumbs/", blank=True)

    def __str__(self):
        return f"{self.name} ({self.price})"


class Order(models.Model):
    PENDING_PAYMENT = "PENDING_PAYMENT"
    RECEIVED = "RECEIVED"
    PREPARING = "PREPARING"
    READY = "READY"
    SERVED = "SERVED"
    CANCELLED = "CANCELLED"
    STATUS_CHOICES = [
        (PENDING_PAYMENT, "Pending payment"),
        (RECEIVED, "Received"),
        (PREPARING, "Preparing"),
        (READY, "Ready"),
        (SERVED, "Served"),
        (CANCELLED, "Cancelled"),
    ]
    # Forward-only staff transitions (kiosk creates RECEIVED via pay_order)
    NEXT_STATUS = {
        RECEIVED: PREPARING,
        PREPARING: READY,
        READY: SERVED,
    }

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="orders")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PENDING_PAYMENT)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    payment_key = models.CharField(max_length=64, blank=True)
    note = models.CharField(max_length=100, blank=True)

    @property
    def number(self):
        return f"A{self.pk:04d}"

    def __str__(self):
        return f"{self.number} [{self.status}]"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    menu_item = models.ForeignKey(MenuItem, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=8, decimal_places=2)

    @property
    def subtotal(self):
        return self.unit_price * self.quantity


class OrderStatusEvent(models.Model):
    """Immutable record of every status transition for an order."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="status_events")
    status = models.CharField(max_length=20, choices=Order.STATUS_CHOICES)
    changed_at = models.DateTimeField(auto_now_add=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )

    class Meta:
        ordering = ["changed_at"]

    def __str__(self):
        actor = self.changed_by or "kiosk"
        return f"{self.order.number} → {self.status} by {actor}"


class PriceChange(models.Model):
    """Audit trail of every price edit made by staff."""

    item = models.ForeignKey(MenuItem, on_delete=models.CASCADE, related_name="price_changes")
    old_price = models.DecimalField(max_digits=8, decimal_places=2)
    new_price = models.DecimalField(max_digits=8, decimal_places=2)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]

    def __str__(self):
        return f"{self.item.name}: {self.old_price} → {self.new_price}"


class LedgerEntry(models.Model):
    """Append-only money record. Positive = credit, negative = debit."""

    TOPUP = "TOPUP"
    PURCHASE = "PURCHASE"
    KIND_CHOICES = [(TOPUP, "Top-up"), (PURCHASE, "Purchase")]

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="entries")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.PROTECT, related_name="entries")
    reference = models.CharField(max_length=100, blank=True, default="")
    note = models.CharField(max_length=200, blank=True, default="")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="ledger_actions",
    )
    idempotency_key = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError("Ledger entries are append-only and cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Ledger entries are append-only and cannot be deleted.")


class RentRule(models.Model):
    """Configures the canteen rent calculation for a given date forward."""

    floor_bdt_per_day = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="Minimum floor rent in BDT per day"
    )
    percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        help_text="Percentage of daily sales (e.g. 10.00 for 10%)",
    )
    effective_from = models.DateField(
        help_text="Date from which this rent rule becomes active"
    )

    class Meta:
        ordering = ["-effective_from"]

    def __str__(self):
        return f"Effective {self.effective_from}: Floor ৳{self.floor_bdt_per_day}, {self.percent}%"


class ConsoleAuditLog(models.Model):
    """Append-only audit record of every University Console action."""

    ACCOUNT_CREATE = "ACCOUNT_CREATE"
    TOPUP = "TOPUP"
    ACTIVATE = "ACTIVATE"
    DEACTIVATE = "DEACTIVATE"
    UNLOCK = "UNLOCK"
    PIN_RESET = "PIN_RESET"
    CARD_REPLACE = "CARD_REPLACE"
    STAFF_CREATE = "STAFF_CREATE"
    STAFF_ACTIVATE = "STAFF_ACTIVATE"
    STAFF_DEACTIVATE = "STAFF_DEACTIVATE"
    STAFF_PASSWORD_RESET = "STAFF_PASSWORD_RESET"

    ACTION_CHOICES = [
        (ACCOUNT_CREATE, "Account created"),
        (TOPUP, "Top-up"),
        (ACTIVATE, "Account activated"),
        (DEACTIVATE, "Account deactivated"),
        (UNLOCK, "Account unlocked"),
        (PIN_RESET, "PIN set/reset"),
        (CARD_REPLACE, "Card replaced"),
        (STAFF_CREATE, "Catering staff created"),
        (STAFF_ACTIVATE, "Catering staff activated"),
        (STAFF_DEACTIVATE, "Catering staff deactivated"),
        (STAFF_PASSWORD_RESET, "Catering staff password reset"),
    ]

    action = models.CharField(max_length=40, choices=ACTION_CHOICES)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="console_audit_logs",
    )
    target_account = models.ForeignKey(
        Account,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="audit_logs",
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="staff_audit_logs",
    )
    summary = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError("Console audit logs are append-only and cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Console audit logs are append-only and cannot be deleted.")

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action} by {self.actor}"

