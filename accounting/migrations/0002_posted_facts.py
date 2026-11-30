from django.db import migrations

RECORDS = (
    "activation", "appexecution", "audit", "correction", "customerentry",
    "evidence", "gold", "rate", "reopening", "result", "trade", "upload",
)
STAMPED = [f"accounting_{record}" for record in RECORDS] + ["shop_receiptreturn"]
IMMUTABLE = STAMPED + ["accounting_owner", "shop_receipt", "shop_saleline"]

FORWARD = """
CREATE FUNCTION accounting_reject_edit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Posted records are append-only.';
END;
$$;
CREATE FUNCTION accounting_stamp_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.recorded_at := clock_timestamp();
    RETURN NEW;
END;
$$;
"""
FORWARD += "".join(
    f"CREATE TRIGGER posted_immutable BEFORE UPDATE OR DELETE ON {table} "
    "FOR EACH ROW EXECUTE FUNCTION accounting_reject_edit();\n"
    for table in IMMUTABLE
)
FORWARD += "".join(
    f"CREATE TRIGGER posted_timestamp BEFORE INSERT ON {table} "
    "FOR EACH ROW EXECUTE FUNCTION accounting_stamp_insert();\n"
    for table in STAMPED
)

REVERSE = """
DROP FUNCTION accounting_reject_edit() CASCADE;
DROP FUNCTION accounting_stamp_insert() CASCADE;
"""


class Migration(migrations.Migration):
    dependencies = [("accounting", "0001_initial")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
