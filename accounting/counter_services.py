"""Validate counter terms, calculate with Decimal, and post stock and ledger facts together."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone

from shop import services as stock
from shop.inventory_audit import log_actor
from shop.models import Code, Customer, Movement, Piece, Receipt, ReceiptReturn, SaleLine
from shop.presentation import key, manager

from .access import actor_name, allowed, is_owner, owner_id
from .documents import Document, DocumentLine, DocumentReversal, PanelEvent, PanelStatus

ZERO = Decimal(0)
SALE = Document.Direction.SALE


def can_view(actor):
    return allowed(actor, "read_ledger") or (owner_id() is None and manager(actor))


def can_post(actor, direction):
    if not (manager(actor) or is_owner(actor)):
        return False
    if not allowed(actor, "read_customers", legacy=True):
        return False
    if direction != SALE and not can_view(actor):
        return False
    permission = "use_checkout" if direction == SALE else "post_trade"
    return allowed(actor, permission, legacy=True) or (
        direction == SALE and allowed(actor, "post_trade")
    )


def can_reverse(actor):
    return is_owner(actor) if owner_id() else manager(actor)


def whole(value):
    return value.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def customer_for(data, *, create=False):
    national_id = data["national_id"] or None
    mobile = data["mobile"]
    customer = Customer.objects.filter(mobile_key=mobile).first()
    national = Customer.objects.filter(national_id=national_id).first() if national_id else None
    if national and national != customer:
        raise ValidationError("این کد ملی با شمارهٔ همراه شخص دیگری ثبت شده است. پروندهٔ مشتری را بررسی کنید.")
    if customer:
        if (customer.full_name != data["full_name"]
                or (customer.national_id and national_id and customer.national_id != national_id)
                or (customer.birthday and data["birthday"] and customer.birthday != data["birthday"])):
            raise ValidationError("مشخصات با پروندهٔ شمارهٔ همراه مطابقت ندارد. اطلاعات را از پرونده بررسی کنید.")
        return customer
    details = dict(full_name=data["full_name"], mobile=mobile, mobile_key=mobile,
                   national_id=national_id, birthday=data["birthday"])
    return Customer.objects.create(**details) if create else Customer(**details)


@dataclass
class Line:
    piece: Piece | None
    code: str
    piece_name: str
    kind: str
    used: bool
    category_name: str
    location_name: str
    location_code: str
    net_weight: Decimal
    entered_weight: Decimal
    basis_weight: Decimal
    fee_method: str
    fee_amount: Decimal
    fixed_cost: Decimal
    coin_adjustment: Decimal
    amount: Decimal
    initial_profit: Decimal

    def snapshot(self):
        return {name: value for name, value in vars(self).items() if name != "piece"}

    def purchase_weight_at(self, rate, direction):
        if direction != SALE:
            return self.entered_weight
        return self.net_weight if self.kind == Piece.Kind.COIN else self.basis_weight + self.fixed_cost / rate


@dataclass
class Quote:
    lines: list[Line]
    subtotal: Decimal
    amount: Decimal
    profit: Decimal
    rate: Decimal
    customer: Customer

    @property
    def grams(self):
        return self.profit / self.rate


def sale_lines(rows, rate, *, lock):
    aliases = Code.objects.in_bulk({key(row["code"]) for row in rows})
    pieces = Piece.objects.select_related("category", "location")
    if lock:
        pieces = pieces.select_for_update(of=("self",))
    pieces = pieces.in_bulk({record.piece_id for record in aliases.values() if record.piece_id})
    seen = set()
    for row in rows:
        record = aliases.get(key(row["code"]))
        piece = pieces.get(record.piece_id) if record else None
        if not piece or not piece.available:
            raise ValidationError(f"قطعهٔ «{row['code']}» دیگر برای فروش موجود نیست.")
        if piece.pk in seen:
            raise ValidationError(f"قطعهٔ {piece.code} دو بار انتخاب شده است.")
        seen.add(piece.pk)
        weight, method, fee = piece.net_weight, piece.fee_method, piece.fee_amount
        coin = piece.kind == Piece.Kind.COIN
        if weight is None or weight <= 0 or method not in Piece.Fee.values or fee is None or fee < 0 or (
            coin and method != Piece.Fee.FIXED
        ):
            raise ValidationError(f"وزن و اجرت خرید قطعهٔ {piece.code} را در موجودی کامل کنید.")
        basis, fixed = weight, ZERO
        if method == Piece.Fee.PERCENT:
            basis = weight * (1 + fee / 100)
        elif method == Piece.Fee.PER_GRAM:
            fixed = weight * fee
        elif method == Piece.Fee.FIXED:
            fixed = fee
        entered = weight if coin else row["entered_weight"]
        coin_adjustment = row["coin_adjustment"] if coin else ZERO
        if entered is None or (coin and coin_adjustment is None):
            raise ValidationError(f"وزن فروش طلا یا اجرت فروش سکهٔ {piece.code} را وارد کنید.")
        amount = entered * rate + coin_adjustment
        yield Line(
            piece, piece.code, piece.name, piece.kind, piece.used, piece.category.name,
            piece.location.name if piece.location else "", piece.location.code if piece.location else "",
            weight, entered, basis, method, fee, fixed, coin_adjustment, amount,
            amount - basis * rate - fixed,
        )


def purchase_lines(rows, rate):
    for row in rows:
        coin = row["kind"] == Piece.Kind.COIN
        weight = row["net_weight"]
        entered = weight if coin else row["entered_weight"]
        profit = row["coin_adjustment"] if coin else (weight - entered) * rate
        amount = weight * rate - profit
        if amount < ZERO:
            raise ValidationError("سود دریافتی سکه نمی‌تواند بیشتر از ارزش سکه باشد.")
        category, location = row["category"], row["location"]
        yield Line(
            None, "", row["name"] or (category.name if category else ("سکه" if coin else "طلای کارکرده")),
            row["kind"], True, category.name if category else "", location.name if location else "",
            location.code if location else "", weight, entered, weight,
            Piece.Fee.FIXED if coin else Piece.Fee.PERCENT, ZERO, ZERO, profit if coin else ZERO, amount, profit,
        )


def quote(data, *, lock=False):
    with localcontext() as context:
        context.prec = 60
        rate = data["gram_rate"]
        sale = data["direction"] == SALE
        lines = list(sale_lines(data["rows"], rate, lock=lock) if sale else purchase_lines(data["rows"], rate))
        subtotal = sum((line.amount for line in lines), ZERO)
        adjustment = data["adjustment"]
        amount = subtotal - adjustment if sale else subtotal + adjustment
        profit = sum((line.initial_profit for line in lines), ZERO) - adjustment
        if amount < 0:
            raise ValidationError("تخفیف نمی‌تواند از جمع فروش بیشتر باشد.")
        if whole(amount) >= 10 ** 24:
            raise ValidationError("مبلغ از محدودهٔ قابل ثبت بیشتر است.")
        return Quote(lines, subtotal, whole(amount), profit, rate, customer_for(data))


def lock_document(document_id):
    # The web role cannot UPDATE posted rows, as SELECT FOR UPDATE would require.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, hashint8(%s::bigint))", [183680, document_id])
    return Document.objects.get(pk=document_id)


def matching_request(request_key, actor):
    existing = Document.objects.filter(request_key=request_key).first()
    if existing and existing.actor_id != actor.pk:
        raise ValidationError("شناسهٔ درخواست معتبر نیست.")
    return existing


@transaction.atomic
def post(data, actor, *, verify_review):
    if not can_post(actor, data["direction"]):
        raise PermissionDenied
    stock.lock_inventory()
    if existing := matching_request(data["request_key"], actor):
        return existing
    priced = quote(data, lock=True)
    verify_review(priced)
    customer = customer_for(data, create=True)
    sale = data["direction"] == SALE
    log_actor(actor, "sale" if sale else "purchase")
    seller_name = actor_name(actor)
    receipt = None
    if sale:
        estimate = whole(priced.subtotal)
        receipt = Receipt.objects.create(
            request_key=data["request_key"], customer=customer, buyer_name=customer.full_name,
            buyer_national_id=customer.national_id or "", seller=actor, seller_name=seller_name,
            purchased_at=data["traded_at"], gram_rate=priced.rate, estimate=estimate,
            final_amount=priced.amount, difference=priced.amount - estimate,
        )
    document = Document.objects.create(
        request_key=data["request_key"], direction=data["direction"], customer=customer,
        customer_name=customer.full_name, customer_mobile=customer.mobile_key,
        customer_national_id=customer.national_id or "", customer_birthday=customer.birthday,
        actor=actor, actor_name=seller_name, traded_at=data["traded_at"], description=data["description"],
        gram_rate=priced.rate, adjustment=data["adjustment"], subtotal=priced.subtotal, amount=priced.amount,
        initial_profit=priced.profit, initial_panel=data["panel"], receipt=receipt,
    )
    groups = set()
    for row, line in zip(data["rows"], priced.lines, strict=True):
        if sale:
            piece = line.piece
            SaleLine.objects.create(
                receipt=receipt, piece=piece, code=line.code, piece_name=line.piece_name,
                net_weight=line.net_weight, fee_method=line.fee_method, fee_amount=line.fee_amount,
                gram_rate=priced.rate, estimate=whole(line.amount), previous_location=piece.location,
                previous_location_code=line.location_code, previous_location_name=line.location_name,
                seller_name=seller_name,
            )
            previous = piece.location
            if piece.group_id:
                groups.add(piece.group_id)
            piece.available, piece.location, piece.group = False, None, None
            piece.save(update_fields=["available", "location", "group"])
            stock.record_movement(piece, Movement.Kind.SALE, actor, source=previous, receipt=receipt)
        elif row["intake"]:
            piece = stock.intake(Piece(
                category=row["category"], location=row["location"], name=line.piece_name,
                kind=line.kind, used=True, net_weight=line.net_weight, fee_method=line.fee_method, fee_amount=ZERO,
            ), actor)
            line.piece, line.code = piece, piece.code
        DocumentLine.objects.create(document=document, piece=line.piece, **line.snapshot())
    for group_id in sorted(groups):
        stock.close_small_group(group_id)
    PanelEvent.objects.create(
        document=document, initial=True, status=data["panel"], actor=actor,
        rate=priced.rate if data["panel"] == PanelStatus.DONE else None, profit=priced.profit,
    )
    return document


@transaction.atomic
def resolve(document_id, actor, status, rate):
    document = lock_document(document_id)
    if not can_post(actor, document.direction):
        raise PermissionDenied
    if document.initial_panel != PanelStatus.PENDING or hasattr(document, "reversal"):
        raise ValidationError("این سند در انتظار تعیین تکلیف نیست.")
    previous = document.panel_events.filter(initial=False).first()
    if previous:
        if previous.status == status and previous.rate == rate:
            return previous
        raise ValidationError("تعیین تکلیف این سند قبلاً ثبت شده است.")
    profit = document.initial_profit
    if status == PanelStatus.DONE and rate and rate > 0:
        with localcontext() as context:
            context.prec = 60
            if document.direction == SALE:
                profit = document.amount - sum((row.basis_weight * rate + row.fixed_cost for row in document.lines.all()), ZERO)
            else:
                profit = sum((row.net_weight for row in document.lines.all()), ZERO) * rate - document.amount
    elif status != PanelStatus.SKIPPED or rate is not None:
        raise ValidationError("وضعیت و نرخ اجرای پنل را بررسی کنید.")
    return PanelEvent.objects.create(document=document, status=status, actor=actor, rate=rate, profit=profit)


@transaction.atomic
def reverse_document(document_id, actor, *, reason, location=None):
    if not can_reverse(actor):
        raise PermissionDenied
    stock.lock_inventory()
    document = lock_document(document_id)
    if hasattr(document, "reversal"):
        return document.reversal
    if not reason.strip():
        raise ValidationError("دلیل برگشت را وارد کنید.")
    sale = document.direction == SALE
    if sale:
        if not location:
            raise ValidationError("محل بازگشت را انتخاب کنید.")
        stock.validate_destination(location)
    else:
        location = None
    ids = list(document.lines.exclude(piece=None).values_list("piece_id", flat=True))
    pieces = Piece.all_objects.select_for_update().in_bulk(ids)
    if any(not pieces[pk].available for pk in ids) and not sale:
        raise ValidationError("ابتدا سند فروش وابستهٔ قطعه‌های فروخته‌شده را معکوس کنید.")
    if sale and any(pieces[pk].available or pieces[pk].deleted_at for pk in ids):
        raise ValidationError("وضعیت فعلی قطعه‌ها با سند فروش مطابقت ندارد.")
    log_actor(actor, "return" if sale else "purchase_return")
    event = document.panel_events.filter(status=PanelStatus.DONE).first()
    reversal = DocumentReversal.objects.create(
        document=document, actor=actor, reason=reason, restock_location=location, panel_for_reconciliation=event,
    )
    if sale:
        ReceiptReturn.objects.create(
            receipt=document.receipt, event_at=timezone.now(), actor=actor, reason=reason, location=location,
        )
    groups = set()
    for piece in pieces.values():
        previous = piece.location
        if sale:
            piece.available, piece.location = True, location
            piece.save(update_fields=["available", "location"])
            stock.record_movement(piece, Movement.Kind.REVERSAL, actor, destination=location,
                                  receipt=document.receipt, reason=reason)
        elif not piece.deleted_at:
            if piece.group_id:
                groups.add(piece.group_id)
            piece.deleted_at, piece.location, piece.group = timezone.now(), None, None
            piece.save(update_fields=["deleted_at", "location", "group"])
            stock.record_movement(piece, Movement.Kind.REMOVAL, actor, source=previous, reason=reason)
    for group_id in sorted(groups):
        stock.close_small_group(group_id)
    return reversal
