-- Staging rollback script for FilingSignal v2 persistent exception workflow & resolution overlay.
-- Usage (against STAGING only, NEVER production):
--   psql "$STAGING_DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/staging_rollback_exception_workflow.sql
--
-- Preserves all production base tables (company_quarterly_facts, company_filing_versions,
-- sector_annual_membership, sector_audit_queue, sector_revenue_filing_facts, sector_financials,
-- sector_dataset_loads) and existing reporting views (v_watchlist_financials, v_sector_financials,
-- v_company_credit_metrics, v_company_restatement_deltas).

BEGIN;

-- 1. Drop reporting view that depends on exceptions & resolutions.
DROP VIEW IF EXISTS public.v_effective_company_quarterly_facts;

-- 2. Drop workflow stored functions & immutability trigger.
DROP FUNCTION IF EXISTS public.suspend_exception_overlay(bigint, text, text);
DROP FUNCTION IF EXISTS public.auto_publish_verified_resolution(bigint, bigint, text, text);
DROP FUNCTION IF EXISTS public.approve_exception_resolution(bigint, bigint, boolean, text, text);
DROP FUNCTION IF EXISTS public.get_active_filing_revision(text, date);
DROP TRIGGER IF EXISTS trg_audit_history_immutable ON public.audit_history;
DROP FUNCTION IF EXISTS public.prevent_audit_history_mutation();

-- 3. Drop the 8 workflow tables in reverse dependency order.
DROP TABLE IF EXISTS public.api_rate_limits;
DROP TABLE IF EXISTS public.investigation_jobs;
DROP TABLE IF EXISTS public.exception_disputes;
DROP TABLE IF EXISTS public.audit_history;
DROP TABLE IF EXISTS public.resolutions;
DROP TABLE IF EXISTS public.disclosure_facts;
DROP TABLE IF EXISTS public.evidence;
DROP TABLE IF EXISTS public.exceptions;

COMMIT;
