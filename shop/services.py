from decimal import Decimal, ROUND_HALF_UP, localcontext

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .forms import PieceForm
from .models import (
    Category, Code, Customer, DisplayGroup, InventoryState, Location, Movement,
    Observation, Piece, Receipt, ReceiptReturn, SaleLine, Stocktake,
)
from .presentation import code_label, key, manager


def lock_inventory():
    InventoryState.objects.get_or_create(pk=1)
    InventoryState.objects.select_for_update().get(pk=1)


def resolve_code(value):
    return Code.objects.select_related("piece", "location").filter(pk=key(value)).first()


def reserve(label, *, piece=None, location=None, is_alias=False):
    if Code.objects.filter(pk=key(label)).exists():
        raise ValidationError("این کد قبلاً ثبت شده است.")
    return Code.objects.create(
        key=key(label), label=label, piece=piece, location=location, is_alias=is_alias,
    )


@transaction.atomic
def create_category(name, prefix):
    lock_inventory()
    if Category.objects.filter(Q(name=name) | Q(prefix_key=key(prefix))).exists():
        raise ValidationError("نام یا پیشوند این دسته قبلاً ثبت شده است.")
    return Category.objects.create(name=name, prefix=prefix, prefix_key=key(prefix))


@transaction.atomic
def save_location(form):
    lock_inventory()
    location = form.save(commit=False)
    creating = location.pk is None
    if creating and Code.objects.filter(pk=key(location.code)).exists():
        raise ValidationError("این کد قبلاً ثبت شده است.")
    if creating:
        location.save()
        reserve(location.code, location=location)
    else:
        location.save(update_fields=["name", "kind", "color", "size", "side", "photo"])
    return location


@transaction.atomic
def add_alias(label, *, piece=None, location=None):
    lock_inventory()
    return reserve(label, piece=piece, location=location, is_alias=True)


def record_movement(piece, kind, actor, source=None, destination=None, **kwargs):
    movement = Movement.objects.create(
        piece=piece, kind=kind, actor=actor, from_location=source,
        to_location=destination, **kwargs,
    )
    if destination:
        active = Stocktake.objects.filter(location=destination, closed_at__isnull=True).first()
        if active:
            observation, _ = Observation.objects.get_or_create(
                stocktake=active, key=key(piece.code), defaults={"code": piece.code, "piece": piece},
            )
            if observation.piece_id is None:
                observation.piece = piece
                observation.save(update_fields=["piece"])
    return movement


@transaction.atomic
def intake(piece, actor):
    lock_inventory()
    category = Category.objects.select_for_update().get(pk=piece.category_id)
    number = category.next_number
    while True:
        label = f"{category.prefix}{number:04d}"
        if not Code.objects.filter(pk=key(label)).exists():
            break
        number += 1
    category.next_number = number + 1
    category.save(update_fields=["next_number"])
    piece.code = label
    piece.save()
    reserve(label, piece=piece)
    record_movement(piece, Movement.Kind.INTAKE, actor, destination=piece.location)
    return piece


@transaction.atomic
def update_piece(piece_id, data, files):
    lock_inventory()
    piece = Piece.objects.select_for_update().get(pk=piece_id)
    form = PieceForm(data, files, instance=piece)
    if form.is_valid():
        piece = form.save(commit=False)
        piece.save(update_fields=["name", "photo", "net_weight", "non_gold_weight", "fee_method", "fee_amount"])
    return form


def close_small_group(group_id):
    remaining = Piece.objects.filter(group_id=group_id)
    if remaining.count() < 2:
        remaining.update(group=None)
        DisplayGroup.objects.filter(pk=group_id).update(closed_at=timezone.now())


@transaction.atomic
def make_group(location, codes):
    lock_inventory()
    resolved = [resolve_code(code) for code in codes]
    piece_ids = {row.piece_id for row in resolved if row and row.piece_id}
    if len(piece_ids) != len(codes) or len(piece_ids) < 2:
        raise ValidationError("کد حداقل دو قطعهٔ متفاوت را وارد کنید.")
    pieces = Piece.objects.select_for_update().filter(pk__in=piece_ids)
    if any(not piece.available or piece.location_id != location.id or piece.group_id for piece in pieces):
        raise ValidationError("همهٔ قطعه‌ها باید در همین محل، موجود و بدون گروه باشند.")
    group = DisplayGroup.objects.create()
    pieces.update(group=group)
    return group


@transaction.atomic
def detach_piece(piece_id):
    lock_inventory()
    piece = Piece.objects.select_for_update().get(pk=piece_id)
    if not piece.group_id:
        return
    group_id = piece.group_id
    piece.group = None
    piece.save(update_fields=["group"])
    close_small_group(group_id)


@transaction.atomic
def move_piece(piece_id, destination, mode, actor, reason="", stocktake=None):
    lock_inventory()
    piece = Piece.objects.select_for_update().get(pk=piece_id)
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
def confirm_sale(data, actor, ledger_extras=None):
    from accounting.access import allowed
    from accounting.services import post_checkout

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
    post_checkout(receipt, actor, ledger_extras or {})
    return receipt


@transaction.atomic
def reverse_receipt(receipt_id, location, reason, actor):
    from accounting.access import audit, is_owner, owner_id
    from accounting.services import correct, lock_ledger

    lock_inventory()
    if not (is_owner(actor) if owner_id() else manager(actor)) or not reason:
        raise ValidationError("برگشت فروش به مدیر و دلیل نیاز دارد.")
    receipt = Receipt.objects.get(pk=receipt_id)
    if receipt.reversed_at:
        return receipt
    lock_ledger()
    now = timezone.now()
    if hasattr(receipt, "ledger_trade"):
        correct(actor, receipt.ledger_trade, receipt.request_key, now, reason, returning=True)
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
    target = resolve_code(label)
    if target and target.piece_id:
        label, piece = target.piece.code, target.piece
    else:
        piece = None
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


@transaction.atomic
def update_customer(customer_id, data):
    lock_inventory()
    if data["national_id"] and Customer.objects.filter(national_id=data["national_id"]).exclude(pk=customer_id).exists():
        raise ValidationError("این کد ملی به مشتری دیگری تعلق دارد.")
    Customer.objects.filter(pk=customer_id).update(**{**data, "national_id": data["national_id"] or None})
