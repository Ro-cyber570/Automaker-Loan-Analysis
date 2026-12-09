CREATE OR REPLACE VIEW public.v_company_credit_metrics AS
WITH quarters AS (
  SELECT q.*,
         fiscal_year::bigint * 4 + fiscal_quarter AS quarter_number
  FROM public.company_quarterly_facts AS q
), rolling AS (
  SELECT q.*,
         count(*) OVER four_quarters = 4
           AND max(quarter_number) OVER four_quarters - min(quarter_number) OVER four_quarters = 3 AS consecutive,
         CASE WHEN count(ocf_quarter_usd_m) OVER four_quarters = 4
                AND count(nullif(ocf_basis, '')) OVER four_quarters = 4
                AND min(ocf_basis) OVER four_quarters = max(ocf_basis) OVER four_quarters
              THEN sum(ocf_quarter_usd_m) OVER four_quarters END AS operating_cash,
         CASE WHEN count(capex_quarter_usd_m) OVER four_quarters = 4
                AND min(capex_quarter_usd_m) OVER four_quarters >= 0
                AND count(nullif(capex_basis, '')) OVER four_quarters = 4
                AND min(capex_basis) OVER four_quarters = max(capex_basis) OVER four_quarters
              THEN sum(capex_quarter_usd_m) OVER four_quarters END AS capex,
         CASE WHEN count(ebit_usd_m) OVER four_quarters = 4 THEN sum(ebit_usd_m) OVER four_quarters END AS ebit,
         CASE WHEN count(interest_expense_usd_m) OVER four_quarters = 4
                AND min(interest_expense_usd_m) OVER four_quarters >= 0
              THEN sum(interest_expense_usd_m) OVER four_quarters END AS interest,
         CASE WHEN count(da_usd_m) OVER four_quarters = 4 AND min(da_usd_m) OVER four_quarters >= 0
              THEN sum(da_usd_m) OVER four_quarters END AS da
  FROM quarters AS q
  WINDOW four_quarters AS (PARTITION BY cik ORDER BY quarter_number ROWS BETWEEN 3 PRECEDING AND CURRENT ROW)
)
SELECT cik, fiscal_year, fiscal_quarter, period_end, filing_date, accession,
       CASE WHEN consecutive THEN operating_cash END AS ttm_ocf_usd_m,
       CASE WHEN consecutive THEN capex END AS ttm_capex_usd_m,
       CASE WHEN consecutive THEN operating_cash - capex END AS ttm_fcf_usd_m,
       CASE WHEN consecutive THEN ebit END AS ttm_ebit_usd_m,
       CASE WHEN consecutive THEN ebit + da END AS ttm_ebitda_usd_m,
       CASE WHEN consecutive AND interest > 0 THEN ebit / interest END AS interest_coverage,
       CASE WHEN consecutive AND ebit + da > 0
              AND cash_basis IN ('cash_and_equivalents', 'segment_sum_cash')
              AND debt_basis IN ('consolidated_current_debt', 'segment_partition_debt',
                                 'balance_sheet_reconciled_debt', 'additive_current_debt', 'zero_debt_reconciled')
            THEN (long_term_debt_usd_m + current_debt_usd_m - cash_usd_m) / (ebit + da)
       END AS net_debt_to_ebitda
FROM rolling;

CREATE OR REPLACE FUNCTION public.company_facts_as_of(cutoff date)
RETURNS SETOF public.company_filing_versions
LANGUAGE sql STABLE SECURITY INVOKER AS $$
  SELECT DISTINCT ON (v.cik, v.fiscal_year, v.fiscal_quarter) v.*
  FROM public.company_filing_versions AS v
  WHERE v.filing_date <= cutoff AND v.available_date <= cutoff
  ORDER BY v.cik, v.fiscal_year, v.fiscal_quarter,
           v.filing_date DESC, v.accession DESC, (v.source_mode = 'sector_fsds') DESC, v.id DESC;
$$;

CREATE OR REPLACE FUNCTION public.sector_members_as_of(cutoff date)
RETURNS TABLE (
  sic text, ranking_year integer, cik text, revenue_rank bigint,
  annual_revenue_usd_m numeric, revenue_source_url text
)
LANGUAGE sql STABLE SECURITY INVOKER AS $$
  WITH available AS (
    SELECT DISTINCT ON (r.sic, r.ranking_year, r.cik) r.*
    FROM public.sector_revenue_filing_facts AS r
    WHERE r.revenue_filing_date <= cutoff
    ORDER BY r.sic, r.ranking_year, r.cik, r.revenue_filing_date DESC, r.revenue_source_accession DESC
  )
  SELECT r.sic, r.ranking_year, r.cik,
         row_number() OVER (PARTITION BY r.sic, r.ranking_year ORDER BY r.annual_revenue_usd_m DESC, r.cik),
         r.annual_revenue_usd_m, r.revenue_source_url
  FROM available AS r;
$$;

CREATE OR REPLACE VIEW public.v_company_restatement_deltas AS
SELECT amendment.cik, amendment.fiscal_year, amendment.fiscal_quarter,
       amendment.accession, amendment.filing_date, original.accession AS original_accession,
       metric.field, metric.original_value, metric.amended_value,
       (metric.amended_value - metric.original_value) / abs(metric.original_value) * 100 AS delta_pct
FROM public.company_filing_versions AS amendment
JOIN LATERAL (
  SELECT v.*
  FROM public.company_filing_versions AS v
  WHERE (v.cik, v.fiscal_year, v.fiscal_quarter) = (amendment.cik, amendment.fiscal_year, amendment.fiscal_quarter)
    AND v.filing_form IN ('10-K', '10-Q') AND v.filing_date <= amendment.filing_date
    AND v.available_date <= amendment.filing_date
  ORDER BY v.filing_date, (v.source_mode = 'sector_fsds') DESC, v.id
  LIMIT 1
) AS original ON true
CROSS JOIN LATERAL (VALUES
  ('cash_usd_m', original.cash_usd_m, amendment.cash_usd_m, original.cash_basis, amendment.cash_basis),
  ('current_debt_usd_m', original.current_debt_usd_m, amendment.current_debt_usd_m, original.debt_basis, amendment.debt_basis),
  ('ocf_ytd_usd_m', original.ocf_ytd_usd_m, amendment.ocf_ytd_usd_m, original.ocf_basis, amendment.ocf_basis),
  ('capex_ytd_usd_m', original.capex_ytd_usd_m, amendment.capex_ytd_usd_m, original.capex_basis, amendment.capex_basis),
  ('long_term_debt_usd_m', original.long_term_debt_usd_m, amendment.long_term_debt_usd_m, 'standard', 'standard'),
  ('current_assets_usd_m', original.current_assets_usd_m, amendment.current_assets_usd_m, 'standard', 'standard'),
  ('current_liabilities_usd_m', original.current_liabilities_usd_m, amendment.current_liabilities_usd_m, 'standard', 'standard'),
  ('ebit_usd_m', original.ebit_usd_m, amendment.ebit_usd_m, 'standard', 'standard'),
  ('interest_expense_usd_m', original.interest_expense_usd_m, amendment.interest_expense_usd_m, 'standard', 'standard'),
  ('da_usd_m', original.da_usd_m, amendment.da_usd_m, 'standard', 'standard')
) AS metric(field, original_value, amended_value, original_basis, amended_basis)
WHERE amendment.filing_form IN ('10-K/A', '10-Q/A')
  AND amendment.available_date = amendment.filing_date
  AND nullif(metric.original_basis, '') = metric.amended_basis
  AND abs(metric.amended_value - metric.original_value) > abs(metric.original_value) * 0.01
  AND metric.original_value <> 0;
