import uuid

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from shop.models import Customer

from . import debts
from .counter_forms import toman
from .access import can_manage_customer_club
from .debt_models import DebtSettlement


class SettlementForm(forms.Form):
    request_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    mode = forms.ChoiceField(choices=DebtSettlement.Mode.choices)
    amount = toman("مبلغ دریافتی (تومان)", min_value=1, max_digits=24)
    gram_rate = toman("نرخ هر گرم طلا در زمان تسویه (تومان)", min_value=1)


@never_cache
@require_http_methods(["GET", "POST"])
def settle_customer(request, public_id):
    if not debts.can_settle(request.user):
        raise PermissionDenied
    customer = get_object_or_404(Customer, public_id=public_id, deleted_at__isnull=True)
    form = SettlementForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            payment = debts.settle(customer, request.user, form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, f"{payment.get_mode_display()} ثبت شد.")
            return redirect("customer", public_id=customer.public_id)

    balance = debts.customer_balances(customer)
    if request.method == "GET" and not balance["toman"]:
        return redirect("customer", public_id=customer.public_id)
    return render(request, "counter/debt_settlement.html", {
        "customer": customer, "balance": balance, "form": form, "modes": DebtSettlement.Mode,
    })


class ManualDebtForm(forms.Form):
    request_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    amount = toman("مبلغ بدهی (تومان)", min_value=1, max_digits=24)
    gram_rate = toman("قیمت لحظه‌ای هر گرم طلا (تومان)", min_value=1)
    description = forms.CharField(label="شرح", required=False, max_length=500, widget=forms.Textarea(attrs={"rows": 3}))


@never_cache
@require_http_methods(["GET", "POST"])
def create_customer_debt(request, public_id):
    if not can_manage_customer_club(request.user):
        raise PermissionDenied
    customer = get_object_or_404(Customer, public_id=public_id, deleted_at__isnull=True)
    if customer.archived_at and request.method == "GET":
        messages.error(request, "برای ثبت بدهی، ابتدا مشتری را از بایگانی بازیابی کنید.")
        return redirect("customer", public_id=public_id)
    form = ManualDebtForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            debts.record_manual_debt(customer, request.user, form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "بدهی مشتری ثبت شد.")
            return redirect(reverse("customer", args=[public_id]) + "?history=direct")
    return render(request, "counter/manual_debt.html", {"customer": customer, "form": form})
