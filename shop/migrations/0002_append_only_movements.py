from django.db import migrations

SQL = """
CREATE FUNCTION shop_reject_movement_edit() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Inventory movements are append-only.';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER shop_moves_append_only
BEFORE UPDATE OR DELETE ON shop_movement
FOR EACH ROW EXECUTE FUNCTION shop_reject_movement_edit();
"""

REVERSE = """
DROP TRIGGER shop_moves_append_only ON shop_movement;
DROP FUNCTION shop_reject_movement_edit();
"""


class Migration(migrations.Migration):
    dependencies = [("shop", "0001_initial")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
