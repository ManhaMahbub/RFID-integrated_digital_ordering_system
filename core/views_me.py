"""Student self-service balance page. No persistent Django auth session."""
from datetime import datetime, timedelta

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone

from .forms import MeLoginForm
from .models import Account

ME_SESSION_KEY = "me_account_id"
ME_EXPIRES_KEY = "me_expires"
ME_TTL_MINUTES = 2


def me_index(request):
    """Card ID + PIN entry. On success, store account in session for 2 minutes."""
    if request.method == "POST":
        form = MeLoginForm(request.POST)
        if form.is_valid():
            card_uid = form.cleaned_data["card_uid"].strip().upper()
            pin_raw = form.cleaned_data["pin"]
            try:
                account = Account.objects.get(card_uid=card_uid, active=True)
                if account.is_locked():
                    form.add_error(None, "This card is temporarily locked due to 5 incorrect PIN attempts. Please try again in 15 minutes.")
                elif account.check_pin(pin_raw):
                    account.reset_pin_lockout()
                    expires = timezone.now() + timedelta(minutes=ME_TTL_MINUTES)
                    request.session[ME_SESSION_KEY] = account.pk
                    request.session[ME_EXPIRES_KEY] = expires.isoformat()
                    return redirect("me:balance")
                else:
                    account.record_failed_pin()
                    if account.is_locked():
                        form.add_error(None, "Too many incorrect PIN attempts. Card locked for 15 minutes.")
                    else:
                        form.add_error("pin", "Incorrect PIN.")
            except Account.DoesNotExist:
                form.add_error("card_uid", "Card not found or account inactive.")
    else:
        form = MeLoginForm()
    return render(request, "me/index.html", {"form": form})


def me_balance(request):
    """Read-only balance + last 50 transactions. Session expires after 2 minutes."""
    account_id = request.session.get(ME_SESSION_KEY)
    expires_str = request.session.get(ME_EXPIRES_KEY)

    if not account_id or not expires_str:
        messages.warning(request, "Please sign in to view your balance.")
        return redirect("me:index")

    try:
        expires = datetime.fromisoformat(expires_str)
    except (ValueError, TypeError):
        return redirect("me:index")

    if timezone.now() > expires:
        request.session.pop(ME_SESSION_KEY, None)
        request.session.pop(ME_EXPIRES_KEY, None)
        messages.warning(request, "Your session expired (2-minute limit). Please sign in again.")
        return redirect("me:index")

    try:
        account = Account.objects.get(pk=account_id)
    except Account.DoesNotExist:
        return redirect("me:index")

    entries = account.entries.order_by("-created_at")[:50]
    return render(request, "me/balance.html", {
        "account": account,
        "masked_card": account.masked_card,
        "balance": account.balance,
        "entries": entries,
        "expires": expires,
    })


def me_logout(request):
    request.session.pop(ME_SESSION_KEY, None)
    request.session.pop(ME_EXPIRES_KEY, None)
    messages.info(request, "You have been signed out.")
    return redirect("me:index")
