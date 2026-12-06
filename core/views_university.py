"""University Console views — requires University Admin group or superuser."""
import csv
import io
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.views import redirect_to_login
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponseForbidden, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Account, ConsoleAuditLog, LedgerEntry
from .services import DHAKA_TZ, top_up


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


@university_admin_required
def account_detail(request, account_id):
    account = get_object_or_404(Account.objects.select_related("user"), pk=account_id)
    entries = account.entries.select_related("order", "actor").order_by("-created_at")
    return render(request, "university/account_detail.html", {
        "account": account,
        "entries": entries,
    })


@university_admin_required
@require_POST
def account_toggle_active(request, account_id):
    account = get_object_or_404(Account, pk=account_id)
    account.active = not account.active
    account.save(update_fields=["active"])
    action = ConsoleAuditLog.ACTIVATE if account.active else ConsoleAuditLog.DEACTIVATE
    verb = "Activated" if account.active else "Deactivated"
    ConsoleAuditLog.objects.create(
        action=action,
        actor=request.user,
        target_account=account,
        summary=f"{verb} account {account.full_name or account.user.username} ({account.masked_card})",
    )
    messages.success(request, f"Account {verb.lower()}.")
    return redirect("university:account_detail", account_id=account.pk)


@university_admin_required
@require_POST
def account_unlock(request, account_id):
    account = get_object_or_404(Account, pk=account_id)
    account.reset_pin_lockout()
    ConsoleAuditLog.objects.create(
        action=ConsoleAuditLog.UNLOCK,
        actor=request.user,
        target_account=account,
        summary=f"Unlocked PIN lockout for {account.full_name or account.user.username} ({account.masked_card})",
    )
    messages.success(request, "Account PIN lockout cleared.")
    return redirect("university:account_detail", account_id=account.pk)


@university_admin_required
@require_POST
def account_reset_pin(request, account_id):
    account = get_object_or_404(Account, pk=account_id)
    pin1 = request.POST.get("pin1", "").strip()
    pin2 = request.POST.get("pin2", "").strip()
    if not pin1 or pin1 != pin2:
        messages.error(request, "PINs do not match.")
        return redirect("university:account_detail", account_id=account.pk)
    if not pin1.isdigit() or not (4 <= len(pin1) <= 10):
        messages.error(request, "PIN must be 4 to 10 digits.")
        return redirect("university:account_detail", account_id=account.pk)

    account.set_pin(pin1)
    account.reset_pin_lockout()
    account.save(update_fields=["pin_hash"])
    ConsoleAuditLog.objects.create(
        action=ConsoleAuditLog.PIN_RESET,
        actor=request.user,
        target_account=account,
        summary=f"Reset PIN for {account.full_name or account.user.username} ({account.masked_card})",
    )
    messages.success(request, "PIN updated.")
    return redirect("university:account_detail", account_id=account.pk)


@university_admin_required
@require_POST
def account_replace_card(request, account_id):
    account = get_object_or_404(Account, pk=account_id)
    new_card_uid = request.POST.get("new_card_uid", "").strip().upper()
    if not new_card_uid:
        messages.error(request, "New card number is required.")
        return redirect("university:account_detail", account_id=account.pk)
    if Account.objects.filter(card_uid=new_card_uid).exclude(pk=account.pk).exists():
        messages.error(request, "That card number is already assigned to another account.")
        return redirect("university:account_detail", account_id=account.pk)

    old_masked = account.masked_card
    account.card_uid = new_card_uid
    account.save(update_fields=["card_uid"])
    ConsoleAuditLog.objects.create(
        action=ConsoleAuditLog.CARD_REPLACE,
        actor=request.user,
        target_account=account,
        summary=f"Replaced card {old_masked} with {account.masked_card} for {account.full_name or account.user.username}",
    )
    messages.success(request, f"Card replaced. New card: {account.masked_card}.")
    return redirect("university:account_detail", account_id=account.pk)


class AccountCreateForm(forms.Form):
    full_name = forms.CharField(max_length=120, widget=forms.TextInput(attrs={"class": "form-control"}))
    account_type = forms.ChoiceField(
        choices=Account.ACCOUNT_TYPE_CHOICES,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    university_id = forms.CharField(max_length=40, widget=forms.TextInput(attrs={"class": "form-control"}))
    card_uid = forms.CharField(max_length=32, widget=forms.TextInput(attrs={"class": "form-control"}))
    pin1 = forms.CharField(
        max_length=10,
        label="PIN",
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}),
    )
    pin2 = forms.CharField(
        max_length=10,
        label="Confirm PIN",
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}),
    )
    initial_topup = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=5000,
        label="Optional first top-up (BDT, 1–5000)",
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "1", "max": "5000", "step": "1"}),
    )
    initial_reference = forms.CharField(
        required=False,
        max_length=100,
        label="Payment reference (if topping up)",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    def clean_card_uid(self):
        uid = self.cleaned_data["card_uid"].strip().upper()
        if Account.objects.filter(card_uid=uid).exists():
            raise forms.ValidationError("An account with this card number already exists.")
        return uid

    def clean(self):
        cleaned = super().clean()
        pin1 = cleaned.get("pin1", "").strip()
        pin2 = cleaned.get("pin2", "").strip()
        if pin1 != pin2:
            self.add_error("pin2", "PINs do not match.")
        elif not pin1.isdigit() or not (4 <= len(pin1) <= 10):
            self.add_error("pin1", "PIN must be 4 to 10 digits.")
        return cleaned


@university_admin_required
def account_create(request):
    if request.method == "POST":
        form = AccountCreateForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            User = get_user_model()
            base_username = f"card_{cd['card_uid'].lower()}"
            username = base_username
            if User.objects.filter(username=username).exists():
                username = f"{base_username}_{uuid.uuid4().hex[:6]}"
            with transaction.atomic():
                user = User.objects.create_user(username=username)
                user.set_unusable_password()
                user.save(update_fields=["password"])
                account = Account(
                    user=user,
                    full_name=cd["full_name"].strip(),
                    account_type=cd["account_type"],
                    university_id=cd["university_id"].strip(),
                    card_uid=cd["card_uid"],
                    active=True,
                )
                account.set_pin(cd["pin1"].strip())
                account.save()
                ConsoleAuditLog.objects.create(
                    action=ConsoleAuditLog.ACCOUNT_CREATE,
                    actor=request.user,
                    target_account=account,
                    summary=f"Created {account.get_account_type_display()} account {account.full_name} ({account.masked_card})",
                )
                if cd.get("initial_topup"):
                    amt = Decimal(cd["initial_topup"])
                    ref = (cd.get("initial_reference") or "").strip() or "Initial top-up"
                    top_up(
                        account,
                        amt,
                        idempotency_key=f"create-topup-{uuid.uuid4()}",
                        reference=ref,
                        actor=request.user,
                    )
                    ConsoleAuditLog.objects.create(
                        action=ConsoleAuditLog.TOPUP,
                        actor=request.user,
                        target_account=account,
                        summary=f"Initial top-up ৳{amt} (ref: {ref}) for {account.full_name} ({account.masked_card})",
                    )
            messages.success(request, f"Account created for {account.full_name}.")
            return redirect("university:account_detail", account_id=account.pk)
    else:
        form = AccountCreateForm()
    return render(request, "university/account_create.html", {"form": form})


class TopUpForm(forms.Form):
    amount = forms.IntegerField(
        min_value=1,
        max_value=5000,
        label="Amount (whole BDT, 1–5000)",
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "1", "max": "5000", "step": "1"}),
    )
    reference = forms.CharField(
        max_length=100,
        label="Payment Reference",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. CASH-2026-001 or bKash TxnID"}),
    )
    note = forms.CharField(
        max_length=200,
        required=False,
        label="Note (optional)",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional note"}),
    )
    idempotency_key = forms.CharField(max_length=64, widget=forms.HiddenInput())


@university_admin_required
def account_topup(request, account_id):
    account = get_object_or_404(Account.objects.select_related("user"), pk=account_id)
    if request.method == "POST":
        form = TopUpForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            amount = Decimal(cd["amount"])
            reference = cd["reference"].strip()
            note = (cd.get("note") or "").strip()
            idem_key = cd["idempotency_key"].strip()

            if request.POST.get("confirm") == "1":
                with transaction.atomic():
                    already_exists = LedgerEntry.objects.filter(idempotency_key=idem_key).exists()
                    top_up(
                        account,
                        amount,
                        idempotency_key=idem_key,
                        reference=reference,
                        note=note,
                        actor=request.user,
                    )
                    if not already_exists:
                        ConsoleAuditLog.objects.create(
                            action=ConsoleAuditLog.TOPUP,
                            actor=request.user,
                            target_account=account,
                            summary=f"Topped up ৳{amount} (ref: {reference}) for {account.full_name or account.user.username} ({account.masked_card})",
                        )
                messages.success(request, f"Topped up ৳{amount} for {account.full_name or account.user.username}.")
                return redirect("university:account_detail", account_id=account.pk)

            current_balance = account.balance
            new_balance = current_balance + amount
            return render(request, "university/topup_confirm.html", {
                "account": account,
                "amount": amount,
                "reference": reference,
                "note": note,
                "idempotency_key": idem_key,
                "current_balance": current_balance,
                "new_balance": new_balance,
            })
    else:
        form = TopUpForm(initial={"idempotency_key": str(uuid.uuid4())})

    return render(request, "university/topup.html", {
        "account": account,
        "form": form,
    })


class CateringStaffCreateForm(forms.Form):
    username = forms.CharField(max_length=150, widget=forms.TextInput(attrs={"class": "form-control"}))
    name = forms.CharField(max_length=150, label="Full Name", widget=forms.TextInput(attrs={"class": "form-control"}))
    temporary_password = forms.CharField(
        min_length=4,
        max_length=128,
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}),
    )

    def clean_username(self):
        uname = self.cleaned_data["username"].strip()
        if get_user_model().objects.filter(username=uname).exists():
            raise forms.ValidationError("That username is already taken.")
        return uname


@university_admin_required
def catering_staff_list(request):
    catering_group, _ = Group.objects.get_or_create(name="Catering")
    staff_users = catering_group.user_set.all().order_by("username")
    return render(request, "university/catering_staff.html", {
        "staff_users": staff_users,
    })


@university_admin_required
def catering_staff_create(request):
    if request.method == "POST":
        form = CateringStaffCreateForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            User = get_user_model()
            catering_group, _ = Group.objects.get_or_create(name="Catering")
            with transaction.atomic():
                staff_user = User.objects.create_user(
                    username=cd["username"],
                    password=cd["temporary_password"],
                    first_name=cd["name"].strip(),
                    is_staff=True,
                    is_active=True,
                )
                staff_user.groups.add(catering_group)
                ConsoleAuditLog.objects.create(
                    action=ConsoleAuditLog.STAFF_CREATE,
                    actor=request.user,
                    target_user=staff_user,
                    summary=f"Created catering staff '{staff_user.username}' ({staff_user.first_name})",
                )
            messages.success(request, f"Catering staff '{staff_user.username}' created.")
            return redirect("university:catering_staff")
    else:
        form = CateringStaffCreateForm()
    return render(request, "university/catering_staff_create.html", {"form": form})


@university_admin_required
@require_POST
def catering_staff_toggle(request, user_id):
    catering_group, _ = Group.objects.get_or_create(name="Catering")
    staff_user = get_object_or_404(catering_group.user_set.all(), pk=user_id)
    staff_user.is_active = not staff_user.is_active
    staff_user.save(update_fields=["is_active"])
    action = ConsoleAuditLog.STAFF_ACTIVATE if staff_user.is_active else ConsoleAuditLog.STAFF_DEACTIVATE
    verb = "Activated" if staff_user.is_active else "Deactivated"
    ConsoleAuditLog.objects.create(
        action=action,
        actor=request.user,
        target_user=staff_user,
        summary=f"{verb} catering staff '{staff_user.username}'",
    )
    messages.success(request, f"Catering staff '{staff_user.username}' {verb.lower()}.")
    return redirect("university:catering_staff")


@university_admin_required
@require_POST
def catering_staff_reset_password(request, user_id):
    catering_group, _ = Group.objects.get_or_create(name="Catering")
    staff_user = get_object_or_404(catering_group.user_set.all(), pk=user_id)
    new_pw = request.POST.get("new_password", "").strip()
    if len(new_pw) < 4:
        messages.error(request, "Temporary password must be at least 4 characters.")
        return redirect("university:catering_staff")
    staff_user.set_password(new_pw)
    staff_user.save(update_fields=["password"])
    ConsoleAuditLog.objects.create(
        action=ConsoleAuditLog.STAFF_PASSWORD_RESET,
        actor=request.user,
        target_user=staff_user,
        summary=f"Reset password for catering staff '{staff_user.username}'",
    )
    messages.success(request, f"Password reset for '{staff_user.username}'.")
    return redirect("university:catering_staff")


def _filter_transactions(request):
    qs = (
        LedgerEntry.objects
        .select_related("account__user", "order", "actor")
        .order_by("-created_at")
    )
    date_from_str = request.GET.get("date_from", "").strip()
    date_to_str = request.GET.get("date_to", "").strip()
    kind = request.GET.get("kind", "").strip()
    account_id = request.GET.get("account", "").strip()

    if date_from_str:
        try:
            d_from = date.fromisoformat(date_from_str)
            start = datetime.combine(d_from, time.min).replace(tzinfo=DHAKA_TZ)
            qs = qs.filter(created_at__gte=start)
        except ValueError:
            pass
    if date_to_str:
        try:
            d_to = date.fromisoformat(date_to_str)
            end = datetime.combine(d_to, time.min).replace(tzinfo=DHAKA_TZ) + timedelta(days=1)
            qs = qs.filter(created_at__lt=end)
        except ValueError:
            pass
    if kind in dict(LedgerEntry.KIND_CHOICES):
        qs = qs.filter(kind=kind)
    if account_id:
        try:
            qs = qs.filter(account_id=int(account_id))
        except ValueError:
            qs = qs.none()

    return qs, {
        "date_from": date_from_str,
        "date_to": date_to_str,
        "kind": kind,
        "account": account_id,
    }


@university_admin_required
def transactions_list(request):
    qs, filters = _filter_transactions(request)
    paginator = Paginator(qs, 25)
    page_obj = paginator.get_page(request.GET.get("page", 1))
    params = request.GET.copy()
    params.pop("page", None)
    accounts = Account.objects.select_related("user").order_by("full_name", "pk")
    return render(request, "university/transactions.html", {
        "page_obj": page_obj,
        "filters": filters,
        "query_string": params.urlencode(),
        "kind_choices": LedgerEntry.KIND_CHOICES,
        "accounts": accounts,
    })


@university_admin_required
def transactions_csv(request):
    qs, _ = _filter_transactions(request)

    def _rows():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Date (Asia/Dhaka)", "Account", "Card (masked)",
            "Type", "Amount (BDT)", "Reference / Order", "Actor", "Idempotency Key",
        ])
        yield buf.getvalue()
        for entry in qs.iterator(chunk_size=100):
            buf.seek(0)
            buf.truncate()
            acct_name = entry.account.full_name or entry.account.user.username
            ref = entry.reference or (f"Order {entry.order.number}" if entry.order else "")
            actor = entry.actor.username if entry.actor else "kiosk"
            writer.writerow([
                entry.created_at.astimezone(DHAKA_TZ).strftime("%Y-%m-%d %H:%M"),
                acct_name,
                entry.account.masked_card,
                entry.get_kind_display(),
                str(entry.amount),
                ref,
                actor,
                entry.idempotency_key,
            ])
            yield buf.getvalue()

    response = StreamingHttpResponse(_rows(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="university_transactions.csv"'
    return response


@university_admin_required
def audit_log(request):
    qs = (
        ConsoleAuditLog.objects
        .select_related("actor", "target_account", "target_user")
        .order_by("-created_at")
    )
    paginator = Paginator(qs, 25)
    page_obj = paginator.get_page(request.GET.get("page", 1))
    return render(request, "university/audit_log.html", {
        "page_obj": page_obj,
    })


@university_admin_required
def rent_statement(request):
    import calendar
    from .services import calculate_month_rent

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
    return render(request, "university/rent_statement.html", {
        "statement": statement,
        "selected_year": year,
        "selected_month": month,
        "years": range(now_dhaka.year - 2, now_dhaka.year + 2),
        "months": [(m, calendar.month_name[m]) for m in range(1, 13)],
    })


@university_admin_required
def rent_statement_csv(request):
    from .services import calculate_month_rent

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
