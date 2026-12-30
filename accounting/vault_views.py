"""Store-manager workflows for customer gold accounts."""
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import F, OuterRef, Q, Subquery, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from shop.forms import ClubCustomerForm, JalaliDateField, PersianDecimal, PersianInteger
from shop.models import Customer
from shop.presentation import TEHRAN, digits, jalali_birthday, jalali_date, mobile_key

from . import vault_corrections as corrections
from . import vault_services as vault
from .attachments import files_for, read_attachment
from .counter_forms import toman, MESGHAL_FACTOR
from .vault_models import ExternalFund, VaultAccount, VaultChange, VaultEvent, VaultReplacement, VaultRule


class EnrollmentForm(ClubCustomerForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["full_name"].required = False

    def clean_national_id(self):
        value = self.cleaned_data["national_id"]
        if value:
            vault.validate_national_id(value)
        return value


class MobileForm(ClubCustomerForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ("full_name", "national_id", "birthday"):
            del self.fields[field]


class ExternalFundForm(forms.Form):
    name = forms.CharField(label="نام صندوق خارجی", max_length=100)


class RuleForm(forms.Form):
    duration = PersianInteger(label="مدت انتظار", min_value=0, max_value=3650)
    unit = forms.ChoiceField(label="واحد مدت", choices=VaultRule.Unit.choices)
    penalty_rate = toman("جریمه (تومان برای هر گرم)", max_digits=18)


class TehranTimeField(forms.TimeField):
    def to_python(self, value):
        return super().to_python(digits(value) if isinstance(value, str) else value)


class OperationForm(forms.Form):
    effective_date = JalaliDateField(label="تاریخ شمسی")
    effective_time = TehranTimeField(label="ساعت تهران", required=False, input_formats=["%H:%M", "%H:%M:%S", "%H%M"],
                                     widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "dir": "ltr"}))
    amount = toman("مبلغ دریافتی (تومان)", min_value=1, max_digits=24)
    rate = toman("نرخ واقعی هر گرم طلای ۱۸ عیار (تومان)", min_value=1)
    rate_factor = str(MESGHAL_FACTOR)
    mesghal_rate = toman("نرخ مظنه (تومان)", min_value=1, max_digits=13, required=False)

    def clean(self):
        data = super().clean()
        if "rate" in self.fields and not self.errors:
            quote = data.pop("mesghal_rate", None)
            if bool(quote) == bool(data.get("rate")):
                self.add_error("rate", "یکی از دو نرخ گرم یا مظنه را وارد کنید.")
            elif quote:
                value = (quote / MESGHAL_FACTOR).quantize(Decimal(1), rounding=ROUND_HALF_UP)
                data["rate"] = self.fields["rate"].clean(str(value))
        return data

    external_fund = forms.ModelChoiceField(label="صندوق خارجی", queryset=ExternalFund.objects.order_by("name"))
    grams = PersianDecimal(label="وزن طلا (گرم)", max_digits=17, decimal_places=4, min_value=Decimal("0.0001"))
    penalty = toman("جریمهٔ نهایی (تومان)", required=False, max_digits=24)
    penalty_reason = forms.CharField(label="دلیل تغییر جریمه", max_length=300, required=False)
    request_key = forms.UUIDField(widget=forms.HiddenInput)
    token = forms.CharField(widget=forms.HiddenInput, required=False, max_length=100000)

    def __init__(self, *args, kind, direct=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["external_fund"].required = ExternalFund.objects.exists()
        omit = ("amount",)
        if kind == VaultEvent.Kind.DEPOSIT:
            omit = ("penalty", "penalty_reason", *(("rate", "amount") if direct else ("grams",)))
        if "rate" in omit:
            del self.fields["mesghal_rate"]
        else:
            self.fields["rate"].required = False
            for name in ("rate", "mesghal_rate"):
                self.fields[name].widget.attrs["inputmode"] = "numeric"
        for name in omit:
            del self.fields[name]


@never_cache
@require_GET
def accounts(request):
    vault.require_manager(request.user)
    term = request.GET.get("q", "").strip()[:150]
    account_view = request.session.get("vault_accounts_view", "rows")
    requested_view = request.GET.get("view")
    if requested_view in ("cards", "rows") and requested_view != account_view:
        request.session["vault_accounts_view"] = account_view = requested_view
    active_accounts = VaultAccount.objects.active()
    events = VaultEvent.objects.current()
    latest = events.filter(account_id=OuterRef("pk"))
    included = Q(events__in=events.filter(account__in=active_accounts))
    deposits = Q(events__kind=VaultEvent.Kind.DEPOSIT)
    funds = ExternalFund.objects.annotate(
        deposited=Sum("events__grams", filter=included & deposits, default=0),
        withdrawn=Sum("events__grams", filter=included & ~deposits, default=0),
    ).annotate(held=F("deposited") - F("withdrawn")).order_by("name")
    sorts = {
        "newest": ("جدیدترین حساب", "-created_at", "-pk"),
        "oldest": ("قدیمی‌ترین حساب", "created_at", "pk"),
        "name": ("نام مشتری", "customer__full_name", "pk"),
        "recent": ("آخرین عملیات", F("last_operation").desc(nulls_last=True), "-pk"),
        "balance": ("بیشترین موجودی", F("current_balance").desc(nulls_last=True), "-pk"),
    }
    sort = request.GET.get("sort")
    if sort not in sorts:
        sort = "newest"
    rows = active_accounts.annotate(
        current_balance=Subquery(latest.values("balance")[:1]),
        last_operation=Subquery(latest.values("effective_at")[:1]),
    ).select_related("customer").order_by(*sorts[sort][1:])
    if term:
        rows = rows.filter(Q(customer__full_name__icontains=term) | Q(customer__national_id__contains=digits(term))
                           | Q(customer__mobile_key__contains=mobile_key(term) or digits(term)))
    return render(request, "counter/vault.html", {
        "page": Paginator(rows, 25).get_page(request.GET.get("page")),
        "term": term, "sort": sort, "sorts": sorts,
        "funds": funds,
        "account_view": account_view,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def enroll(request):
    vault.require_manager(request.user)
    mobile_form = MobileForm(request.POST if request.method == "POST" else None)
    form = None
    if request.method == "POST" and mobile_form.is_valid():
        mobile = mobile_form.cleaned_data["mobile"]
        customer = Customer.objects.filter(mobile_key=mobile).first()
        if request.POST.get("operation") == "confirm":
            form = EnrollmentForm(request.POST)
            if form.is_valid():
                try:
                    account = vault.enroll(request.user, **form.cleaned_data)
                except ValidationError as error:
                    form.add_error(None, error)
                else:
                    return redirect("vault-account", public_id=account.public_id)
        elif customer and hasattr(customer, "vault_account"):
            return redirect("vault-account", public_id=customer.vault_account.public_id)
        else:
            initial = {"mobile": mobile}
            if customer:
                initial.update(full_name=customer.full_name, national_id=customer.national_id,
                               birthday=jalali_birthday(customer.birthday))
            form = EnrollmentForm(initial=initial)
    return render(request, "counter/vault_enroll.html", {"mobile_form": mobile_form, "form": form})


@never_cache
@require_http_methods(["GET", "POST"])
def settings(request):
    vault.require_manager(request.user)
    fund_form = ExternalFundForm(request.POST if request.POST.get("action") == "fund" else None)
    if fund_form.is_valid():
        _, created = ExternalFund.objects.get_or_create(name=fund_form.cleaned_data["name"])
        if created:
            messages.success(request, "صندوق خارجی ثبت شد.")
        else:
            messages.info(request, "صندوقی با این نام وجود دارد.")
        return redirect("vault-settings")
    rules = VaultRule.objects.select_related("actor").order_by("-pk")
    current = rules.first()
    initial = {name: getattr(current, name) for name in ("unit", "duration", "penalty_rate")} if current else {}
    form = RuleForm(request.POST if request.method == "POST" and not fund_form.is_bound else None, initial=initial)
    if request.method == "POST" and form.is_valid():
        vault.set_rule(request.user, **form.cleaned_data)
        messages.success(request, "قانون صندوق ثبت شد.")
        return redirect("vault-settings")
    return render(request, "counter/vault_settings.html", {"form": form, "rules": rules[:20], "fund_form": fund_form, "funds": ExternalFund.objects.order_by("name")})


def day_series(start, end):
    return (start + timedelta(days=index) for index in range((end - start).days + 1))


def chart_points(values, *, step=False, ceiling=None):
    if not values:
        return ""
    low, high = min(min(values), 0), max(max(values), 0, ceiling or 0)
    scale = high - low or 1
    points = []
    for index, value in enumerate(values):
        x = round(4 + 592 * index / max(len(values) - 1, 1), 2)
        y = round(128 - 120 * (value - low) / scale, 2)
        if points and step:
            points.append((x, points[-1][1]))
        points.append((x, y))
    if len(points) == 1:
        points.append((596, points[0][1]))
    return " ".join(f"{x},{y}" for x, y in points)


@never_cache
@require_GET
def account(request, public_id):
    vault.require_manager(request.user)
    record = get_object_or_404(VaultAccount.objects.select_related("customer"), public_id=public_id)
    day = timezone.localdate(timezone=TEHRAN)
    events = record.events.current().select_related("external_fund", "account")
    start = day - timedelta(days=29)
    opening = events.filter(effective_at__date__lt=start).values_list("balance", flat=True).first() or Decimal(0)
    closes = {}
    for entry in events.filter(effective_at__date__gte=start).reverse():
        closes[timezone.localdate(entry.effective_at, TEHRAN)] = entry.balance
    trend = []
    for date in day_series(start, day):
        opening = closes.get(date, opening)
        trend.append((date, opening))
    return render(request, "counter/vault_account.html", {
        "account": record, "balances": vault.balances(record, day), "trend": trend,
        "archived": not VaultAccount.objects.active().filter(pk=record.pk).exists(),
        "points": chart_points([weight for _, weight in trend], step=True),
        "page": Paginator(events, 25).get_page(request.GET.get("page")),
    })


@never_cache
@require_http_methods(["GET", "POST"])
def operation(request, public_id, kind):
    vault.require_manager(request.user)
    if kind not in VaultEvent.Kind.values:
        raise Http404
    record = get_object_or_404(VaultAccount.objects.active().select_related("customer"), public_id=public_id)
    now = timezone.localtime(timezone.now(), TEHRAN)
    direct = kind == "deposit" and request.GET.get("mode") == "gold"
    form = OperationForm(request.POST if request.method == "POST" else None, kind=kind, direct=direct,
                         initial={"effective_date": jalali_date(now), "effective_time": now.strftime("%H:%M"), "request_key": uuid.uuid4()})
    priced = token = None
    if request.method == "POST" and form.is_valid() and request.POST.get("operation") != "edit":
        data = form.cleaned_data
        data["mode"] = "gold" if direct else "cash"
        request_key = data["request_key"]
        try:
            if existing := vault.posted(record, request.user, request_key, kind):
                return redirect("vault-receipt-code", public_id=public_id, code=existing.code)
            if request.POST.get("operation") == "confirm":
                event = vault.confirm(record, request.user, kind, data, request_key, data["token"])
                return redirect("vault-receipt-code", public_id=public_id, code=event.code)
            priced = vault.quote(record, kind, data)
            token = vault.review_token(record, request.user, request_key, data, priced)
        except ValidationError as error:
            form.add_error(None, error)
    return render(request, "counter/vault_operation.html", {
        "account": record, "form": form, "kind": kind, "label": VaultEvent.Kind(kind).label,
        "direct": direct, "priced": priced, "token": token,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def receipt(request, public_id, code=None, pk=None):
    vault.require_manager(request.user)
    events = VaultEvent.objects.select_related("account__customer", "external_fund").filter(account__public_id=public_id)
    if pk is not None:
        event = get_object_or_404(events, pk=pk)
        return redirect("vault-receipt-code", public_id=public_id, code=event.code)
    if not code.startswith("V-"):
        raise Http404
    event = get_object_or_404(events, receipt_number=code[2:])
    if request.method == "POST":
        try:
            event.transactionattachment_set.create(actor=request.user, **read_attachment(request))
            messages.success(request, "مدرک تراکنش ذخیره شد.")
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
        return redirect("vault-receipt-code", public_id=public_id, code=code)
    replacement = VaultReplacement.objects.filter(previous=event).select_related("change", "successor").first()
    archived = not VaultAccount.objects.active().filter(pk=event.account_id).exists()
    return render(request, "counter/vault_receipt.html", {
        "attachments": files_for(event, vault=True), "can_attach": True,
        "event": event, "account": event.account, "replacement": replacement, "archived": archived,
    })


class ChangeForm(forms.Form):
    reason = forms.CharField(label="دلیل تغییر", max_length=300, widget=forms.Textarea(attrs={"rows": 3}))


class EditOperationForm(OperationForm):
    reason = forms.CharField(label="دلیل تغییر", max_length=300, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, event, **kwargs):
        when = timezone.localtime(event.effective_at, TEHRAN)
        initial = {
            "effective_date": jalali_date(when), "effective_time": when.strftime("%H:%M"),
            "external_fund": event.external_fund_id, "grams": event.grams, "rate": event.rate,
            "amount": event.gross, "penalty": event.penalty if event.penalty_reason else None,
            "penalty_reason": event.penalty_reason,
        }
        super().__init__(*args, kind=event.kind, direct=event.direct_gold, initial=initial, **kwargs)
        del self.fields["request_key"], self.fields["token"]
        self.fields["external_fund"].required = event.external_fund_id is not None
        self.fields["effective_time"].required = True


@never_cache
@require_http_methods(["GET", "POST"])
def change_event(request, public_id, code, action):
    vault.require_manager(request.user)
    if action not in (VaultChange.Action.EDIT, VaultChange.Action.REMOVE):
        raise Http404
    record = get_object_or_404(VaultAccount.objects.active().select_related("customer"), public_id=public_id)
    event = get_object_or_404(record.events.current().select_related("rule"), receipt_number=code.removeprefix("V-"))
    data = request.POST if request.method == "POST" else None
    editing = action == VaultChange.Action.EDIT
    form = EditOperationForm(data, event=event) if editing else ChangeForm(data)
    if request.method == "POST" and form.is_valid():
        values = form.cleaned_data.copy()
        try:
            change = corrections.correct_event(record, request.user, event, values.pop("reason"), values if editing else None)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "تغییر ثبت شد.")
            return redirect("vault-change-detail", pk=change.pk)
    return render(request, "counter/vault_change_form.html", {
        "account": record, "event": event, "title": VaultChange.Action(action).label, "form": form,
        "destructive": not editing,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def archive_account(request, public_id):
    vault.require_manager(request.user)
    record = get_object_or_404(VaultAccount.objects.active().select_related("customer"), public_id=public_id)
    form = ChangeForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            change = corrections.archive_account(record, request.user, form.cleaned_data["reason"])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "حساب از فهرست فعال خارج شد.")
            return redirect("vault-change-detail", pk=change.pk)
    return render(request, "counter/vault_change_form.html", {
        "account": record, "title": "حذف حساب صندوق", "form": form, "destructive": True, "archive": True,
        "balance": record.events.current().values_list("balance", flat=True).first(),
    })


@never_cache
@require_GET
def history(request):
    vault.require_manager(request.user)
    changes = VaultChange.objects.select_related("account__customer", "before_event", "after_event")
    if account_id := request.GET.get("account"):
        try:
            changes = changes.filter(account__public_id=uuid.UUID(account_id))
        except ValueError:
            raise Http404
    if term := request.GET.get("q", "").strip()[:150]:
        receipt_number = digits(term.upper().removeprefix("V-"))
        changes = changes.filter(Q(account__customer__full_name__icontains=term) | Q(actor_name__icontains=term)
                                 | Q(before_event__receipt_number=receipt_number)
                                 | Q(after_event__receipt_number=receipt_number))
    return render(request, "counter/vault_history.html", {
        "page": Paginator(changes, 25).get_page(request.GET.get("page")),
    })


@never_cache
@require_http_methods(["GET", "POST"])
def change_detail(request, pk):
    vault.require_manager(request.user)
    change = get_object_or_404(VaultChange.objects.select_related(
        "account__customer", "before_event__external_fund", "after_event__external_fund",
    ), pk=pk)
    recent = corrections.latest_change(change.account, change.source_event_id)
    can_restore = recent.pk == change.pk and (
        change.archived is not None or VaultAccount.objects.active().filter(pk=change.account_id).exists()
    )
    form = ChangeForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            restored = corrections.restore(change, request.user, form.cleaned_data["reason"])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "بازیابی ثبت شد.")
            return redirect("vault-change-detail", pk=restored.pk)
    return render(request, "counter/vault_change_detail.html", {
        "change": change, "account": change.account, "can_restore": can_restore, "form": form,
        "affected": Paginator(change.replacements.select_related("previous", "successor").order_by("pk"), 25)
        .get_page(request.GET.get("page")),
    })
