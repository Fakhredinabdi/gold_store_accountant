import uuid

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from shop.models import Customer

from . import debts
from .counter_forms import toman
from .counter_services import can_post
from .debt_models import DebtSettlement
from .documents import Document


class SettlementForm(forms.Form):
    request_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    mode = forms.ChoiceField(choices=DebtSettlement.Mode.choices)
    amount = toman("مبلغ دریافتی (تومان)", min_value=1, max_digits=24)
    gram_rate = toman("نرخ هر گرم طلا در زمان تسویه (تومان)", min_value=1)


@never_cache
@require_http_methods(["GET", "POST"])
def settle_customer(request, public_id):
    if not can_post(request.user, Document.Direction.SALE):
        raise PermissionDenied
    customer = get_object_or_404(Customer, public_id=public_id)
    form = SettlementForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            payment = debts.settle(customer, request.user, form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, f"{payment.get_mode_display()} ثبت شد.")
            return redirect("customer", public_id=customer.public_id)

    balance = debts.balances(debts.sale_debts().filter(customer=customer))
    if request.method == "GET" and not balance["toman"]:
        return redirect("customer", public_id=customer.public_id)
    return render(request, "counter/debt_settlement.html", {
        "customer": customer, "balance": balance, "form": form, "modes": DebtSettlement.Mode,
    })
