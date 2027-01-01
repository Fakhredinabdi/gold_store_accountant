from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .set_codes import component_suffixes
from .forms import LocationForm, PieceForm
from .inventory_audit import log_actor
from .models import (
    Category, Code, Customer, DisplayGroup, IntakeBatch, IntakePreference, InventoryEvent, InventoryState,
    Location, Movement, Observation, Piece, Receipt, ReceiptReturn, RemovalBatch, SaleLine, SetRevision, Stocktake,
)
from .presentation import code_label, jalali_birthday, key, manager, mobile_key


def lock_inventory():
    InventoryState.objects.get_or_create(pk=1)
    InventoryState.objects.select_for_update().get(pk=1)


def resolve_code(value, *, include_deleted=False):
    record = Code.objects.select_related("piece", "location").filter(pk=key(value)).first()
    if record and (include_deleted or not (record.piece or record.location).deleted_at):
        return record
    return None


def validate_destination(location):
    if location is not None and not Location.objects.filter(pk=location.pk).exists():
        raise ValidationError("این محل حذف شده است. محل دیگری انتخاب کنید.")


def is_set_code(value):
    return Piece.all_objects.filter(set_code__iexact=key(value)).exists()


def reserve(label, *, piece=None, location=None, is_alias=False):
    if Code.objects.filter(pk=key(label)).exists() or is_set_code(label):
        raise ValidationError("این کد قبلاً ثبت شده است.")
    return Code.objects.create(
        key=key(label), label=label, piece=piece, location=location, is_alias=is_alias,
    )


@transaction.atomic
def create_category(name, prefix, allows_parts=False, *, instance=None):
    lock_inventory()
    if Category.objects.filter(Q(name=name) | Q(prefix_key=key(prefix))).exclude(pk=instance.pk if instance else None).exists():
        raise ValidationError("نام یا پیشوند این دسته قبلاً ثبت شده است.")
    values = dict(name=name, prefix=prefix, prefix_key=key(prefix), allows_parts=allows_parts)
    if instance is None:
        return Category.objects.create(**values)
    Category.objects.filter(pk=instance.pk).update(**values)
    instance.refresh_from_db()
    return instance


def update_code(target, old_code, new_code):
    if old_code == new_code:
        return
    relation = {"piece": target} if isinstance(target, Piece) else {"location": target}
    canonical = target.code_set.filter(pk=key(old_code)).first()
    replacement = Code.objects.filter(pk=key(new_code)).first()
    if replacement and not target.code_set.filter(pk=replacement.pk).exists():
        raise ValidationError("این کد قبلاً ثبت شده است.")
    if canonical and key(old_code) != key(new_code):
        target.code_set.filter(pk=canonical.pk).update(is_alias=True)
    if replacement:
        target.code_set.filter(pk=replacement.pk).update(label=new_code, is_alias=False)
    else:
        reserve(new_code, **relation)
    target.code = new_code


@transaction.atomic
def save_location(data, files, location_id=None):
    lock_inventory()
    location = get_object_or_404(Location.objects.select_for_update(), pk=location_id) if location_id else Location()
    old_code = location.code
    form = LocationForm(data, files, instance=location)
    if not form.is_valid():
        return form
    location = form.save(commit=False)
    try:
        if location_id:
            update_code(location, old_code, location.code)
        elif Code.objects.filter(pk=key(location.code)).exists():
            raise ValidationError("این کد قبلاً ثبت شده است.")
    except ValidationError as error:
        form.add_error("code", error)
        return form
    if form.has_changed():
        location.save()
    if not location_id:
        reserve(location.code, location=location)
    return form


@transaction.atomic
def add_alias(label, *, piece=None, location=None):
    lock_inventory()
    target = piece or location
    get_object_or_404(type(target), pk=target.pk)
    return reserve(label, piece=piece, location=location, is_alias=True)


def record_movement(piece, kind, actor, source=None, destination=None, **kwargs):
    movement = Movement.objects.create(
        piece=piece, kind=kind, actor=actor, from_location=source,
        to_location=destination, **kwargs,
    )
    if destination:
        active = Stocktake.objects.filter(location=destination, closed_at__isnull=True).first()
        if active and not active.observations.filter(piece=piece).exists():
            observation, _ = Observation.objects.get_or_create(
                stocktake=active, key=key(piece.code), defaults={"code": piece.code, "piece": piece},
            )
            if observation.piece_id is None:
                observation.piece = piece
                observation.save(update_fields=["piece"])
    return movement


def intake(piece, actor, *, remember=False):
    return register_pieces(piece, actor, remember=remember)[1][0]


def coin_code_stem(piece, category):
    if piece.kind == Piece.Kind.COIN and piece.net_weight is not None:
        return f"{int(piece.net_weight * 1000)}{category.prefix}"
    return ""


def next_coin_number(stem):
    prefix = key(stem)
    labels = Code.objects.filter(key__regex=rf"^{re.escape(prefix)}[0-9]{{3,}}$").values_list("pk", flat=True)
    return max((int(label[len(prefix):]) for label in labels.iterator()), default=0) + 1


@transaction.atomic
def register_pieces(piece, actor, *, quantity=1, request_key=None, remember=False, parts=None):
    if quantity < 1:
        raise ValidationError("تعداد قطعه باید دست‌کم یک باشد.")
    lock_inventory()
    if request_key and (existing := IntakeBatch.objects.filter(request_key=request_key).first()):
        if existing.actor_id != actor.pk:
            raise PermissionDenied
        return existing, list(existing.pieces.order_by("pk"))
    destination = piece.location
    validate_destination(destination)
    category = Category.objects.select_for_update().get(pk=piece.category_id)
    if parts is not None:
        if not (request_key and category.allows_parts and piece.kind == Piece.Kind.GOLD
                and quantity == 1 and 2 <= len(parts) <= 40):
            raise ValidationError("ثبت جزئی برای این مجموعه امکان‌پذیر نیست.")
        quantity = len(parts)
    stem = coin_code_stem(piece, category)
    number = next_coin_number(stem) if stem else category.next_number
    base = None
    if parts is not None:
        categories = Category.objects.exclude(pk=category.pk).values_list("name", "prefix")
        suffixes = list(component_suffixes((component_type(part) for part in parts), categories))
        while True:
            base = f"{category.prefix}{number:04d}"
            number += 1
            labels = [base + suffix for suffix in suffixes]
            if not is_set_code(base) and not Code.objects.filter(pk__in=[key(x) for x in [base, *labels]]).exists():
                break
    batch = None
    if request_key:
        batch = IntakeBatch.objects.create(
            request_key=request_key, actor=actor, is_set=parts is not None,
            photo=piece.photo.file if parts is not None and piece.photo else "",
        )
    fields = ("category_id", "location_id", "name", "kind", "used", "net_weight", "non_gold_weight",
              "fee_method", "fee_amount")
    shared = {field: getattr(piece, field) for field in fields}
    pieces = []
    for index in range(quantity):
        if parts is not None:
            label = labels[index]
        elif stem:
            label = f"{stem}{number:03d}"
            number += 1
        else:
            while True:
                label = f"{category.prefix}{number:04d}"
                number += 1
                if not Code.objects.filter(pk=key(label)).exists() and not is_set_code(label):
                    break
        item = piece if index == 0 else Piece(**shared, photo=piece.photo.name)
        if parts is not None:
            part = parts[index]
            item.set_code = base
            item.component_category = part.get("component_category")
            item.photo = part.get("photo") or batch.photo.name
            item.name = f"{shared['name']} · {part['name']}"
            item.net_weight, item.non_gold_weight = part["net_weight"], part["non_gold_weight"]
            item.fee_method, item.fee_amount = part["fee_method"], part["fee_amount"]
        item.code, item.intake_batch = label, batch
        item.save()
        reserve(label, piece=item)
        record_movement(item, Movement.Kind.INTAKE, actor, destination=destination)
        pieces.append(item)
    if not stem:
        category.next_number = number
        category.save(update_fields=["next_number"])
    if remember:
        IntakePreference.objects.update_or_create(user=actor, defaults={"category": category})
    return batch, pieces


@transaction.atomic
def update_piece(piece_id, data, files, actor):
    lock_inventory()
    piece = get_object_or_404(Piece.objects.select_for_update(), pk=piece_id)
    if piece.set_code:
        raise ValidationError("برای ویرایش جزء از صفحهٔ مجموعه استفاده کنید.")
    source = piece.location
    old_stem = coin_code_stem(piece, piece.category)
    form = PieceForm(data, files, instance=piece)
    if not form.is_valid() or not form.has_changed():
        return form
    if not piece.photo and piece.set_photo:
        piece.photo = piece.set_photo.name
    new_location = form.cleaned_data["location"]
    if not piece.available and new_location:
        form.add_error("location", "برای بازگرداندن قطعهٔ فروخته‌شده، برگشت فروش را ثبت کنید.")
        return form
    new_code = form.cleaned_data["code"]
    new_stem = coin_code_stem(piece, piece.category)
    if new_stem and old_stem != new_stem and new_code == piece.code:
        new_code = f"{new_stem}{next_coin_number(new_stem):03d}"
    try:
        update_code(piece, piece.code, new_code)
    except ValidationError as error:
        form.add_error("code", error)
        return form
    group_id = piece.group_id
    if source != new_location:
        piece.group = None
    piece.save()
    if source != new_location:
        if group_id:
            close_small_group(group_id)
        record_movement(piece, Movement.Kind.MOVE, actor, source, new_location)
    return form


def close_small_group(group_id):
    remaining = Piece.objects.filter(group_id=group_id)
    if remaining.count() < 2:
        remaining.update(group=None, modified_at=timezone.now())
        DisplayGroup.objects.filter(pk=group_id).update(closed_at=timezone.now())


@transaction.atomic
def delete_piece(piece_id, actor):
    lock_inventory()
    piece = get_object_or_404(Piece.objects.select_for_update(), pk=piece_id)
    if piece.set_code and not Piece.objects.filter(set_code=piece.set_code).exclude(pk=piece.pk).exists():
        raise ValidationError("این آخرین جزء است. برای حذف کل مجموعه از حذف گروهی موجودی استفاده کنید.")
    return remove_pieces([piece], actor)


@transaction.atomic
def remove_pieces(pieces, actor):
    lock_inventory()
    ids = {piece.pk for piece in pieces}
    if not ids:
        raise ValidationError("قطعه‌ای برای حذف انتخاب نشده است.")
    pieces = list(Piece.objects.select_for_update().filter(pk__in=ids))
    if len(pieces) != len(ids):
        raise ValidationError("موجودی تغییر کرده است. قطعه‌ها را دوباره انتخاب کنید.")
    if any(not piece.available for piece in pieces) or SaleLine.objects.filter(
        piece_id__in=ids, receipt__return_event__isnull=True,
    ).exists():
        raise ValidationError("برای حذف قطعهٔ فروخته‌شده ابتدا برگشت فروش را ثبت کنید.")
    batch = RemovalBatch.objects.create(actor=actor)
    group_ids = {piece.group_id for piece in pieces if piece.group_id}
    log_actor(actor, "delete")
    Piece.objects.filter(pk__in=ids).update(deleted_at=batch.created_at, group=None, modified_at=batch.created_at)
    Movement.objects.bulk_create([
        Movement(piece=piece, kind=Movement.Kind.REMOVAL, actor=actor, from_location_id=piece.location_id,
                 removal_batch=batch)
        for piece in pieces
    ])
    if group_ids:
        log_actor(actor, "detach")
        for group_id in group_ids:
            close_small_group(group_id)
    return batch


def pending_removal(batch):
    return Piece.all_objects.filter(
        deleted_at=batch.created_at,
    ).filter(Exists(Movement.objects.filter(piece_id=OuterRef("pk"), removal_batch=batch, kind=Movement.Kind.REMOVAL)))


def restore_removed_piece(piece, event, actor, batch=None):
    destination = piece.location if piece.location_id and not piece.location.deleted_at else None
    group_id = event.changes.get("group_id", [None])[0] if event else None
    piece.location = destination
    piece.group_id = group_id if destination and group_id and Piece.objects.filter(
        group_id=group_id, group__closed_at__isnull=True, location=destination, available=True,
    ).exists() else None
    piece.deleted_at = None
    piece.save(update_fields=["deleted_at", "location", "group"])
    record_movement(piece, Movement.Kind.RESTORE, actor, destination=destination, removal_batch=batch)


@transaction.atomic
def restore_removal_batch(batch, actor):
    lock_inventory()
    pieces = list(pending_removal(batch).select_for_update().order_by("pk"))
    events = InventoryEvent.objects.filter(
        target="piece", action="delete", target_id__in=[piece.pk for piece in pieces],
    ).order_by("target_id", "-pk").distinct("target_id")
    by_piece = {event.target_id: event for event in events}
    log_actor(actor, "restore")
    for piece in pieces:
        restore_removed_piece(piece, by_piece.get(piece.pk), actor, batch)
    return len(pieces)


@transaction.atomic
def restore_removal_event(event, actor):
    lock_inventory()
    piece = get_object_or_404(Piece.all_objects.select_for_update(), pk=event.target_id)
    deleted_at = event.changes.get("deleted_at", [None, None])[1]
    if not deleted_at or piece.deleted_at != parse_datetime(deleted_at):
        return False
    batch = RemovalBatch.objects.filter(
        created_at=piece.deleted_at, movement__kind=Movement.Kind.REMOVAL, movement__piece=piece,
    ).first()
    log_actor(actor, "restore")
    restore_removed_piece(piece, event, actor, batch)
    return True


@transaction.atomic
def delete_location(location_id, actor):
    lock_inventory()
    location = get_object_or_404(Location.objects.select_for_update(), pk=location_id)
    if location.stocktake_set.filter(closed_at__isnull=True).exists():
        raise ValidationError("قبل از حذف محل، شمارش باز آن را ببندید.")
    group_ids = set()
    log_actor(actor, "move")
    for piece in Piece.objects.select_for_update().filter(location=location):
        if piece.group_id:
            group_ids.add(piece.group_id)
        piece.location = None
        piece.group = None
        piece.save(update_fields=["location", "group"])
        record_movement(piece, Movement.Kind.MOVE, actor, source=location, reason="حذف محل نگهداری")
    for group_id in group_ids:
        close_small_group(group_id)
    log_actor(actor, "delete")
    location.deleted_at = timezone.now()
    location.save(update_fields=["deleted_at"])


@transaction.atomic
def make_group(location, codes, group_id=None):
    lock_inventory()
    resolved = [resolve_code(code) for code in codes]
    piece_ids = {row.piece_id for row in resolved if row and row.piece_id}
    if len(piece_ids) != len(codes) or len(piece_ids) < (1 if group_id is not None else 2):
        raise ValidationError("قطعه‌های متفاوت و کافی را انتخاب کنید.")
    pieces = Piece.objects.select_for_update().filter(pk__in=piece_ids)
    if any(not piece.available or piece.location_id != location.id or piece.group_id for piece in pieces):
        raise ValidationError("همهٔ قطعه‌های انتخاب‌شده باید در همین محل، موجود و بدون اتصال باشند.")
    if group_id is not None:
        group = DisplayGroup.objects.filter(pk=group_id, closed_at__isnull=True).first()
        if not group or not Piece.objects.filter(group=group, location=location, available=True).exists():
            raise ValidationError("اتصال انتخاب‌شده در این محل پیدا نشد.")
    else:
        group = DisplayGroup.objects.create()
    pieces.update(group=group, modified_at=timezone.now())
    return group


@transaction.atomic
def dissolve_group(location, group_id):
    lock_inventory()
    group = DisplayGroup.objects.filter(pk=group_id, closed_at__isnull=True).first()
    pieces = Piece.objects.filter(group=group, location=location, available=True) if group else Piece.objects.none()
    if not pieces.exists():
        raise ValidationError("اتصال انتخاب‌شده در این محل پیدا نشد.")
    pieces.update(group=None, modified_at=timezone.now())
    close_small_group(group.pk)


@transaction.atomic
def detach_piece(piece_id):
    lock_inventory()
    piece = get_object_or_404(Piece.objects.select_for_update(), pk=piece_id)
    if not piece.group_id:
        return
    group_id = piece.group_id
    piece.group = None
    piece.save(update_fields=["group"])
    close_small_group(group_id)


@transaction.atomic
def move_piece(piece_id, destination, mode, actor, reason="", stocktake=None):
    lock_inventory()
    piece = get_object_or_404(Piece.objects.select_for_update(), pk=piece_id)
    validate_destination(destination)
    if not piece.available:
        raise ValidationError(f"قطعهٔ {piece.code} فروخته شده است.")
    if stocktake:
        if not manager(actor) or not stocktake.closed_at or not reason:
            raise ValidationError("اصلاح موجودی به گزارش بسته، مدیر و دلیل نیاز دارد.")
        if not stocktake.observations.filter(piece=piece).exclude(status=Observation.Status.CONFIRMED).exists():
            raise ValidationError("این قطعه در مغایرت‌های گزارش وجود ندارد.")
    group_id = piece.group_id
    allowed_modes = {"group", "detach"} if group_id else {"piece"}
    if mode not in allowed_modes:
        raise ValidationError("گروه قطعه تغییر کرده است. شیوهٔ انتقال را دوباره انتخاب کنید.")
    if group_id and destination is None and mode == "group":
        raise ValidationError("برای انتقال گروه یک محل انتخاب کنید.")
    members = Piece.objects.select_for_update().filter(group_id=group_id) if mode == "group" else [piece]
    if mode == "detach":
        piece.group = None
        piece.save(update_fields=["group"])
        close_small_group(group_id)
    destination_id = destination.pk if destination else None
    if stocktake and piece.location_id == destination_id:
        raise ValidationError("برای اصلاح موجودی یک مقصد متفاوت انتخاب کنید.")
    for member in members:
        if member.location_id == destination_id:
            continue
        source = member.location
        member.location = destination
        member.save(update_fields=["location"])
        kind = Movement.Kind.CORRECTION if stocktake else Movement.Kind.MOVE
        record_movement(
            member, kind, actor, source, destination, reason=reason, stocktake=stocktake,
        )


class SaleConflict(ValidationError):
    def __init__(self, codes):
        self.codes = codes
        super().__init__("قطعه‌های زیر دیگر برای فروش موجود نیستند · " + "، ".join(codes))


def line_value(weight, method, amount, rate):
    with localcontext() as ctx:
        ctx.prec = 60
        metal = weight * rate
        fee = {
            Piece.Fee.PERCENT: metal * amount / 100,
            Piece.Fee.PER_GRAM: weight * amount,
            Piece.Fee.FIXED: amount,
        }[method]
        return metal + fee


def line_estimate(weight, method, amount, rate):
    return line_value(weight, method, amount, rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


@transaction.atomic
def confirm_sale(data, actor):
    from accounting.access import allowed

    lock_inventory()
    if not allowed(actor, "use_checkout", "read_customers", legacy=True):
        raise PermissionDenied
    existing = Receipt.objects.filter(request_key=data["request_key"]).first()
    if existing:
        if existing.seller_id != actor.pk:
            raise ValidationError("شناسهٔ این فروش معتبر نیست.")
        return existing

    requested_codes = [key(row["code"]) for row in data["selection"]]
    codes = Code.objects.in_bulk(requested_codes)
    pieces = Piece.objects.select_for_update().in_bulk(
        {code.piece_id for code in codes.values() if code.piece_id},
    )
    unavailable = [
        row["code"] for row in data["selection"]
        if not (code := codes.get(key(row["code"])))
        or code.piece_id not in pieces or not pieces[code.piece_id].available
    ]
    if unavailable:
        raise SaleConflict(unavailable)

    selected = {}
    groups = set()
    values = []
    rate = data["gram_rate"]
    seller_name = actor.get_full_name() or actor.get_username()
    for row in data["selection"]:
        piece = pieces[codes[key(row["code"])].piece_id]
        if piece.pk in selected:
            raise ValidationError(f"قطعهٔ {piece.code} دو بار انتخاب شده است.")
        if piece.net_weight is None:
            piece.net_weight = row["net_weight"]
        if not piece.fee_method or piece.fee_amount is None:
            piece.fee_method, piece.fee_amount = row["fee_method"], row["fee_amount"]
        if piece.net_weight is None or not piece.fee_method or piece.fee_amount is None:
            raise ValidationError(f"وزن خالص و اجرت قطعهٔ {piece.code} را کامل کنید.")
        value = line_value(piece.net_weight, piece.fee_method, piece.fee_amount, rate)
        values.append(value)
        estimate = value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        if piece.group_id:
            groups.add(piece.group_id)
        selected[piece.pk] = (piece, estimate)
    with localcontext() as ctx:
        ctx.prec = 60
        total = sum(values, Decimal(0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if total >= 10 ** 28:
        raise ValidationError("برآورد فروش از محدودهٔ قابل ثبت بیشتر است.")

    customer = Customer.objects.select_for_update().filter(national_id=data["national_id"]).first()
    if customer:
        if not data["buyer_confirmed"] or data["full_name"] != customer.full_name:
            raise ValidationError("خریدار موجود را با کد ملی بازیابی و هویت او را تأیید کنید.")
    else:
        if not data["full_name"]:
            raise ValidationError("نام و نام خانوادگی خریدار را وارد کنید.")
        customer = Customer.objects.create(
            national_id=data["national_id"], full_name=data["full_name"],
            mobile=data["mobile"], birthday=data["birthday"],
        )

    receipt = Receipt.objects.create(
        request_key=data["request_key"], customer=customer, buyer_name=customer.full_name,
        buyer_national_id=customer.national_id, seller=actor, seller_name=seller_name,
        purchased_at=data["purchased_at"], gram_rate=rate, estimate=total,
        final_amount=data["final_amount"], difference=data["final_amount"] - total,
    )
    for piece, estimate in selected.values():
        previous = piece.location
        SaleLine.objects.create(
            receipt=receipt, piece=piece, code=piece.code, piece_name=piece.name,
            net_weight=piece.net_weight, fee_method=piece.fee_method, fee_amount=piece.fee_amount,
            gram_rate=rate, estimate=estimate, previous_location=previous,
            previous_location_code=previous.code if previous else "",
            previous_location_name=previous.name if previous else "", seller_name=seller_name,
        )
        piece.available = False
        piece.location = None
        piece.group = None
        piece.save(update_fields=["net_weight", "fee_method", "fee_amount", "available", "location", "group"])
        record_movement(piece, Movement.Kind.SALE, actor, source=previous, receipt=receipt)
    for group_id in groups:
        close_small_group(group_id)
    return receipt


@transaction.atomic
def reverse_receipt(receipt_id, location, reason, actor):
    from accounting.access import audit, is_owner, owner_id

    lock_inventory()
    if not (is_owner(actor) if owner_id() else manager(actor)) or not reason:
        raise ValidationError("برگشت فروش به مدیر و دلیل نیاز دارد.")
    receipt = Receipt.objects.get(pk=receipt_id)
    if receipt.reversed_at:
        return receipt
    validate_destination(location)
    now = timezone.now()
    restored = Piece.objects.select_for_update().filter(sale_lines__receipt=receipt)
    for piece in restored:
        piece.available = True
        piece.location = location
        piece.save(update_fields=["available", "location"])
        record_movement(piece, Movement.Kind.REVERSAL, actor, destination=location, receipt=receipt, reason=reason)
    ReceiptReturn.objects.create(receipt=receipt, event_at=now, reason=reason, location=location, actor=actor)
    audit("receipt_returned", actor, receipt=receipt.pk, reason=reason)
    return receipt


@transaction.atomic
def start_stocktake(location, actor):
    lock_inventory()
    get_object_or_404(Location, pk=location.pk)
    active = Stocktake.objects.filter(location=location, closed_at__isnull=True).first()
    if active:
        return active
    latest = Movement.objects.order_by("-pk").values_list("pk", flat=True).first()
    count = Stocktake.objects.create(location=location, started_by=actor, movement_watermark=latest or 0)
    Observation.objects.bulk_create([
        Observation(stocktake=count, code=piece.code, key=key(piece.code), piece=piece, expected=True)
        for piece in Piece.objects.filter(location=location, available=True)
    ])
    return count


def count_statuses(count, observations, *, closing=False):
    if count.closed_at:
        return
    moved = set(Movement.objects.filter(
        Q(from_location_id=count.location_id) | Q(to_location_id=count.location_id),
        pk__gt=count.movement_watermark, piece_id__in=[obs.piece_id for obs in observations if obs.piece_id],
    ).values_list("piece_id", flat=True))
    for obs in observations:
        if obs.piece_id in moved:
            obs.status = Observation.Status.MOVED
        elif not obs.expected:
            obs.status = Observation.Status.UNEXPECTED
        elif obs.observed_at:
            obs.status = Observation.Status.CONFIRMED
        elif closing:
            obs.status = Observation.Status.MISSING


@transaction.atomic
def observe(count_id, raw_code):
    lock_inventory()
    count = Stocktake.objects.get(pk=count_id)
    if count.closed_at:
        raise ValidationError("این شمارش بسته شده است.")
    label = code_label(raw_code)
    target = resolve_code(label, include_deleted=True)
    if target and (target.piece or target.location).deleted_at:
        raise ValidationError("این کد حذف شده است.")
    if target and target.piece_id:
        label, piece = target.piece.code, target.piece
    else:
        piece = None
    obs = count.observations.filter(piece=piece).order_by("-expected", "pk").first() if piece else None
    if obs is None:
        obs, _ = Observation.objects.get_or_create(
            stocktake=count, key=key(label), defaults={"piece": piece, "code": label},
        )
    if not obs.observed_at:
        obs.observed_at = timezone.now()
        obs.save(update_fields=["observed_at"])
    return obs


@transaction.atomic
def close_stocktake(count_id, actor):
    lock_inventory()
    count = Stocktake.objects.get(pk=count_id)
    if not count.closed_at:
        observations = list(count.observations.all())
        count_statuses(count, observations, closing=True)
        Observation.objects.bulk_update(observations, ["status"])
        count.closed_at = timezone.now()
        count.closed_by = actor
        count.save(update_fields=["closed_at", "closed_by"])
    return count


def _validate_customer_identity(national_id, mobile, *, exclude_id=None):
    customers = Customer.objects.exclude(pk=exclude_id)
    if national_id and customers.filter(national_id=national_id).exists():
        raise ValidationError("این کد ملی به مشتری دیگری تعلق دارد.")
    if not mobile:
        raise ValidationError("شمارهٔ همراه معتبر نیست.")
    if existing := customers.filter(mobile_key=mobile).first():
        if existing.archived_at:
            raise ValidationError("این شماره در بایگانی باشگاه ثبت شده است. مشتری را بازیابی کنید.")
        raise ValidationError("این شمارهٔ همراه به مشتری دیگری تعلق دارد.")


@transaction.atomic
def create_club_customer(data, actor):
    from accounting.access import audit, can_manage_customer_club

    if not can_manage_customer_club(actor):
        raise PermissionDenied
    lock_inventory()
    mobile = mobile_key(data["mobile"])
    _validate_customer_identity(data["national_id"], mobile)
    customer = Customer.objects.create(
        full_name=data["full_name"], mobile=mobile, mobile_key=mobile,
        national_id=data["national_id"] or None, birthday=data["birthday"],
    )
    audit("customer_created", actor, customer=customer.pk)
    return customer


@transaction.atomic
def set_customer_archived(customer_id, actor, *, archived):
    from accounting.access import audit, can_manage_customer_club
    from accounting.debts import customer_balances

    if not can_manage_customer_club(actor):
        raise PermissionDenied
    lock_inventory()
    customer = Customer.objects.select_for_update().filter(pk=customer_id, deleted_at__isnull=True).first()
    if customer is None:
        raise ValidationError("پروندهٔ مشتری حذف شده است.")
    if bool(customer.archived_at) == archived:
        return
    if archived and customer_balances(customer)["toman"]:
        raise ValidationError("ابتدا بدهی باز مشتری را تسویه کنید.")
    customer.archived_at = timezone.now() if archived else None
    customer.save(update_fields=["archived_at"])
    audit("customer_archived" if archived else "customer_restored", actor, customer=customer.pk)


@transaction.atomic
def update_customer(customer_id, data):
    lock_inventory()
    customer = Customer.objects.select_for_update().filter(pk=customer_id, deleted_at__isnull=True).first()
    if customer is None:
        raise ValidationError("پروندهٔ مشتری حذف شده است.")
    if customer.archived_at:
        raise ValidationError("برای ویرایش، ابتدا مشتری را از بایگانی بازیابی کنید.")
    mobile = mobile_key(data["mobile"])
    _validate_customer_identity(data["national_id"], mobile, exclude_id=customer_id)
    birthday = data["birthday"]
    if jalali_birthday(birthday) == jalali_birthday(customer.birthday):
        birthday = customer.birthday
    Customer.objects.filter(pk=customer_id).update(**{
        **data, "mobile": mobile, "mobile_key": mobile, "national_id": data["national_id"] or None,
        "birthday": birthday,
    })


def component_type(data):
    category = data.get("component_category")
    return category.name if category else data["name"]


def next_component_code(base, data, category_id):
    # Deleted pieces and old labels still own their codes. A printed label must
    # never start pointing at a different component, including after a restore.
    prefix = key(base)
    occupied = Code.objects.filter(key__startswith=prefix).values_list("key", flat=True)
    suffixes = [value[len(prefix):] for value in occupied]
    categories = Category.objects.exclude(pk=category_id).values_list("name", "prefix")
    suffix = next(component_suffixes([component_type(data)], categories, reserved=suffixes))
    return code_label(base + suffix)


def component_version(piece):
    return (piece.modified_at or piece.created_at).isoformat()


@transaction.atomic
def save_component(base, data, actor, *, piece_id=None):
    if not manager(actor):
        raise PermissionDenied
    lock_inventory()
    items = Piece.objects.filter(set_code=base, intake_batch__is_set=True)
    parent = items.select_related("category", "intake_batch", "set_revision").order_by("pk").first()
    if not parent:
        raise ValidationError("این مجموعه دیگر در موجودی نیست.")
    location = data["location"]
    validate_destination(location)
    if piece_id is None:
        existing = Piece.all_objects.filter(part_request_key=data["request_key"]).first()
        if existing:
            if existing.intake_batch_id != parent.intake_batch_id:
                raise ValidationError("شناسهٔ درخواست معتبر نیست.")
            return existing
        if items.count() >= 40:
            raise ValidationError("هر مجموعه حداکثر ۴۰ جزء دارد.")
        piece = Piece(
            category=parent.category, set_code=base, intake_batch=parent.intake_batch, set_revision=parent.set_revision,
            part_request_key=data["request_key"], used=parent.used, kind=Piece.Kind.GOLD,
            code=next_component_code(base, data, parent.category_id),
        )
        source = None
    else:
        piece = get_object_or_404(items.select_for_update(of=("self",)), pk=piece_id)
        if not piece.available:
            raise ValidationError("برای ویرایش جزء فروخته‌شده ابتدا برگشت فروش را ثبت کنید.")
        if data["version"] != component_version(piece):
            raise ValidationError("این جزء تغییر کرده است. صفحه را دوباره باز کنید.")
        source = piece.location
        old_group = piece.group_id
        if source != location:
            piece.group = None
        if data["component_category"] != piece.component_category or (
            not data["component_category"] and data["name"] != piece.component_name
        ):
            # Preserve the label for changes to a description within the same type.
            categories = list(Category.objects.exclude(pk=parent.category_id).values_list("name", "prefix"))
            previous_type = piece.component_category or piece.component_name
            old = next(component_suffixes([str(previous_type)], categories))
            new = next(component_suffixes([component_type(data)], categories))
            if old.lower() != new.lower():
                update_code(piece, piece.code, next_component_code(base, data, parent.category_id))
    piece.name = f"{parent.collection_name} · {data['name']}"
    if len(piece.name) > 100:
        raise ValidationError("نام مجموعه و جزء با هم بیش از ۱۰۰ حرف است.")
    for field in ("component_category", "net_weight", "non_gold_weight", "fee_method", "fee_amount"):
        setattr(piece, field, data[field])
    piece.location = location
    piece.photo = data["photo"] or parent.set_photo.name
    piece.save()
    if piece_id is None:
        reserve(piece.code, piece=piece)
        record_movement(piece, Movement.Kind.INTAKE, actor, destination=location)
    elif source != location:
        if old_group:
            close_small_group(old_group)
        record_movement(piece, Movement.Kind.MOVE, actor, source, location)
    return piece


def set_version(members):
    from django.utils.crypto import salted_hmac
    state = ",".join(f"{p.pk}:{component_version(p)}:{p.available}" for p in members)
    return salted_hmac("shop.set-edit", state).hexdigest()


@transaction.atomic
def edit_collection(code, data, actor):
    if not manager(actor):
        raise PermissionDenied
    lock_inventory()
    # Keep shared metadata in sync even on removed parts, so a later restore
    # cannot bring back an old cover or title. No receipt snapshots are changed.
    items = list(Piece.all_objects.select_for_update(of=("self",)).filter(
        set_code=code, intake_batch__is_set=True,
    ).select_related("location", "category", "intake_batch", "set_revision").order_by("pk"))
    active = [item for item in items if item.deleted_at is None]
    if not active or set_version(active) != data["version"]:
        raise ValidationError("اجزای مجموعه تغییر کرده‌اند. صفحه را دوباره باز کنید.")
    first = active[0]
    category = Category.objects.get(pk=data["category"].pk)
    if category.pk != first.category_id and not category.allows_parts:
        raise ValidationError("این دسته برای مجموعه فعال نیست.")
    title = data["name"]
    if any(len(title) + 3 + len(item.component_name) > 100 for item in items):
        raise ValidationError("نام مجموعه و هر جزء با هم باید حداکثر ۱۰۰ حرف باشند. نام کوتاه‌تری انتخاب کنید.")
    target = data.get("destination")
    destination = None
    if target and target != "unassigned":
        destination = Location.objects.filter(pk=target).first()
        if not destination:
            raise ValidationError("محل انتخابی دیگر در دسترس نیست.")
    moving = [p for p in active if target and p.available and p.location != destination]
    groups = {p.group_id for p in moving if p.group_id}
    if groups and (not destination or Piece.objects.filter(group_id__in=groups).exclude(
        pk__in=[p.pk for p in moving]
    ).exists()):
        raise ValidationError("برای انتقال، ابتدا اتصال قطعه‌ها را از صفحهٔ محل باز کنید.")
    previous = first.set_photo.name
    revision = SetRevision.objects.create(
        batch=first.intake_batch, actor=actor, category=category, name=title, photo=data["photo"] or "",
    )
    log_actor(actor, "edit")
    for item in items:
        source = item.location
        item.name = f"{title} · {item.component_name}"
        item.category = category
        item.set_revision = revision
        if not item.photo or item.photo.name == previous:
            item.photo = revision.photo.name
        if item in moving:
            item.location = destination
        if item.available and not item.deleted_at and data.get("condition"):
            item.used = data["condition"] == "used"
        item.save(update_fields=["name", "category", "set_revision", "photo", "location", "used"])
        if source != item.location:
            record_movement(item, Movement.Kind.MOVE, actor, source, destination)
