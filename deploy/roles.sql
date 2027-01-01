\getenv migrate_password POSTGRES_MIGRATION_PASSWORD
\getenv web_password POSTGRES_WEB_PASSWORD

SELECT 'CREATE ROLE ganjineh_migrate LOGIN' WHERE NOT EXISTS (
    SELECT FROM pg_roles WHERE rolname = 'ganjineh_migrate'
) \gexec
SELECT 'CREATE ROLE ganjineh_web LOGIN' WHERE NOT EXISTS (
    SELECT FROM pg_roles WHERE rolname = 'ganjineh_web'
) \gexec

ALTER ROLE ganjineh_migrate NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'migrate_password';
ALTER ROLE ganjineh_web NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'web_password';

SELECT format('REVOKE CREATE, TEMPORARY ON DATABASE %I FROM PUBLIC', current_database()) \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO ganjineh_web, ganjineh_migrate', current_database()) \gexec
ALTER SCHEMA public OWNER TO ganjineh_migrate;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM ganjineh_web;
GRANT USAGE ON SCHEMA public TO ganjineh_web;

SELECT format('ALTER TABLE %I.%I OWNER TO ganjineh_migrate', schemaname, tablename)
FROM pg_tables WHERE schemaname = 'public' AND tableowner <> 'ganjineh_migrate' \gexec
SELECT format('ALTER SEQUENCE %I.%I OWNER TO ganjineh_migrate', schemaname, sequencename)
FROM pg_sequences WHERE schemaname = 'public' AND sequenceowner <> 'ganjineh_migrate' \gexec
SELECT format('ALTER FUNCTION %s OWNER TO ganjineh_migrate', oid::regprocedure)
FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proowner <> 'ganjineh_migrate'::regrole \gexec

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM ganjineh_web;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM ganjineh_web;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO ganjineh_web;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO ganjineh_web;

SELECT format('GRANT INSERT ON TABLE %I TO ganjineh_web', tablename)
FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY (ARRAY[
    'shop_movement', 'shop_receipt', 'shop_saleline', 'shop_receiptreturn', 'shop_intakebatch', 'shop_setrevision', 'shop_removalbatch',
    'accounting_transactionattachment', 'accounting_expense', 'accounting_document', 'accounting_documentline', 'accounting_panelevent', 'accounting_documentreversal',
    'accounting_documentrevision', 'accounting_vaultaccount', 'accounting_vaultallocation',
    'accounting_debtsettlement', 'accounting_debtallocation', 'accounting_manualdebt', 'accounting_customerremoval',
    'accounting_externalfund', 'accounting_vaultchange', 'accounting_vaultreplacement', 'accounting_vaultevent', 'accounting_vaultrule',
    'accounting_activation', 'accounting_appexecution', 'accounting_audit', 'accounting_correction',
    'accounting_customer', 'accounting_customerentry', 'accounting_evidence', 'accounting_gold', 'accounting_rate',
    'accounting_reopening', 'accounting_result', 'accounting_trade', 'accounting_upload'
]) \gexec

SELECT format('GRANT INSERT, UPDATE ON TABLE %I TO ganjineh_web', tablename)
FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY (ARRAY[
    'shop_intakepreference', 'shop_category', 'shop_code', 'shop_customer', 'shop_displaygroup', 'shop_inventorystate',
    'shop_location', 'shop_observation', 'shop_piece', 'shop_stocktake',
    'accounting_codecounter', 'auth_user'
]) \gexec

SELECT format('GRANT INSERT, UPDATE, DELETE ON TABLE %I TO ganjineh_web', tablename)
FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY (ARRAY[
    'accounting_intakephoto', 'django_session', 'auth_user_user_permissions'
]) \gexec

-- The customer profile trigger requires the matching append-only removal event.
SELECT 'GRANT DELETE ON shop_customer TO ganjineh_web'
WHERE to_regclass('public.accounting_customerremoval') IS NOT NULL \gexec

CREATE SCHEMA IF NOT EXISTS logs AUTHORIZATION ganjineh_migrate;
ALTER SCHEMA logs OWNER TO ganjineh_migrate;
REVOKE ALL ON SCHEMA logs FROM PUBLIC, ganjineh_web;
GRANT USAGE ON SCHEMA logs TO ganjineh_web;
SELECT format('ALTER TABLE logs.%I OWNER TO ganjineh_migrate', tablename)
FROM pg_tables WHERE schemaname = 'logs' AND tableowner <> 'ganjineh_migrate' \gexec
SELECT format('ALTER FUNCTION %s OWNER TO ganjineh_migrate', oid::regprocedure)
FROM pg_proc WHERE pronamespace = 'logs'::regnamespace AND proowner <> 'ganjineh_migrate'::regrole \gexec
REVOKE ALL ON ALL TABLES IN SCHEMA logs FROM PUBLIC, ganjineh_web;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA logs FROM PUBLIC, ganjineh_web;
GRANT SELECT ON ALL TABLES IN SCHEMA logs TO ganjineh_web;

SELECT $sql$INSERT INTO auth_group (name) VALUES ('managers') ON CONFLICT (name) DO NOTHING$sql$
WHERE to_regclass('public.auth_group') IS NOT NULL \gexec
SELECT 'GRANT INSERT, DELETE ON auth_user_groups TO ganjineh_web'
WHERE to_regclass('public.auth_user_groups') IS NOT NULL \gexec
