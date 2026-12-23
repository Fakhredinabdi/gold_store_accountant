from django.db import migrations, models

import shop.models


def preserve_shared_photos(apps, schema_editor):
    db = schema_editor.connection.alias
    batches = apps.get_model("shop", "IntakeBatch").objects.using(db)
    for batch in batches.filter(is_set=True).iterator():
        photos = batch.pieces.using(db).values_list("photo", flat=True).distinct().order_by()
        paths = list(photos[:2])
        if len(paths) == 1 and paths[0]:
            batches.filter(pk=batch.pk).update(photo=paths[0])


class Migration(migrations.Migration):
    dependencies = [("shop", "0013_inventory_sets")]
    operations = [
        migrations.AddField(
            model_name="intakebatch", name="photo",
            field=models.FileField(upload_to=shop.models.photo_path, blank=True, db_default=""),
        ),
        migrations.RunPython(preserve_shared_photos, migrations.RunPython.noop),
    ]
