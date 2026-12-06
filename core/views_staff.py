"""Staff dashboard views — requires is_staff=True."""
import csv
import io
from decimal import Decimal
from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from PIL import Image

from .forms import HistoryFilterForm, MenuItemForm
from .models import MenuItem, Order, PriceChange
from .services import InvalidStatusTransition, update_order_status


# ── Auth decorator ────────────────────────────────────────────────────────────

def staff_required(view_func):
    """Allow Catering group, superuser, or legacy is_staff (not University Admin-only).
    Anonymous → login redirect; wrong role → 403.
    """
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        user = request.user
        if user.is_superuser or user.groups.filter(name="Catering").exists():
            return view_func(request, *args, **kwargs)
        if user.groups.filter(name="University Admin").exists():
            return HttpResponseForbidden(
                "<h1>403 Forbidden</h1><p>Catering staff access only.</p>"
            )
        if user.is_staff:
            return view_func(request, *args, **kwargs)
        return HttpResponseForbidden(
            "<h1>403 Forbidden</h1><p>Staff access only.</p>"
        )
    return _wrapped


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_thumbnail(image_file, size=(200, 200)):
    """Generate a Pillow thumbnail from an UploadedFile; return a ContentFile."""
    from django.core.files.base import ContentFile

    img = Image.open(image_file)
    img.thumbnail(size, Image.LANCZOS)
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    name_lower = image_file.name.lower()
    if name_lower.endswith(".webp"):
        fmt, ext = "WEBP", ".webp"
    else:
        fmt, ext = "JPEG", ".jpg"
    img.save(buf, format=fmt, quality=85)
    base = image_file.name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = base.rsplit(".", 1)[0]
    return ContentFile(buf.getvalue(), name=f"thumb_{stem}{ext}")


def _apply_history_filters(qs, data):
    from datetime import datetime, time, timedelta
    from .services import DHAKA_TZ

    if data.get("date_from"):
        start = datetime.combine(data["date_from"], time.min).replace(tzinfo=DHAKA_TZ)
        qs = qs.filter(created_at__gte=start)
    if data.get("date_to"):
        end = datetime.combine(data["date_to"], time.min).replace(tzinfo=DHAKA_TZ) + timedelta(days=1)
        qs = qs.filter(created_at__lt=end)
    if data.get("status"):
        qs = qs.filter(status=data["status"])
    if data.get("order_number"):
        raw = data["order_number"].strip().lstrip("Aa")
        try:
            qs = qs.filter(pk=int(raw))
        except ValueError:
            qs = qs.none()
    return qs


# ── Orders queue ──────────────────────────────────────────────────────────────

@staff_required
def orders(request):
    queue = (
        Order.objects
        .filter(status__in=[Order.RECEIVED, Order.PREPARING, Order.READY])
        .select_related("account__user")
        .prefetch_related("items__menu_item", "status_events__changed_by")
        .order_by("created_at")
    )
    ctx = {
        "queue": queue,
        "next_status": Order.NEXT_STATUS,
        "status_labels": dict(Order.STATUS_CHOICES),
    }
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return render(request, "staff/orders_partial.html", ctx)
    return render(request, "staff/orders.html", ctx)


@staff_required
@require_POST
def order_advance(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    next_st = Order.NEXT_STATUS.get(order.status)
    try:
        update_order_status(order, next_st, actor=request.user)
        messages.success(request, f"Order {order.number} moved to {next_st}.")
    except (InvalidStatusTransition, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect("staff:orders")


# ── Menu management ───────────────────────────────────────────────────────────

@staff_required
def menu_list(request):
    items = MenuItem.objects.filter(archived=False).order_by("category", "name")
    archived = MenuItem.objects.filter(archived=True).order_by("name")
    return render(request, "staff/menu_list.html", {
        "items": items,
        "archived": archived,
    })


@staff_required
def menu_add(request):
    if request.method == "POST":
        form = MenuItemForm(request.POST, request.FILES)
        if form.is_valid():
            item = form.save(commit=False)
            if form.cleaned_data.get("image"):
                item.thumbnail = _make_thumbnail(form.cleaned_data["image"])
            item.save()
            messages.success(request, f"'{item.name}' added to menu.")
            return redirect("staff:menu_list")
    else:
        form = MenuItemForm()
    return render(request, "staff/menu_form.html", {"form": form, "is_add": True})


@staff_required
def menu_edit(request, item_id):
    item = get_object_or_404(MenuItem, pk=item_id)
    old_price = item.price
    if request.method == "POST":
        form = MenuItemForm(request.POST, request.FILES, instance=item)
        if form.is_valid():
            new_price = form.cleaned_data["price"]
            updated = form.save(commit=False)
            if form.cleaned_data.get("image"):
                updated.thumbnail = _make_thumbnail(form.cleaned_data["image"])
            if new_price != old_price:
                PriceChange.objects.create(
                    item=item,
                    old_price=old_price,
                    new_price=new_price,
                    changed_by=request.user,
                )
            updated.save()
            messages.success(request, f"'{item.name}' updated.")
            return redirect("staff:menu_list")
    else:
        form = MenuItemForm(instance=item)
    price_history = item.price_changes.select_related("changed_by").order_by("-at")[:10]
    return render(request, "staff/menu_form.html", {
        "form": form,
        "item": item,
        "price_history": price_history,
        "is_add": False,
    })


@staff_required
@require_POST
def menu_toggle(request, item_id):
    item = get_object_or_404(MenuItem, pk=item_id)
    item.available = not item.available
    item.save(update_fields=["available"])
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"available": item.available, "id": item.pk})
    return redirect("staff:menu_list")


@staff_required
@require_POST
def menu_archive(request, item_id):
    item = get_object_or_404(MenuItem, pk=item_id)
    item.archived = True
    item.available = False
    item.save(update_fields=["archived", "available"])
    messages.success(request, f"'{item.name}' archived.")
    return redirect("staff:menu_list")


# ── Order history ─────────────────────────────────────────────────────────────

@staff_required
def history(request):
    form = HistoryFilterForm(request.GET or None)
    qs = (
        Order.objects
        .exclude(status=Order.PENDING_PAYMENT)
        .select_related("account__user")
        .prefetch_related("items__menu_item")
        .order_by("-created_at")
    )
    if form.is_valid():
        qs = _apply_history_filters(qs, form.cleaned_data)

    paginator = Paginator(qs, 25)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    params = request.GET.copy()
    params.pop("page", None)

    return render(request, "staff/history.html", {
        "form": form,
        "page_obj": page_obj,
        "total_count": paginator.count,
        "query_string": params.urlencode(),
    })


@staff_required
def history_csv(request):
    form = HistoryFilterForm(request.GET or None)
    qs = (
        Order.objects
        .exclude(status=Order.PENDING_PAYMENT)
        .select_related("account")
        .prefetch_related("items__menu_item")
        .order_by("-created_at")
    )
    if form.is_valid():
        qs = _apply_history_filters(qs, form.cleaned_data)

    def _rows():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Order #", "Date (Asia/Dhaka)", "Card (masked)",
            "Status", "Items", "Total (BDT)", "Payment Key",
        ])
        yield buf.getvalue()
        for order in qs.iterator(chunk_size=100):
            buf.seek(0)
            buf.truncate()
            items_str = "; ".join(
                f"{oi.menu_item.name} ×{oi.quantity} @ ৳{oi.unit_price}"
                for oi in order.items.all()
            )
            writer.writerow([
                order.number,
                order.created_at.strftime("%Y-%m-%d %H:%M"),
                order.account.masked_card,
                order.get_status_display(),
                items_str,
                str(order.total),
                order.payment_key,
            ])
            yield buf.getvalue()

    response = StreamingHttpResponse(_rows(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="canteen_orders.csv"'
    return response


# ── Rent Statement (P3) ───────────────────────────────────────────────────────

@staff_required
def rent_statement(request):
    import calendar
    from django.utils import timezone
    from .services import DHAKA_TZ, calculate_month_rent

    now_dhaka = timezone.now().astimezone(DHAKA_TZ)
    try:
        year = int(request.GET.get("year", now_dhaka.year))
        month = int(request.GET.get("month", now_dhaka.month))
        if not (1 <= month <= 12):
            month = now_dhaka.month
    except (ValueError, TypeError):
        year = now_dhaka.year
        month = now_dhaka.month

    statement = calculate_month_rent(year, month)
    return render(request, "staff/rent_statement.html", {
        "statement": statement,
        "selected_year": year,
        "selected_month": month,
        "years": range(now_dhaka.year - 2, now_dhaka.year + 2),
        "months": [(m, calendar.month_name[m]) for m in range(1, 13)],
    })


@staff_required
def rent_statement_csv(request):
    import calendar
    from django.utils import timezone
    from .services import DHAKA_TZ, calculate_month_rent

    now_dhaka = timezone.now().astimezone(DHAKA_TZ)
    try:
        year = int(request.GET.get("year", now_dhaka.year))
        month = int(request.GET.get("month", now_dhaka.month))
        if not (1 <= month <= 12):
            month = now_dhaka.month
    except (ValueError, TypeError):
        year = now_dhaka.year
        month = now_dhaka.month

    statement = calculate_month_rent(year, month)

    def _rows():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([f"Canteen Rent Statement - {statement['month_name']} {statement['year']}"])
        writer.writerow(["Date", "Daily Sales (BDT)", "Floor (BDT)", "Percent (%)", "Rent (BDT)"])
        yield buf.getvalue()
        for d in statement["days"]:
            buf.seek(0)
            buf.truncate()
            writer.writerow([
                d["date"].strftime("%Y-%m-%d"),
                str(d["sales"]),
                str(d["floor"]),
                f"{d['percent']}%",
                str(d["rent"]),
            ])
            yield buf.getvalue()
        buf.seek(0)
        buf.truncate()
        writer.writerow([])
        writer.writerow(["TOTAL", str(statement["total_sales"]), "", "", str(statement["total_rent"])])
        yield buf.getvalue()

    filename = f"rent_statement_{year}_{month:02d}.csv"
    response = StreamingHttpResponse(_rows(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response

