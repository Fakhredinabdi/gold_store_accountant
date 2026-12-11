"""Preserve customer activity before removing the live identity."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import ProtectedError
from django.utils import timezone

from shop import services
from shop.models import Customer

from . import debts, vault_services
from .access import actor_name, can_manage_customer_club
from .models import Audit, CustomerRemoval
from .vault_models import VaultAccount


def removal_blocker(customer):
    if debts.customer_balances(customer)["toman"]:
        return "ابتدا بدهی باز مشتری را تسویه کنید."
    if account := VaultAccount.objects.filter(customer=customer).first():
        if vault_services.balances(account, timezone.localdate())["total"]:
            return "ابتدا ماندهٔ حساب صندوق طلای مشتری را تسویه کنید."
        if VaultAccount.objects.active().filter(pk=account.pk).exists():
            return "ابتدا حساب صندوق طلای مشتری را بایگانی کنید."
    return ""


def snapshot_history(customer):
    events = []

    def add(kind, label, at, *, ref="", amount=None, grams=None, note="", pk=None):
        events.append(dict(kind=kind, label=label, at=at, ref=ref, amount=amount, grams=grams, note=note, pk=pk))

    documents = customer.documents.select_related("revision", "reversal").prefetch_related("panel_events")
    for record in documents:
        revision = getattr(record, "revision", None)
        add("document", record.get_direction_display(), record.traded_at, ref=record.code, amount=record.amount,
            note=revision.reason if revision else record.description, pk=record.pk)
        if reversal := getattr(record, "reversal", None):
            add("change", "ابطال سند", reversal.created_at, ref=record.code, amount=reversal.amount, note=reversal.reason)
        for panel in record.panel_events.all():
            add("change", "پنل آب‌شده · " + panel.get_status_display(), panel.created_at,
                ref=record.code, grams=panel.weight, note=panel.note)
    for receipt in customer.receipts.select_related("return_event", "counter_document", "ledger_trade"):
        linked = getattr(receipt, "counter_document", None) or getattr(receipt, "ledger_trade", None)
        add("receipt", "رسید فروش", receipt.purchased_at, ref=linked.code if linked else str(receipt.pk),
            amount=receipt.final_amount, pk=receipt.pk)
        if returned := getattr(receipt, "return_event", None):
            add("change", "برگشت رسید", returned.event_at, ref=str(receipt.pk), note=returned.reason)
    for charge in customer.manual_debts.all():
        add("debt", "بدهی مستقیم", charge.created_at, amount=charge.debt_amount,
            grams=charge.debt_grams, note=charge.description)
    for payment in customer.debt_settlements.all():
        add("settlement", payment.get_mode_display(), payment.created_at, amount=payment.amount,
            grams=payment.applied_grams, note=payment.actor_name)
    if account := VaultAccount.objects.filter(customer=customer).first():
        add("vault", "ثبت حساب صندوق", account.created_at)
        for event in account.events.all():
            add("vault", event.get_kind_display(), event.effective_at, ref=event.code, amount=event.net, grams=event.grams)
        for change in account.changes.all():
            add("vault", change.get_action_display(), change.created_at, note=change.reason)
    actions = {
        "customer_created": "افزودن مشتری", "customer_updated": "ویرایش مشخصات مشتری",
        "customer_archived": "بایگانی مشتری", "customer_restored": "بازیابی مشتری",
    }
    for event in Audit.objects.filter(details__customer=customer.pk, action__in=actions):
        add("change", actions[event.action], event.recorded_at, note=event.actor_name)
    return sorted(events, key=lambda event: event["at"], reverse=True)


@transaction.atomic
def remove_customer(customer_id, actor, reason):
    if not can_manage_customer_club(actor):
        raise PermissionDenied
    reason = reason.strip()
    if not reason or len(reason) > 300:
        raise ValidationError("دلیل حذف را در حداکثر ۳۰۰ نویسه وارد کنید.")
    services.lock_inventory()
    customer = Customer.objects.select_for_update().filter(pk=customer_id, deleted_at__isnull=True).first()
    if customer is None:
        raise ValidationError("پروندهٔ مشتری قبلاً حذف شده است.")
    if account := VaultAccount.objects.filter(customer=customer).first():
        vault_services.lock_vault(account.pk)
    if blocker := removal_blocker(customer):
        raise ValidationError(blocker)
    record = CustomerRemoval.objects.create(
        customer_id=customer.pk, public_id=customer.public_id, customer_name=customer.full_name, actor=actor,
        actor_name=actor_name(actor), reason=reason,
        profile={"mobile": customer.mobile, "national_id": customer.national_id, "birthday": customer.birthday},
        history=snapshot_history(customer),
    )
    try:
        customer.delete()
    except ProtectedError:
        # Keep the ledger's foreign keys while removing all live profile fields.
        Customer.objects.filter(pk=customer_id).update(
            deleted_at=record.created_at, full_name="مشتری حذف‌شده", mobile="", mobile_key=None,
            national_id=None, birthday=None, archived_at=None,
        )
    return record
