import re

from django.db import migrations


def apply_weighted_codes(apps, schema_editor):
    alias = schema_editor.connection.alias
    pieces = apps.get_model("shop", "Piece")._base_manager.using(alias)
    codes = apps.get_model("shop", "Code").objects.using(alias)
    coins = [
        piece for piece in pieces.filter(kind="coin", net_weight__isnull=False).select_related("category").order_by("pk")
        if re.fullmatch(re.escape(piece.category.prefix) + r"[0-9]{4,}", piece.code, re.IGNORECASE)
    ]
    if not coins:
        return
    occupied = set(codes.values_list("pk", flat=True))
    occupied.update(code.lower() for code in pieces.values_list("code", flat=True))
    suffixes = {}
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT set_config('ganjineh.audit_action', 'coin_code', true)")
    for piece in coins:
        stem = f"{int(piece.net_weight * 1000)}{piece.category.prefix}"
        prefix = stem.lower()
        if prefix not in suffixes:
            pattern = re.compile(re.escape(prefix) + r"[0-9]{3,}")
            suffixes[prefix] = max((int(label[len(prefix):]) for label in occupied if pattern.fullmatch(label)), default=0)
        number = suffixes[prefix] + 1
        new_code = f"{stem}{number:03d}"
        while new_code.lower() in occupied:
            number += 1
            new_code = f"{stem}{number:03d}"
        occupied.add(new_code.lower())
        suffixes[prefix] = number
        codes.filter(piece_id=piece.pk, pk=piece.code.lower()).update(is_alias=True)
        codes.create(key=new_code.lower(), label=new_code, piece_id=piece.pk)
        pieces.filter(pk=piece.pk).update(code=new_code)


class Migration(migrations.Migration):
    dependencies = [("shop", "0008_piece_intake_batches")]
    operations = [migrations.RunPython(apply_weighted_codes, migrations.RunPython.noop)]
