from django.contrib import admin

from .models import (
    Account,
    ConsoleAuditLog,
    LedgerEntry,
    MenuItem,
    Order,
    OrderItem,
    OrderStatusEvent,
    PriceChange,
    RentRule,
)

@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    exclude = ("pin_hash",)
    list_display = ("user", "full_name", "account_type", "university_id", "masked_card", "active", "failed_pin_attempts", "locked_until")


admin.site.register(MenuItem)


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ["unit_price"]


class OrderStatusEventInline(admin.TabularInline):
    model = OrderStatusEvent
    extra = 0
    readonly_fields = ["status", "changed_at", "changed_by"]
    can_delete = False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("number", "account", "status", "total", "created_at")
    list_filter = ("status",)
    inlines = [OrderItemInline, OrderStatusEventInline]
    readonly_fields = ["payment_key", "created_at", "updated_at"]


@admin.register(LedgerEntry)
class LedgerEntryAdmin(admin.ModelAdmin):
    list_display = ("created_at", "account", "kind", "amount", "order")
    readonly_fields = [f.name for f in LedgerEntry._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PriceChange)
class PriceChangeAdmin(admin.ModelAdmin):
    list_display = ("item", "old_price", "new_price", "changed_by", "at")
    readonly_fields = ["item", "old_price", "new_price", "changed_by", "at"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(OrderStatusEvent)
class OrderStatusEventAdmin(admin.ModelAdmin):
    list_display = ("order", "status", "changed_at", "changed_by")
    readonly_fields = [f.name for f in OrderStatusEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RentRule)
class RentRuleAdmin(admin.ModelAdmin):
    list_display = ("effective_from", "floor_bdt_per_day", "percent")
    list_filter = ("effective_from",)
    ordering = ("-effective_from",)


@admin.register(ConsoleAuditLog)
class ConsoleAuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "actor", "target_account", "target_user", "summary")
    readonly_fields = [f.name for f in ConsoleAuditLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

