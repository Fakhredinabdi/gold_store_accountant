import io
from functools import lru_cache

from django.conf import settings
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .models import Piece
from .presentation import PERSIAN, fee_label


def download_raw(target):
    original = target.photo.open("rb")
    try:
        with Image.open(original) as image:
            if image.format == "JPEG":
                original.seek(0)
                return original
            converted = encode_jpeg(normalized_image(image))
    except Exception:
        original.close()
        raise
    original.close()
    return converted


@lru_cache(maxsize=64)
def caption_font(size, weight=400):
    font = ImageFont.truetype(settings.BASE_DIR / "static/vendor/Vazirmatn.ttf", size)
    font.set_variation_by_axes([weight])
    return font


def fitted_font(draw, text, size, width, direction, weight=400):
    font = caption_font(size, weight)
    while size > 9 and draw.textlength(text, font=font, direction=direction) > width:
        size -= 1
        font = caption_font(size, weight)
    return font


def append_caption(image, target):
    width = max(image.width, 600)
    padding = max(24, width // 28)
    size = max(24, width // 31)
    top = image.height
    piece = isinstance(target, Piece)
    name = (target.name or target.category.name) if piece else target.name
    fields = [("کد قطعه" if piece else "کد محل", target.code, "ltr", 0.32)]
    if piece:
        weight = "ثبت نشده" if target.net_weight is None else (
            f"{target.net_weight:.3f}".translate(PERSIAN).replace(".", "٫") + " گرم"
        )
        fields.extend([
            ("وزن خالص", weight, "rtl", 0.24),
            ("اجرت", fee_label(target), "rtl", 0.44),
        ])
    band_height = 2 * padding + 4 * size
    canvas = Image.new("RGB", (width, top + band_height), "white")
    canvas.paste(image, ((width - image.width) // 2, 0))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, top, width, top + max(3, size // 6)), fill="#b08b53")
    title = fitted_font(draw, name, round(size * 1.4), width - 2 * padding, "rtl", 680)
    draw.text((width - padding, top + padding), name, font=title, fill="#192e29", anchor="rt", direction="rtl")
    rule_y = top + padding + round(size * 1.9)
    draw.line((padding, rule_y, width - padding, rule_y), fill="#ddd5c8", width=max(1, size // 18))
    right = width - padding
    usable = width - padding * (len(fields) + 1)
    for label, value, direction, fraction in fields:
        limit = usable * fraction if piece else usable
        font = fitted_font(draw, value, size, limit, direction, 560)
        draw.text((right, rule_y + round(size * .55)), label, font=caption_font(round(size * .7)),
                  fill="#55635c", anchor="rt", direction="rtl")
        draw.text((right, rule_y + round(size * 1.55)), value, font=font,
                  fill="#192e29", anchor="rt", direction=direction)
        right -= limit + padding
    return canvas


def normalized_image(source, limit=None):
    if limit is not None:
        source.draft("RGB", (limit, limit))
    image = ImageOps.exif_transpose(source)
    if limit is not None:
        image.thumbnail((limit, limit))
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", image.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def encode_jpeg(image, quality=92):
    data = io.BytesIO()
    image.save(data, format="JPEG", quality=quality)
    data.seek(0)
    return data


def render_photo(target, *, stamped=False, large=False):
    with target.photo.open("rb") as original, Image.open(original) as source:
        image = normalized_image(source, 2400 if stamped or large else 640)
    if stamped:
        image = append_caption(image, target)
    return encode_jpeg(image, 92 if stamped or large else 86)
