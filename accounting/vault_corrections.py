"""Append replacements for corrected vault facts and preserve each prior receipt."""
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from shop.presentation import TEHRAN

from . import vault_services as vault
from .access import actor_name
from .vault_models import VaultAccount, VaultChange, VaultEvent, VaultReplacement


TERMS = (
    "kind", "rule_id", "effective_at", "maturity", "direct_gold", "external_fund_id",
    "grams", "rate", "gross", "net", "change", "suggested_penalty", "penalty", "penalty_reason", "receivable",
)


def subject(event):
    return event.source_id or event.pk


def latest_change(account, source_event_id):
    return account.changes.filter(source_event_id=source_event_id).first()


def changes_for(account):
    return account.events.current().select_related("rule", "actor").prefetch_related("allocations")


def replay(account, current_events, previous, desired, edit=None):
    """Build the active ledger from the requested facts, in effective order."""
    previous_id = previous.pk if previous else None
    current = {subject(event): event for event in current_events}
    entries = [event for event in current_events if event.pk != previous_id]
    if desired:
        entries.append(desired)

    edited_date = vault.effective_time(edit["effective_date"], edit["effective_time"]) if edit else None
    desired_id = desired.pk if desired else None
    entries.sort(key=lambda event: (
        edited_date if edit and event.pk == desired_id else event.effective_at, subject(event),
    ))
    lots = {}
    balance = vault.ZERO
    replacements = []
    if previous and desired is None:
        replacements.append((previous, None))
    result = None
    for event in entries:
        previous_copy = current.get(subject(event))
        amend = edit if event.pk == desired_id else None
        values = {field: getattr(event, field) for field in TERMS}
        if amend:
            values.update(effective_at=edited_date, rate=amend.get("rate", vault.ZERO))
            fund = amend["external_fund"]
            values["external_fund_id"] = fund.pk if fund else None
        day = timezone.localdate(values["effective_at"], TEHRAN)
        allocations = ()
        if event.kind == VaultEvent.Kind.DEPOSIT:
            if amend:
                values.update(vault.deposit_values(amend, event.direct_gold, values["rate"]))
                values["maturity"] = vault.maturity_date(day, event.rule)
            balance += values["grams"]
            if balance >= 10 ** 13:
                raise ValidationError("وزن از محدودهٔ قابل ثبت بیشتر است.")
        else:
            if amend:
                values["grams"] = amend["grams"]
            try:
                allocations, early, suggested = vault.allocate(values["grams"], day, lots.values())
            except ValidationError as error:
                raise ValidationError(
                    "این تغییر باعث کسری موجودی برای رسید %(receipt)s می‌شود.",
                    params={"receipt": event.code},
                ) from error
            values["suggested_penalty"] = suggested
            if amend:
                penalty = amend.get("penalty")
                values.update(vault.withdrawal_values(
                    values["grams"], values["rate"], early, suggested,
                    suggested if penalty is None else penalty, amend.get("penalty_reason") or "",
                ))
            balance -= values["grams"]
            for deposit_id, used, _ in allocations:
                deposit, remaining = lots[deposit_id]
                if remaining == used:
                    del lots[deposit_id]
                else:
                    lots[deposit_id] = (deposit, remaining - used)

        values["balance"] = balance
        old_allocations = {(item.deposit_id, item.grams, item.early)
                           for item in previous_copy.allocations.all()} if previous_copy else set()
        unchanged = previous_copy and all(getattr(previous_copy, name) == value for name, value in values.items())
        if unchanged and old_allocations == set(allocations):
            saved = previous_copy
        else:
            saved = vault.post_event(account, event.actor, event.actor_name, uuid4(), allocations,
                                     source_id=subject(event), **values)
            if previous_copy:
                replacements.append((previous_copy, saved))
        if event.kind == VaultEvent.Kind.DEPOSIT:
            lots[saved.pk] = (saved, saved.grams)
        if event.pk == desired_id:
            result = saved
    return result, replacements


def record_change(account, actor, action, reason, *, previous=None, desired=None, edit=None,
                  archived=None, reverts=None):
    reason = reason.strip()
    if not reason or len(reason) > 300:
        raise ValidationError("دلیل تغییر را در حداکثر ۳۰۰ نویسه بنویسید.")
    replacements = []
    result = None
    source_id = None
    if archived is None:
        vault.require_active_account(account)
        source_id = subject(previous or desired)
        entries = list(changes_for(account))
        result, replacements = replay(account, entries, previous, desired, edit)
    change = VaultChange.objects.create(
        account=account, actor=actor, actor_name=actor_name(actor), action=action, reason=reason,
        archived=archived, source_event_id=source_id, before_event=previous, after_event=result, reverts=reverts,
    )
    VaultReplacement.objects.bulk_create(
        VaultReplacement(previous=original, successor=successor, change=change)
        for original, successor in replacements
    )
    return change


@transaction.atomic
def archive_account(account, actor, reason):
    vault.require_manager(actor)
    vault.lock_vault(account.pk)
    vault.require_active_account(account)
    return record_change(account, actor, VaultChange.Action.ARCHIVE, reason, archived=True)


@transaction.atomic
def correct_event(account, actor, event, reason, edit=None):
    vault.require_manager(actor)
    vault.lock_vault(account.pk)
    if not account.events.current().filter(pk=event.pk).exists():
        raise ValidationError("این رسید پیش‌تر تغییر کرده است. آخرین نسخه را باز کنید.")
    action = VaultChange.Action.REMOVE if edit is None else VaultChange.Action.EDIT
    return record_change(account, actor, action, reason, previous=event,
                         desired=event if edit is not None else None, edit=edit)


@transaction.atomic
def restore(change, actor, reason):
    vault.require_manager(actor)
    account = change.account
    vault.lock_vault(account.pk)
    if latest_change(account, change.source_event_id).pk != change.pk:
        raise ValidationError("ابتدا آخرین تغییر این حساب یا تراکنش را بررسی کنید.")
    if change.archived is not None:
        if VaultAccount.objects.filter(pk=account.pk, customer__deleted_at__isnull=False).exists():
            raise ValidationError("پروندهٔ مشتری این حساب حذف شده است.")
        return record_change(account, actor, VaultChange.Action.RESTORE, reason,
                             archived=not change.archived, reverts=change)
    current = account.events.current().filter(Q(source_id=change.source_event_id) | Q(pk=change.source_event_id)).first()
    return record_change(account, actor, VaultChange.Action.RESTORE, reason,
                         previous=current, desired=change.before_event, reverts=change)
