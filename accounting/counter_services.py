"""Validate counter terms, calculate with Decimal, and post stock and ledger facts together."""
from copy import copy
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone

from shop import services as stock
from shop.inventory_audit import log_actor
from shop.models import Code, Customer, Movement, Piece, Receipt, ReceiptReturn, SaleLine, percent_fee_weight
from shop.presentation import jalali_birthday, key, manager

from .access import actor_name, allowed, is_owner, owner_id
from .debts import grams_at
from .debt_models import DebtAllocation
from .documents import Document, DocumentLine, DocumentReversal, DocumentRevision, PanelEvent, PanelStatus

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


def customer_for(data, *, create=False, previous=None):
    national_id = data.get("national_id") or None
    mobile = data["mobile"]
    if not mobile and data["direction"] == SALE and not any((
        data["full_name"], national_id, data["birthday"], data.get("debt_amount"),
    )):
        return Customer(full_name="فروش بدون مشخصات", mobile_key="")
    if not mobile or not data["full_name"]:
        raise ValidationError("نام و موبایل مشتری را وارد کنید.")
    birthday = jalali_birthday(data["birthday"])
    if previous and previous.customer_id and previous.customer.deleted_at:
        raise ValidationError("پروندهٔ مشتری این سند حذف شده است.")
    if previous and (mobile, data["full_name"], national_id, birthday) == (
        previous.customer_mobile, previous.customer_name, previous.customer_national_id or None,
        jalali_birthday(previous.customer_birthday),
    ):
        snapshot = copy(previous.customer)
        snapshot.mobile_key, snapshot.full_name = previous.customer_mobile, previous.customer_name
        snapshot.national_id, snapshot.birthday = national_id, previous.customer_birthday
        return snapshot
    customer = Customer.objects.filter(mobile_key=mobile).first()
    national = Customer.objects.filter(national_id=national_id).first() if national_id else None
    if national and national != customer:
        raise ValidationError("این کد ملی با شمارهٔ همراه شخص دیگری ثبت شده است. پروندهٔ مشتری را بررسی کنید.")
    if customer:
        if customer.archived_at and not (previous and previous.customer_id == customer.pk):
            raise ValidationError("این مشتری بایگانی شده است. ابتدا او را از باشگاه مشتریان بازیابی کنید.")
        if (customer.full_name != data["full_name"]
                or (customer.national_id and national_id and customer.national_id != national_id)
                or (customer.birthday and birthday and jalali_birthday(customer.birthday) != birthday)):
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
    debt_amount: Decimal

    @property
    def grams(self):
        return self.profit / self.rate

    @property
    def sold_grams(self):
        return self.amount / self.rate

    @property
    def received_amount(self):
        return self.amount - self.debt_amount

    @property
    def debt_grams(self):
        return grams_at(self.debt_amount, self.rate)


def sale_lines(rows, rate, *, lock, previous=None):
    aliases = Code.objects.in_bulk({key(row["code"]) for row in rows})
    pieces = Piece.objects.select_related("category", "location")
    if lock:
        pieces = pieces.select_for_update(of=("self",))
    pieces = pieces.in_bulk({record.piece_id for record in aliases.values() if record.piece_id})
    seen = set()
    for row in rows:
        record = aliases.get(key(row["code"]))
        piece = pieces.get(record.piece_id) if record else None
        retained = previous.get(piece.pk) if previous and piece else None
        if not piece or (not piece.available and not retained) or (retained and piece.available):
            raise ValidationError(f"قطعهٔ «{row['code']}» دیگر برای فروش موجود نیست.")
        kind = retained.kind if retained else piece.kind
        if row.get("kind") and row["kind"] != kind:
            raise ValidationError(f"نوع ردیف با قطعهٔ «{piece.code}» مطابقت ندارد. قطعه را در ردیف نوع درست انتخاب کنید.")
        if piece.pk in seen:
            raise ValidationError(f"قطعهٔ {piece.code} دو بار انتخاب شده است.")
        seen.add(piece.pk)
        source = retained or piece
        weight, method, fee = source.net_weight, source.fee_method, source.fee_amount
        coin = kind == Piece.Kind.COIN
        if weight is None or weight <= 0 or method not in Piece.Fee.values or fee is None or fee < 0 or (
            coin and method != Piece.Fee.FIXED
        ):
            raise ValidationError(f"وزن و اجرت خرید قطعهٔ {piece.code} را در موجودی کامل کنید.")
        basis, fixed = weight, ZERO
        if method == Piece.Fee.PERCENT:
            basis = percent_fee_weight(weight, fee)
        elif method == Piece.Fee.PER_GRAM:
            fixed = weight * fee
        elif method == Piece.Fee.FIXED:
            fixed = fee
        if "sale_price" in row:
            amount = row["sale_price"]
            if amount is None or amount <= ZERO:
                raise ValidationError(f"قیمت فروش قطعهٔ {piece.code} را وارد کنید.")
            # Keep the original precision when editing a historical price displayed in whole tomans.
            if retained and amount == whole(retained.amount):
                amount = retained.amount
            entered = weight if coin else (amount / rate).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
            if entered >= 10 ** 7:
                raise ValidationError(f"وزن معادل قیمت فروش قطعهٔ {piece.code} از محدودهٔ قابل ثبت بیشتر است.")
            coin_adjustment = whole(amount - weight * rate) if coin else ZERO
        else:
            # Previously reviewed drafts still have the original signed terms.
            entered = weight if coin else row["entered_weight"]
            coin_adjustment = row["coin_adjustment"] if coin else ZERO
            if entered is None or (coin and coin_adjustment is None):
                raise ValidationError(f"وزن فروش طلا یا اجرت فروش سکهٔ {piece.code} را وارد کنید.")
            amount = entered * rate + coin_adjustment
        yield Line(
            piece, retained.code if retained else piece.code, retained.piece_name if retained else piece.name,
            kind, source.used, retained.category_name if retained else piece.category.name,
            retained.location_name if retained else piece.location.name if piece.location else "",
            retained.location_code if retained else piece.location.code if piece.location else "",
            weight, entered, basis, method, fee, fixed, coin_adjustment, amount,
            amount - basis * rate - fixed,
        )


def purchase_lines(rows, rate):
    for row in rows:
        coin = row["kind"] == Piece.Kind.COIN
        weight = row["net_weight"]
        if coin:
            entered = weight
            amount = weight * rate - row["coin_adjustment"]
        elif row.get("purchase_price"):
            amount = row["purchase_price"]
            entered = (amount / rate).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
            if not ZERO < entered < 10**7:
                raise ValidationError("وزن توافقی خارج از محدوده است.")
        else:  # Existing reviewed drafts used agreed weight.
            entered = row["entered_weight"]
            amount = entered * rate
        profit = weight * rate - amount
        if amount < ZERO:
            raise ValidationError("سود دریافتی سکه نمی‌تواند بیشتر از ارزش سکه باشد.")
        category, location = row["category"], row["location"]
        used = row["used"] if row.get("details") else True
        method = row.get("fee_method") or (Piece.Fee.FIXED if coin else Piece.Fee.PERCENT)
        yield Line(
            None, "", row["name"] or (category.name if category else ("سکه" if coin else "طلای کارکرده")),
            row["kind"], used, category.name if category else "", location.name if location else "",
            location.code if location else "", weight, entered, weight,
            method, row.get("fee_amount") or ZERO, ZERO, profit if coin else ZERO, amount, profit,
        )


def quote(data, *, lock=False, previous=None):
    with localcontext() as context:
        context.prec = 60
        rate = data["gram_rate"]
        sale = data["direction"] == SALE
        retained = {line.piece_id: line for line in previous.lines.all()} if previous and sale else None
        lines = list(sale_lines(data["rows"], rate, lock=lock, previous=retained)
                     if sale else purchase_lines(data["rows"], rate))
        subtotal = sum((line.amount for line in lines), ZERO)
        adjustment = data["adjustment"]
        amount = subtotal - adjustment if sale else subtotal + adjustment
        profit = sum((line.initial_profit for line in lines), ZERO) - adjustment
        if amount < 0:
            raise ValidationError("تخفیف نمی‌تواند از جمع فروش بیشتر باشد.")
        if whole(amount) >= 10 ** 24:
            raise ValidationError("مبلغ از محدودهٔ قابل ثبت بیشتر است.")
        debt = (data.get("debt_amount") or ZERO) if sale else ZERO
        if not ZERO <= debt <= whole(amount):
            raise ValidationError("بدهی مشتری نمی‌تواند از مبلغ نهایی فروش بیشتر باشد.")
        if debt and debt == whole(amount) and data["panel"] == PanelStatus.DONE:
            raise ValidationError("برای فروش کاملاً نسیه، وضعیت پنل را «فعلاً نتوانستم بخرم» یا «وارد پنل خرید نمی‌کنم» انتخاب کنید.")
        customer = customer_for(data, previous=previous)
        if not customer.mobile_key and (not lines or not all(
            line.kind == Piece.Kind.COIN and "پارسیان" in (line.piece.name + " " + line.piece.category.name).replace("ي", "ی")
            for line in lines
        )):
            raise ValidationError("فقط فروش نقدی سکه پارسیان بدون مشخصات مشتری مجاز است.")
        if debt and customer.archived_at:
            raise ValidationError("برای ثبت بدهی، ابتدا مشتری را از بایگانی بازیابی کنید.")
        return Quote(lines, subtotal, whole(amount), profit, rate, customer, debt)


def panel_profit(amount, lines, direction, rate):
    with localcontext() as context:
        context.prec = 60
        if direction == SALE:
            return amount - sum((row.basis_weight * rate + row.fixed_cost for row in lines), ZERO)
        return sum((row.net_weight for row in lines), ZERO) * rate - amount


def latest_panel(document):
    return document.panel_events.select_related("execution").first()


def needs_match(document, event):
    if event.status == PanelStatus.MATCH:
        return True
    reversal = getattr(document, "reversal", None)
    return bool(reversal and reversal.panel_for_reconciliation_id and event.created_at <= reversal.created_at)


@dataclass
class Revision:
    previous: Document
    panel: PanelEvent
    status: str
    rate: Decimal | None
    execution: PanelEvent | None
    kept: dict
    removed: dict
    restock: dict
    debt_origin_id: int | None


def dependent_sale(piece):
    return (Document.active().filter(direction=SALE, lines__piece=piece).first()
            or piece.sale_lines.filter(receipt__counter_document__isnull=True, receipt__return_event__isnull=True)
            .select_related("receipt").first())


def stock_dependency(piece):
    sale = dependent_sale(piece)
    if isinstance(sale, Document):
        return ValidationError(f"قطعهٔ {piece.code} در سند فروش وابستهٔ {sale.code} فروخته شده است.",
                               params={"document": sale.pk})
    if sale:
        return ValidationError(f"قطعهٔ {piece.code} در یک رسید بایگانی فروخته شده است.", params={"receipt": sale.receipt_id})
    return ValidationError(f"قطعهٔ {piece.code} در موجودی فعال نیست.")


def return_destination(line, selected=None):
    if selected:
        stock.validate_destination(selected)
        return selected
    record = Code.objects.filter(pk=key(line.location_code), location__deleted_at__isnull=True).select_related("location").first()
    if not record or not record.location:
        raise ValidationError(f"برای قطعهٔ {line.code} محل بازگشت فعال انتخاب کنید.")
    stock.validate_destination(record.location)
    return record.location


def revision_quote(previous, data, *, lock=False):
    if previous.direction != data["direction"] or hasattr(previous, "reversal") or hasattr(previous, "supersession"):
        raise ValidationError("این نسخه فعال نیست. سند جاری را باز کنید.")
    if not data.get("reason", "").strip():
        raise ValidationError("دلیل اصلاح را وارد کنید.")
    priced = quote(data, lock=lock, previous=previous)
    current = latest_panel(previous)
    execution = current.execution or (current if current.status == PanelStatus.DONE else None)
    status = data["panel"]
    rate = data.get("panel_rate")
    same_debt = previous.debt_amount and (
        priced.debt_amount, priced.rate, priced.customer.pk
    ) == (previous.debt_amount, previous.gram_rate, previous.customer_id)
    if previous.debt_amount and not same_debt and DebtAllocation.objects.filter(document_id=previous.debt_lot_id).exists():
        raise ValidationError("روی این بدهی تسویه ثبت شده است و تغییر مبلغ، نرخ یا مشتریِ بدهی امکان‌پذیر نیست.")
    debt_origin_id = previous.debt_lot_id if same_debt else None
    changed_panel_basis = (previous.amount, previous.received_amount) != (priced.amount, priced.received_amount)
    if current.status == PanelStatus.MATCH or (execution and changed_panel_basis):
        status, rate = PanelStatus.MATCH, None
    elif execution:
        status, rate = PanelStatus.DONE, execution.rate
    elif status != PanelStatus.DONE:
        rate = None
    elif not rate:
        raise ValidationError("نرخ واقعی اجرای پنل را وارد کنید.")

    before = {line.pk: line for line in previous.lines.select_related("piece")}
    by_piece = {line.piece_id: line for line in before.values() if line.piece_id}
    kept, restock = {}, {}
    if previous.direction == SALE:
        kept = {index: by_piece[line.piece.pk] for index, line in enumerate(priced.lines) if line.piece.pk in by_piece}
        removed = {line.piece_id: line for line in by_piece.values() if line not in kept.values()}
        for piece_id, line in removed.items():
            if line.piece.available or line.piece.deleted_at:
                raise ValidationError(f"وضعیت فعلی قطعهٔ {line.code} با سند فروش مطابقت ندارد.")
            restock[piece_id] = return_destination(line, data.get("return_location"))
    else:
        seen = set()
        for index, (row, line) in enumerate(zip(data["rows"], priced.lines, strict=True)):
            previous_line = row.get("previous_line")
            source = before.get(previous_line)
            if previous_line and (not source or previous_line in seen):
                raise ValidationError("ردیف پیشین سند معتبر نیست.")
            seen.add(previous_line)
            source_location = Code.objects.filter(pk=key(source.location_code)).values_list(
                "location_id", flat=True,
            ).first() if source and source.location_code else None
            same_location = not row["location"] or row["location"].pk == source_location
            if source and source.piece_id and row["intake"] and same_location and (
                source.kind, source.piece_name, source.net_weight, source.piece.category_id
            ) == (line.kind, line.piece_name, line.net_weight, row["category"].pk):
                if row.get("details") and (row.get("staged") or row.get("photo") or (
                    line.used, row.get("non_gold_weight"), line.fee_method, line.fee_amount
                ) != (source.piece.used, source.piece.non_gold_weight, source.piece.fee_method, source.piece.fee_amount)):
                    raise ValidationError("عکس و مشخصات قطعهٔ ثبت‌شده را از صفحهٔ موجودی ویرایش کنید.")
                line.piece, line.code = source.piece, source.code
                line.location_code, line.location_name = source.location_code, source.location_name
                line.category_name = source.category_name
                kept[index] = source
            elif row["intake"] and not row["location"]:
                raise ValidationError("محل ورود قطعهٔ تازه را انتخاب کنید.")
        removed = {line.piece_id: line for line in by_piece.values() if line not in kept.values()}
        for line in removed.values():
            if not line.piece.available and not line.piece.deleted_at:
                raise stock_dependency(line.piece)
    return priced, Revision(previous, current, status, rate, execution, kept, removed, restock, debt_origin_id)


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
def post(data, actor, *, verify_review, previous_id=None, attachment=None):
    if not (can_reverse(actor) if previous_id else can_post(actor, data["direction"])):
        raise PermissionDenied
    stock.lock_inventory()
    if existing := matching_request(data["request_key"], actor):
        return existing
    if previous_id:
        previous = lock_document(previous_id)
        priced, revision = revision_quote(previous, data, lock=True)
        verify_review(priced, revision)
    else:
        priced, revision = quote(data, lock=True), None
        verify_review(priced)
    customer = customer_for(data, create=True, previous=revision.previous if revision else None)
    sale = data["direction"] == SALE
    log_actor(actor, "correction" if revision else "sale" if sale else "purchase")
    seller_name = actor_name(actor)
    receipt = None
    if sale:
        estimate = whole(priced.subtotal)
        receipt = Receipt.objects.create(
            request_key=data["request_key"], customer_id=customer.pk, buyer_name=customer.full_name,
            buyer_national_id=customer.national_id or "", seller=actor, seller_name=seller_name,
            purchased_at=data["traded_at"], gram_rate=priced.rate, estimate=estimate,
            final_amount=priced.amount, difference=priced.amount - estimate,
        )
    document = Document.objects.create(
        request_key=data["request_key"], direction=data["direction"], customer_id=customer.pk,
        customer_name=customer.full_name, customer_mobile=customer.mobile_key,
        customer_national_id=customer.national_id or "", customer_birthday=customer.birthday,
        actor=actor, actor_name=seller_name, traded_at=data["traded_at"], description=data["description"],
        gram_rate=priced.rate, adjustment=data["adjustment"], subtotal=priced.subtotal, amount=priced.amount,
        debt_amount=priced.debt_amount, debt_grams=priced.debt_grams,
        debt_origin_id=revision.debt_origin_id if revision else None,
        initial_profit=priced.profit, initial_panel=revision.status if revision else data["panel"], receipt=receipt,
    )
    if revision:
        DocumentRevision.objects.create(
            document=document, previous=previous, root_id=previous.revision.root_id if hasattr(previous, "revision") else previous.pk,
            reason=data["reason"],
        )
        change_stock(revision.removed, revision.restock, actor, previous, data["reason"])
    original_receipt_lines = (
        {line.piece_id: line for line in previous.receipt.lines.all()} if revision and sale else {}
    )
    groups = set()
    for index, (row, line) in enumerate(zip(data["rows"], priced.lines, strict=True)):
        retained = revision and index in revision.kept
        if sale:
            piece = line.piece
            previous_location_id = original_receipt_lines[piece.pk].previous_location_id if retained else piece.location_id
            SaleLine.objects.create(
                receipt=receipt, piece=piece, code=line.code, piece_name=line.piece_name,
                net_weight=line.net_weight, fee_method=line.fee_method, fee_amount=line.fee_amount,
                gram_rate=priced.rate, estimate=whole(line.amount), previous_location_id=previous_location_id,
                previous_location_code=line.location_code, previous_location_name=line.location_name,
                seller_name=seller_name,
            )
            if not retained:
                previous_location = piece.location
                if piece.group_id:
                    groups.add(piece.group_id)
                piece.available, piece.location, piece.group = False, None, None
                piece.save(update_fields=["available", "location", "group"])
                stock.record_movement(piece, Movement.Kind.SALE, actor, source=previous_location, receipt=receipt)
        elif row["intake"] and not retained:
            piece = stock.intake(Piece(
                category=row["category"], location=row["location"], name=line.piece_name,
                kind=line.kind, net_weight=line.net_weight, photo=row.get("photo") or "",
                used=line.used,
                non_gold_weight=row.get("non_gold_weight"),
                fee_method=line.fee_method, fee_amount=line.fee_amount,
            ), actor)
            line.piece, line.code = piece, piece.code
        DocumentLine.objects.create(document=document, piece=line.piece, **line.snapshot())
    for group_id in sorted(groups):
        stock.close_small_group(group_id)
    if revision:
        status, rate, execution = revision.status, revision.rate, revision.execution
        profit = panel_profit(document.amount, priced.lines, document.direction, rate) if rate else priced.profit
    else:
        status, execution, profit = data["panel"], None, priced.profit
        rate = priced.rate if status == PanelStatus.DONE else None
    PanelEvent.objects.create(document=document, initial=True, status=status, actor=actor,
                              rate=rate, profit=profit, execution=execution)
    if attachment:
        from .models import TransactionAttachment
        TransactionAttachment.objects.create(document=document, actor=actor, **attachment)
    return document


@transaction.atomic
def resolve(document_id, actor, status, rate, *, reference="", note=""):
    document = lock_document(document_id)
    current = latest_panel(document)
    reversed_doc = hasattr(document, "reversal")
    matching = needs_match(document, current)
    if not (can_reverse(actor) if matching or reversed_doc else can_post(actor, document.direction)):
        raise PermissionDenied
    if hasattr(document, "supersession"):
        raise ValidationError("این نسخه جایگزین شده است.")
    if not matching and current.status != PanelStatus.PENDING:
        if not current.initial and (current.status, current.rate, current.reference, current.note) == (
            status, rate, reference, note
        ):
            return current
        raise ValidationError("این سند در انتظار تعیین تکلیف نیست.")
    if reversed_doc and (not matching or status != PanelStatus.SKIPPED):
        raise ValidationError("تطبیق ابطال را با نتیجه و مرجع ثبت کنید.")
    if matching and (not reference.strip() or not note.strip()):
        raise ValidationError("مرجع و نتیجهٔ تطبیق را وارد کنید.")
    profit = document.initial_profit
    if status == PanelStatus.DONE and rate and rate > 0:
        if document.debt_amount and not document.received_amount:
            raise ValidationError("در زمان فروش وجهی دریافت نشده است. وضعیت پنل را بدون خرید ثبت کنید.")
        profit = panel_profit(document.amount, document.lines.all(), document.direction, rate)
    elif status != PanelStatus.SKIPPED or rate is not None:
        raise ValidationError("وضعیت و نرخ اجرای پنل را بررسی کنید.")
    return PanelEvent.objects.create(document=document, status=status, actor=actor, rate=rate, profit=profit,
                                     reference=reference, note=note)


def change_stock(removed, restock, actor, document, reason):
    groups = set()
    for piece_id, line in removed.items():
        piece = line.piece
        if piece_id in restock:
            location = restock[piece_id]
            piece.available, piece.location = True, location
            piece.save(update_fields=["available", "location"])
            stock.record_movement(piece, Movement.Kind.REVERSAL, actor, destination=location,
                                  receipt=document.receipt, reason=reason)
        elif not piece.deleted_at:
            previous = piece.location
            if piece.group_id:
                groups.add(piece.group_id)
            piece.deleted_at, piece.location, piece.group = timezone.now(), None, None
            piece.save(update_fields=["deleted_at", "location", "group"])
            stock.record_movement(piece, Movement.Kind.REMOVAL, actor, source=previous, reason=reason)
    for group_id in sorted(groups):
        stock.close_small_group(group_id)


@transaction.atomic
def reverse_document(document_id, actor, *, reason, location=None):
    if not can_reverse(actor):
        raise PermissionDenied
    stock.lock_inventory()
    document = lock_document(document_id)
    if hasattr(document, "reversal"):
        return document.reversal
    if hasattr(document, "supersession"):
        raise ValidationError("این نسخه جایگزین شده است. نسخهٔ فعال را باز کنید.")
    if not reason.strip():
        raise ValidationError("دلیل برگشت را وارد کنید.")
    sale = document.direction == SALE
    if document.debt_amount and DebtAllocation.objects.filter(document_id=document.debt_lot_id).exists():
        raise ValidationError("این سند دارای تسویهٔ بدهی ثبت‌شده است و امکان ابطال آن وجود ندارد.")
    removed = {line.piece_id: line for line in document.lines.exclude(piece=None).select_related("piece")}
    restock = {}
    for piece_id, line in removed.items():
        if sale:
            if line.piece.available or line.piece.deleted_at:
                raise ValidationError("وضعیت فعلی قطعه‌ها با سند فروش مطابقت ندارد.")
            restock[piece_id] = return_destination(line, location)
        elif not line.piece.available and not line.piece.deleted_at:
            raise stock_dependency(line.piece)
    log_actor(actor, "return" if sale else "purchase_return")
    current = latest_panel(document)
    event = current.execution or (current if current.status == PanelStatus.DONE else None)
    reversal = DocumentReversal.objects.create(
        document=document, actor=actor, reason=reason, restock_location=location, panel_for_reconciliation=event,
    )
    if sale:
        ReceiptReturn.objects.create(
            receipt=document.receipt, event_at=timezone.now(), actor=actor, reason=reason,
            location=location or next(iter(restock.values()), None),
        )
    change_stock(removed, restock, actor, document, reason)
    return reversal
