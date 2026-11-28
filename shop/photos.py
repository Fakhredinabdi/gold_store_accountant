import io

from PIL import Image, ImageDraw, ImageFont, ImageOps


def render_photo(target, *, stamped=False):
    with target.photo.open("rb") as original, Image.open(original) as source:
        image = ImageOps.exif_transpose(source)
        image.thumbnail((2400, 2400) if stamped else (640, 640))
        image = image.convert("RGB")
    if stamped:
        font = ImageFont.load_default(size=max(18, min(image.width // 17, 84)))
        left, top, right, bottom = font.getbbox(target.code)
        padding = max(12, font.size // 2)
        width = max(image.width, right - left + padding * 2)
        height = bottom - top + padding * 2
        canvas = Image.new("RGB", (width, image.height + height), "#282520")
        canvas.paste(image, ((width - image.width) // 2, 0))
        ImageDraw.Draw(canvas).text(
            ((width - (right - left)) // 2 - left, image.height + padding - top), target.code,
            font=font, fill="white",
        )
        image = canvas
    data = io.BytesIO()
    image.save(data, format="JPEG", quality=86)
    data.seek(0)
    return data
