-- Idempotent Neon schema migrations for CreditScope Release 1 (sector-v5).

ALTER TABLE IF EXISTS public.sector_financials
  ADD COLUMN IF NOT EXISTS industrial_cash_usd_m numeric,
  ADD COLUMN IF NOT EXISTS industrial_cash_source text,
  ADD COLUMN IF NOT EXISTS industrial_current_debt_usd_m numeric,
  ADD COLUMN IF NOT EXISTS captive_finance_current_debt_usd_m numeric,
  ADD COLUMN IF NOT EXISTS cash_basis text,
  ADD COLUMN IF NOT EXISTS debt_basis text,
  ADD COLUMN IF NOT EXISTS ocf_basis text,
  ADD COLUMN IF NOT EXISTS capex_basis text;

ALTER TABLE IF EXISTS public.sector_dataset_loads
  ADD COLUMN IF NOT EXISTS metric_coverage jsonb;

CREATE TABLE IF NOT EXISTS public.sector_audit_queue (
  id bigserial PRIMARY KEY,
  dataset_signature text NOT NULL,
  sic text,
  cik text NOT NULL,
  company text NOT NULL,
  accession text NOT NULL,
  period_end date NOT NULL,
  field text NOT NULL,
  filing_url text NOT NULL,
  review text NOT NULL,
  next_step text NOT NULL,
  candidates jsonb NOT NULL DEFAULT '[]'::jsonb,
  loaded_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (dataset_signature, accession, field)
);

CREATE INDEX IF NOT EXISTS idx_sector_audit_accession
  ON public.sector_audit_queue (accession);

CREATE INDEX IF NOT EXISTS idx_sector_audit_cik
  ON public.sector_audit_queue (cik);

CREATE TABLE IF NOT EXISTS public.company_quarterly_facts (
  cik text NOT NULL,
  company text NOT NULL,
  sic text NOT NULL,
  industry text NOT NULL,
  fiscal_year integer NOT NULL,
  fiscal_quarter integer NOT NULL CHECK (fiscal_quarter BETWEEN 1 AND 4),
  period_end date NOT NULL,
  accession text NOT NULL,
  filing_date date NOT NULL,
  filing_url text NOT NULL,
  cash_usd_m numeric,
  current_debt_usd_m numeric,
  cash_to_current_debt numeric,
  industrial_cash_usd_m numeric,
  industrial_current_debt_usd_m numeric,
  captive_finance_current_debt_usd_m numeric,
  ocf_ytd_usd_m numeric,
  capex_ytd_usd_m numeric,
  ocf_quarter_usd_m numeric,
  capex_quarter_usd_m numeric,
  free_cash_flow_usd_m numeric,
  cash_source_tag text,
  debt_source_tags text,
  ocf_source_tag text,
  capex_source_tag text,
  capex_source_accession text,
  capex_source_filing_date date,
  capex_source_url text,
  cash_basis text,
  debt_basis text,
  ocf_basis text,
  capex_basis text,
  api_verified_fields text,
  data_status text NOT NULL,
  review text,
  source_mode text NOT NULL DEFAULT 'sector_fsds',
  source_run_id bigint,
  loaded_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (cik, fiscal_year, fiscal_quarter)
);

ALTER TABLE IF EXISTS public.company_quarterly_facts
  ADD COLUMN IF NOT EXISTS capex_source_accession text,
  ADD COLUMN IF NOT EXISTS capex_source_filing_date date,
  ADD COLUMN IF NOT EXISTS capex_source_url text;

CREATE INDEX IF NOT EXISTS idx_company_quarterly_sic
  ON public.company_quarterly_facts (sic, fiscal_year, fiscal_quarter);

CREATE TABLE IF NOT EXISTS public.company_filing_versions (
  id bigserial PRIMARY KEY,
  cik text NOT NULL,
  company text NOT NULL,
  sic text NOT NULL,
  industry text NOT NULL,
  fiscal_year integer NOT NULL,
  fiscal_quarter integer NOT NULL CHECK (fiscal_quarter BETWEEN 1 AND 4),
  period_end date NOT NULL,
  accession text NOT NULL,
  filing_date date NOT NULL,
  filing_url text NOT NULL,
  cash_usd_m numeric,
  current_debt_usd_m numeric,
  cash_to_current_debt numeric,
  industrial_cash_usd_m numeric,
  industrial_current_debt_usd_m numeric,
  captive_finance_current_debt_usd_m numeric,
  ocf_ytd_usd_m numeric,
  capex_ytd_usd_m numeric,
  ocf_quarter_usd_m numeric,
  capex_quarter_usd_m numeric,
  free_cash_flow_usd_m numeric,
  cash_source_tag text,
  debt_source_tags text,
  ocf_source_tag text,
  capex_source_tag text,
  capex_source_accession text,
  capex_source_filing_date date,
  capex_source_url text,
  cash_basis text,
  debt_basis text,
  ocf_basis text,
  capex_basis text,
  api_verified_fields text,
  data_status text NOT NULL,
  review text,
  source_mode text NOT NULL,
  source_run_id bigint,
  captured_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (cik, fiscal_year, fiscal_quarter, accession, source_mode)
);

CREATE INDEX IF NOT EXISTS idx_company_filing_versions_lookup
  ON public.company_filing_versions (cik, fiscal_year, fiscal_quarter, captured_at DESC);

ALTER TABLE public.company_quarterly_facts
  ADD COLUMN IF NOT EXISTS industrial_cash_source text;

ALTER TABLE public.company_filing_versions
  ADD COLUMN IF NOT EXISTS industrial_cash_source text;

CREATE TABLE IF NOT EXISTS public.sector_annual_membership (
  sic text NOT NULL,
  industry text NOT NULL,
  ranking_year integer NOT NULL,
  cik text NOT NULL,
  company text NOT NULL,
  revenue_rank integer,
  annual_revenue_usd_m numeric NOT NULL,
  revenue_tag text NOT NULL,
  revenue_source_accession text NOT NULL,
  revenue_filing_date date NOT NULL,
  revenue_source_url text NOT NULL,
  is_selected boolean NOT NULL DEFAULT true,
  dataset_signature text NOT NULL,
  source_run_id bigint NOT NULL,
  loaded_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (sic, ranking_year, cik)
);

ALTER TABLE IF EXISTS public.sector_financials
  ADD COLUMN IF NOT EXISTS long_term_debt_usd_m numeric,
  ADD COLUMN IF NOT EXISTS current_assets_usd_m numeric,
  ADD COLUMN IF NOT EXISTS current_liabilities_usd_m numeric,
  ADD COLUMN IF NOT EXISTS ebit_usd_m numeric,
  ADD COLUMN IF NOT EXISTS interest_expense_usd_m numeric,
  ADD COLUMN IF NOT EXISTS da_usd_m numeric;

ALTER TABLE IF EXISTS public.company_quarterly_facts
  ADD COLUMN IF NOT EXISTS long_term_debt_usd_m numeric,
  ADD COLUMN IF NOT EXISTS current_assets_usd_m numeric,
  ADD COLUMN IF NOT EXISTS current_liabilities_usd_m numeric,
  ADD COLUMN IF NOT EXISTS ebit_usd_m numeric,
  ADD COLUMN IF NOT EXISTS interest_expense_usd_m numeric,
  ADD COLUMN IF NOT EXISTS da_usd_m numeric;

ALTER TABLE IF EXISTS public.company_filing_versions
  ADD COLUMN IF NOT EXISTS long_term_debt_usd_m numeric,
  ADD COLUMN IF NOT EXISTS current_assets_usd_m numeric,
  ADD COLUMN IF NOT EXISTS current_liabilities_usd_m numeric,
  ADD COLUMN IF NOT EXISTS ebit_usd_m numeric,
  ADD COLUMN IF NOT EXISTS interest_expense_usd_m numeric,
  ADD COLUMN IF NOT EXISTS da_usd_m numeric,
  ADD COLUMN IF NOT EXISTS filing_form text,
  ADD COLUMN IF NOT EXISTS available_date date;

CREATE TABLE IF NOT EXISTS public.sector_revenue_filing_facts (
  sic text NOT NULL,
  ranking_year integer NOT NULL,
  cik text NOT NULL,
  revenue_source_accession text NOT NULL,
  revenue_filing_date date NOT NULL,
  annual_revenue_usd_m numeric NOT NULL CHECK (annual_revenue_usd_m > 0),
  revenue_source_url text NOT NULL,
  PRIMARY KEY (sic, ranking_year, cik, revenue_source_accession)
);
