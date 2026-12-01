import uuid

from django.db import migrations, models
from django.db.models.functions import Now
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("accounting", "0002_posted_facts")]
    operations = [
        migrations.CreateModel(
            name="Customer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(db_default=Now())),
                ("public_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("full_name", models.CharField(max_length=150)),
                ("mobile", models.CharField(db_index=True, max_length=20)),
            ],
            options={"ordering": ["full_name", "pk"]},
        ),
        migrations.RunSQL("""
            INSERT INTO accounting_customer (id, public_id, full_name, mobile, created_at)
            SELECT id, public_id, full_name, mobile, COALESCE(
                (SELECT MIN(event_at) FROM accounting_customerentry WHERE customer_id = shop_customer.id),
                (SELECT MIN(recorded_at) FROM accounting_audit WHERE action = 'customer_created'
                 AND details->>'customer' = shop_customer.id::text), CURRENT_TIMESTAMP
            ) FROM shop_customer
            WHERE id IN (SELECT customer_id FROM accounting_trade UNION SELECT customer_id FROM accounting_customerentry)
               OR id::text IN (SELECT details->>'customer' FROM accounting_audit WHERE action = 'customer_created');
            SELECT setval(pg_get_serial_sequence('accounting_customer','id'),
                          COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM accounting_customer;
            CREATE TRIGGER posted_immutable BEFORE UPDATE OR DELETE ON accounting_customer
            FOR EACH ROW EXECUTE FUNCTION accounting_reject_edit();
        """),
        *[
            migrations.AlterField(model_name=model, name="customer", field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name=related, to="accounting.customer",
            )) for model, related in [("trade", "ledger_trades"), ("customerentry", "ledger_entries")]
        ],
    ]
