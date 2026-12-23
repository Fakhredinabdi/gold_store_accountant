from django.db import migrations, models


def enable_sets(apps, schema_editor):
    categories = apps.get_model("shop", "Category").objects.using(schema_editor.connection.alias)
    categories.filter(name__in=["نیم ست", "نیم‌ست", "نیمست", "سرویس"]).update(allows_parts=True)


class Migration(migrations.Migration):
    dependencies = [("shop", "0012_customer_deleted")]
    operations = [
        migrations.AddField(model_name="category", name="allows_parts", field=models.BooleanField(default=False, db_default=False)),
        migrations.AddField(model_name="intakebatch", name="is_set", field=models.BooleanField(default=False, db_default=False)),
        migrations.RunPython(enable_sets, migrations.RunPython.noop),
    ]
