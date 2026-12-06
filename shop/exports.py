import tempfile
from shutil import copyfileobj
from zipfile import ZipFile

from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from accounting.access import require

from .models import Observation, SaleLine, Stocktake
from .photos import download_raw, render_photo
from .presentation import jalali_date, local_minute, manager
from .query import inventory_queryset, receipt_queryset
from .views import by_code, count_rows


PIECE_HEADINGS = (
    "کد قطعه", "نام قطعه", "دسته", "وزن خالص (گرم)", "وزن غیرطلا (گرم)", "روش اجرت",
    "مقدار اجرت", "کد محل", "محل", "وضعیت", "نیاز به تکمیل", "نوع کالا", "صفر یا کارکرده",
)


def write_sheet(book, title, headings, rows):
    sheet = book.create_sheet(title)
    sheet.sheet_view.rightToLeft = True
    sheet.freeze_panes = "A2"
    for index in range(1, len(headings) + 1):
        sheet.column_dimensions[get_column_letter(index)].width = 24
    header = [WriteOnlyCell(sheet, value=label) for label in headings]
    for cell in header:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="302B24")
    sheet.append(header)
    for row in rows:
        cells = []
        for value in row:
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            cells.append(cell)
        sheet.append(cells)


def write_workbook_sheets(file, sheets):
    book = Workbook(write_only=True)
    for title, headings, rows in sheets:
        write_sheet(book, title, headings, rows)
    book.save(file)


def write_workbook(file, title, headings, rows):
    write_workbook_sheets(file, [(title, headings, rows)])


def attachment(filename, write):
    file = tempfile.TemporaryFile()
    try:
        write(file)
        file.seek(0)
        response = FileResponse(file, as_attachment=True, filename=filename)
    except Exception:
        file.close()
        raise
    response["Cache-Control"] = "private, no-store"
    return response


def workbook(filename, title, headings, rows):
    return attachment(filename, lambda file: write_workbook(file, title, headings, rows))


def piece_rows(pieces):
    return (
        (piece.code, piece.name, piece.category.name, piece.net_weight, piece.non_gold_weight,
         piece.get_fee_method_display(), piece.fee_amount, piece.location.code if piece.location else "",
         piece.location.name if piece.location else "", "موجود" if piece.available else "فروخته شده",
         "، ".join(piece.missing), piece.get_kind_display(), "کارکرده" if piece.used else "صفر")
        for piece in pieces
    )


def pieces_with_photos(pieces, archive, unavailable):
    for piece in pieces:
        if piece.photo:
            try:
                photo = render_photo(piece, stamped=True)
            except OSError:
                unavailable.append(piece.code)
            else:
                with photo:
                    archive.writestr(f"photos/{piece.code}.jpeg", photo.getbuffer())
        yield piece


def export_pieces(queryset, title, stem, *, include_photos):
    pieces = queryset.iterator(chunk_size=1000)
    if not include_photos:
        return workbook(f"{stem}.xlsx", title, PIECE_HEADINGS, piece_rows(pieces))

    def write(file):
        unavailable = []
        with ZipFile(file, "w") as archive, tempfile.TemporaryFile() as xlsx:
            write_workbook(xlsx, title, PIECE_HEADINGS, piece_rows(pieces_with_photos(pieces, archive, unavailable)))
            xlsx.seek(0)
            with archive.open(f"{stem}.xlsx", "w", force_zip64=True) as member:
                copyfileobj(xlsx, member)
            if unavailable:
                archive.writestr(
                    "photo-errors.txt",
                    "عکس ثبت‌شده برای این کدها در دسترس نبود.\n" + "\n".join(unavailable) + "\n",
                )

    return attachment(f"{stem}.zip", write)


@require_GET
def inventory_export(request, include_photos=False):
    return export_pieces(inventory_queryset(request.GET), "موجودی", "inventory", include_photos=include_photos)


@require_GET
def location_export(request, code, include_photos=False):
    location = by_code(code, "location")
    return export_pieces(
        inventory_queryset(request.GET, location), "محتویات محل", location.code, include_photos=include_photos,
    )


@require_GET
def photo_archive(request, variant):
    if variant not in {"raw", "labeled"}:
        raise Http404
    pieces = inventory_queryset(request.GET).exclude(photo="").iterator(chunk_size=200)

    def write(file):
        unavailable = []
        with ZipFile(file, "w") as archive:
            for piece in pieces:
                try:
                    photo = download_raw(piece) if variant == "raw" else render_photo(piece, stamped=True)
                    with photo, archive.open(f"{piece.code}.jpeg", "w", force_zip64=True) as member:
                        copyfileobj(photo, member)
                except (OSError, ValueError):
                    unavailable.append(piece.code)
            if unavailable:
                archive.writestr("photo-errors.txt", "عکس‌های در دسترس نبودند:\n" + "\n".join(unavailable))

    return attachment(f"inventory-{variant}-photos.zip", write)


@require_GET
@require("read_customers", legacy=True)
def sales_export(request):
    identifying = request.GET.get("identifying") == "1"
    if identifying and not manager(request.user):
        raise PermissionDenied
    sales = receipt_queryset(request.GET).order_by().values("pk")
    lines = SaleLine.objects.filter(receipt_id__in=sales).select_related("receipt").order_by(
        "-receipt__purchased_at", "-receipt_id", "pk",
    )
    headings = (
        "شماره رسید", "تاریخ شمسی", "ساعت تهران", "کد قطعه", "نام قطعه", "وزن خالص (گرم)", "روش اجرت",
        "مقدار اجرت", "نرخ هر گرم (تومان)", "برآورد قطعه (تومان)", "کد محل قبلی", "محل قبلی",
        "فروشنده", "برآورد رسید (تومان)", "مبلغ رسید (تومان)", "اختلاف (تومان)", "وضعیت",
    )
    if identifying:
        headings += ("نام خریدار", "کد ملی خریدار")

    def rows():
        previous_receipt_id = None
        for line in lines.iterator(chunk_size=1000):
            receipt = line.receipt
            first_line = receipt.pk != previous_receipt_id
            previous_receipt_id = receipt.pk
            row = (
                receipt.pk, jalali_date(receipt.purchased_at), local_minute(receipt.purchased_at),
                line.code, line.piece_name, line.net_weight, line.get_fee_method_display(), line.fee_amount,
                line.gram_rate, line.estimate, line.previous_location_code, line.previous_location_name,
                line.seller_name, receipt.estimate if first_line else None,
                receipt.final_amount if first_line else None, receipt.difference if first_line else None,
                "برگشت خورده" if receipt.reversed_at else "ثبت شده",
            )
            yield row + (receipt.buyer_name, receipt.buyer_national_id) if identifying else row

    return workbook("sales.xlsx", "ردیف‌های فروش", headings, rows())


@require_GET
def count_export(request, pk):
    count = get_object_or_404(Stocktake.objects.select_related("location"), pk=pk)
    headings = ("کد محل", "کد قطعه", "وضعیت", "در فهرست اولیه", "مشاهده شده", "تاریخ گزارش", "ساعت تهران")
    timestamp = count.closed_at or count.started_at
    rows = (
        (count.location.code, row.code, row.get_status_display(), "بله" if row.expected else "خیر",
         "بله" if row.observed_at else "خیر", jalali_date(timestamp), local_minute(timestamp))
        for row in count_rows(count, request.GET.get("status"))
        if row.status in {Observation.Status.MISSING, Observation.Status.UNEXPECTED, Observation.Status.MOVED}
    )
    return workbook(f"stocktake-{pk}.xlsx", "مغایرت‌های شمارش", headings, rows)
