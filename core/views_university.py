"""University Console views — requires University Admin group or superuser."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.utils import timezone

from .models import Account, LedgerEntry
from .services import DHAKA_TZ


def university_admin_required(view_func):
    """Allow only University Admin group or superuser. Anonymous → login; wrong role → 403."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        user = request.user
        if user.is_superuser or user.groups.filter(name="University Admin").exists():
            return view_func(request, *args, **kwargs)
        return HttpResponseForbidden(
            "<h1>403 Forbidden</h1><p>University Admin access only.</p>"
        )
    return _wrapped


@university_admin_required
def dashboard(request):
    type_counts_raw = dict(
        Account.objects.values_list("account_type").annotate(c=Count("id"))
    )
    accounts_by_type = [
        {
            "code": code,
            "label": label,
            "count": type_counts_raw.get(code, 0),
        }
        for code, label in Account.ACCOUNT_TYPE_CHOICES
    ]
    total_accounts = sum(row["count"] for row in accounts_by_type)
    total_balances = LedgerEntry.objects.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

    now_dhaka = timezone.now().astimezone(DHAKA_TZ)
    today_start = datetime.combine(now_dhaka.date(), time.min).replace(tzinfo=DHAKA_TZ)
    today_end = today_start + timedelta(days=1)

    today_topups = (
        LedgerEntry.objects.filter(
            kind=LedgerEntry.TOPUP,
            created_at__gte=today_start,
            created_at__lt=today_end,
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )
    raw_today_sales = (
        LedgerEntry.objects.filter(
            kind=LedgerEntry.PURCHASE,
            created_at__gte=today_start,
            created_at__lt=today_end,
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )
    today_sales = abs(raw_today_sales)

    return render(request, "university/dashboard.html", {
        "accounts_by_type": accounts_by_type,
        "total_accounts": total_accounts,
        "total_balances": total_balances,
        "today_topups": today_topups,
        "today_sales": today_sales,
        "today_date": now_dhaka.date(),
    })


@university_admin_required
def accounts_list(request):
    q = request.GET.get("q", "").strip()
    account_type = request.GET.get("account_type", "").strip()
    status = request.GET.get("status", "").strip()

    qs = (
        Account.objects.select_related("user")
        .annotate(computed_balance=Coalesce(Sum("entries__amount"), Decimal("0.00")))
        .order_by("full_name", "pk")
    )

    if q:
        qs = qs.filter(
            Q(full_name__icontains=q)
            | Q(university_id__icontains=q)
            | Q(card_uid__icontains=q)
            | Q(user__username__icontains=q)
        )
    if account_type in dict(Account.ACCOUNT_TYPE_CHOICES):
        qs = qs.filter(account_type=account_type)

    now = timezone.now()
    if status == "active":
        qs = qs.filter(active=True)
    elif status == "inactive":
        qs = qs.filter(active=False)
    elif status == "locked":
        qs = qs.filter(locked_until__gt=now)

    return render(request, "university/accounts_list.html", {
        "accounts": qs,
        "q": q,
        "selected_type": account_type,
        "selected_status": status,
        "type_choices": Account.ACCOUNT_TYPE_CHOICES,
    })
