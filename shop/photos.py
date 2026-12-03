import io
from functools import lru_cache

from django.conf import settings
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .models import Piece
from .presentation import PERSIAN


FORMATS = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "WEBP": ("image/webp", "webp"),
    "HEIF": ("image/heif", "heif"),
    "HEIC": ("image/heic", "heic"),
}


def open_original(target):
    original = target.photo.open("rb")
    try:
        with Image.open(original) as image:
            if image.format not in FORMATS:
                raise OSError("Unsupported photograph format")
            mime, extension = FORMATS[image.format]
        original.seek(0)
    except Exception:
        original.close()
        raise
    return original, mime, extension


@lru_cache(maxsize=32)
def caption_font(size):
    return ImageFont.truetype(settings.BASE_DIR / "static/vendor/MarkaziText.ttf", size)


def caption_fields(target):
    if not isinstance(target, Piece):
        return [("کد محل", target.code, "ltr")]
    weight = "ثبت نشده" if target.net_weight is None else (
        f"{target.net_weight:.3f}".translate(PERSIAN).replace(".", "٫") + " گرم"
    )
    fee = "ثبت نشده"
    if target.fee_method and target.fee_amount is not None:
        whole, dot, decimals = f"{target.fee_amount:,f}".partition(".")
        amount = (whole + (dot + decimals.rstrip("0") if decimals.rstrip("0") else ""))
        amount = amount.translate(PERSIAN).replace(",", "٬").replace(".", "٫")
        units = {Piece.Fee.PERCENT: "٪", Piece.Fee.PER_GRAM: " تومان / گرم", Piece.Fee.FIXED: " تومان / قطعه"}
        fee = amount + units[target.fee_method]
    return [("کد قطعه", target.code, "ltr"), ("وزن خالص", weight, "rtl"), ("اجرت", fee, "rtl")]


def append_caption(image, target):
    width = max(image.width, 420)
    padding = max(14, width // 32)
    fields = caption_fields(target)
    columns = (0.32, 0.21, 0.47) if len(fields) == 3 else (1,)
    usable = width - padding * (len(fields) + 1)
    size = max(25, width // 24)
    label_font = caption_font(max(21, round(size * .79)))
    line_height = round(size * 1.05)
    canvas = Image.new("RGB", (width, image.height + 2 * padding + 2 * line_height), "white")
    canvas.paste(image, ((width - image.width) // 2, 0))
    draw = ImageDraw.Draw(canvas)
    right = width - padding
    for (label, value, direction), fraction in zip(fields, columns):
        limit = usable * fraction
        font_size = size
        font = caption_font(font_size)
        while draw.textlength(value, font=font, direction=direction) > limit and font_size > 8:
            font_size -= 1
            font = caption_font(font_size)
        draw.text((right, image.height + padding), label, font=label_font, fill="#294237", anchor="rt", direction="rtl")
        draw.text((right, image.height + padding + line_height), value, font=font, fill="#182e29", anchor="rt", direction=direction)
        right -= limit + padding
    return canvas


def render_photo(target, *, stamped=False, large=False):
    with target.photo.open("rb") as original, Image.open(original) as source:
        image = ImageOps.exif_transpose(source)
        image.thumbnail((2400, 2400) if stamped or large else (640, 640))
        if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
            rgba = image.convert("RGBA")
            background = Image.new("RGB", image.size, "white")
            background.paste(rgba, mask=rgba.getchannel("A"))
            image = background
        else:
            image = image.convert("RGB")
    if stamped:
        image = append_caption(image, target)
    data = io.BytesIO()
    image.save(data, format="JPEG", quality=92 if stamped or large else 86)
    data.seek(0)
    return data
