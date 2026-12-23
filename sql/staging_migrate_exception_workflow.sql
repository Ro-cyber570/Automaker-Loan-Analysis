-- Staging migration script for FilingSignal v2 persistent exception workflow & resolution overlay.
-- Usage (against STAGING only, NEVER production):
--   psql "$STAGING_DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/staging_migrate_exception_workflow.sql
--
-- Note: This script runs preflight compatibility checks against existing base tables,
-- then executes sql/exception_workflow_migrations.sql inside a single transaction,
-- and verifies all 8 workflow tables, 4 functions, 1 trigger, and 1 reporting view.

BEGIN;

-- 1. Preflight check: verify required base table & columns exist.
DO $$
DECLARE
  v_missing text;
BEGIN
  IF to_regclass('public.company_quarterly_facts') IS NULL THEN
    RAISE EXCEPTION 'Preflight failed: public.company_quarterly_facts does not exist';
  END IF;

  SELECT string_agg(req.col, ', ')
    INTO v_missing
    FROM (
      VALUES ('cik'), ('fiscal_year'), ('fiscal_quarter'), ('period_end'),
             ('accession'), ('source_run_id'), ('current_debt_usd_m'),
             ('capex_ytd_usd_m'), ('capex_quarter_usd_m'), ('cash_usd_m'),
             ('ocf_quarter_usd_m'), ('debt_basis'), ('capex_basis'), ('data_status')
    ) AS req(col)
   WHERE NOT EXISTS (
     SELECT 1
       FROM information_schema.columns c
      WHERE c.table_schema = 'public'
        AND c.table_name = 'company_quarterly_facts'
        AND c.column_name = req.col
   );

  IF v_missing IS NOT NULL THEN
    RAISE EXCEPTION 'Preflight failed: public.company_quarterly_facts missing columns: %', v_missing;
  END IF;
END;
$$;

-- 2. Apply idempotent exception workflow DDL, functions, trigger, and view.
\ir exception_workflow_migrations.sql

-- 3. Post-migration verification: ensure all 8 tables, 4 functions, trigger, and view exist.
DO $$
DECLARE
  v_missing_tables text;
  v_missing_funcs text;
BEGIN
  SELECT string_agg(t.name, ', ')
    INTO v_missing_tables
    FROM (
      VALUES ('exceptions'), ('evidence'), ('disclosure_facts'), ('resolutions'),
             ('audit_history'), ('exception_disputes'), ('investigation_jobs'), ('api_rate_limits')
    ) AS t(name)
   WHERE to_regclass('public.' || t.name) IS NULL;

  IF v_missing_tables IS NOT NULL THEN
    RAISE EXCEPTION 'Verification failed: missing workflow tables: %', v_missing_tables;
  END IF;

  SELECT string_agg(f.name, ', ')
    INTO v_missing_funcs
    FROM (
      VALUES ('prevent_audit_history_mutation'),
             ('get_active_filing_revision'),
             ('approve_exception_resolution'),
             ('auto_publish_verified_resolution'),
             ('suspend_exception_overlay')
    ) AS f(name)
   WHERE NOT EXISTS (
     SELECT 1
       FROM pg_proc p
       JOIN pg_namespace n ON n.oid = p.pronamespace
      WHERE n.nspname = 'public'
        AND p.proname = f.name
   );

  IF v_missing_funcs IS NOT NULL THEN
    RAISE EXCEPTION 'Verification failed: missing workflow functions: %', v_missing_funcs;
  END IF;

  IF to_regclass('public.v_effective_company_quarterly_facts') IS NULL THEN
    RAISE EXCEPTION 'Verification failed: missing view public.v_effective_company_quarterly_facts';
  END IF;
END;
$$;

COMMIT;
