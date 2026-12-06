"""University Console views — requires University Admin group or superuser."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.db.models import Count, Sum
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
