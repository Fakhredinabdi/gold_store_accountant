from django.db import migrations, models

from shop.set_codes import suffixes_v1


def assign_codes(apps, schema_editor):
    db = schema_editor.connection.alias
    batches = apps.get_model("shop", "IntakeBatch").objects.using(db)
    codes = apps.get_model("shop", "Code").objects.using(db)
    pieces = apps.get_model("shop", "Piece")._base_manager.using(db)
    for batch in batches.filter(is_set=True).order_by("pk"):
        items = list(pieces.select_for_update().filter(intake_batch=batch).order_by("pk"))
        if not items:
            continue
        base = items[0].code
        suffixes = suffixes_v1(item.name.rsplit(" · ", 1)[-1] for item in items)
        for item, suffix in zip(items, suffixes):
            label = base + suffix
            if len(label) > 40 or codes.filter(pk=label.lower()).exists():
                raise RuntimeError(f"Cannot safely assign {label}")
            codes.filter(piece=item, is_alias=False).update(is_alias=True)
            codes.create(key=label.lower(), label=label, piece=item)
            pieces.filter(pk=item.pk).update(code=label, set_code=base)


class Migration(migrations.Migration):
    dependencies = [("shop", "0014_set_photo")]
    operations = [
        migrations.AddField(model_name="piece", name="set_code",
                            field=models.CharField(max_length=40, null=True, db_index=True, editable=False)),
        migrations.RunPython(assign_codes),
    ]
