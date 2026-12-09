INSERT INTO public.company_quarterly_facts (
  cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end, accession, filing_date, filing_url,
  data_status, cash_usd_m, current_debt_usd_m, long_term_debt_usd_m, cash_basis, debt_basis,
  ocf_quarter_usd_m, capex_quarter_usd_m, ocf_basis, capex_basis, ebit_usd_m, interest_expense_usd_m, da_usd_m
)
SELECT '9999999999', 'Test issuer', '9999', 'Test industry', year, quarter,
       make_date(year, quarter * 3, 28), 'fixture', make_date(year, quarter * 3, 28), 'fixture',
       'complete', 30, 20, 50, 'cash_and_equivalents', 'consolidated_current_debt',
       100, 20, 'ocf_total', 'capex_ppe', 40, 10, 5
FROM (VALUES (2024, 2), (2024, 3), (2024, 4), (2025, 1)) AS periods(year, quarter);

INSERT INTO public.company_filing_versions (
  cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end, accession, filing_date, filing_url,
  data_status, cash_usd_m, cash_basis, source_mode, filing_form, available_date
) VALUES
  ('9999999999', 'Test issuer', '9999', 'Test industry', 2025, 1, '2025-03-28',
   'original', '2025-04-29', 'fixture', 'complete', 100, 'cash_and_equivalents', 'company_ingest', '10-Q', '2025-04-29'),
  ('9999999999', 'Test issuer', '9999', 'Test industry', 2025, 1, '2025-03-28',
   'amended', '2025-08-02', 'fixture', 'complete', 105, 'cash_and_equivalents', 'company_ingest', '10-Q/A', '2025-08-02'),
  ('9999999999', 'Test issuer', '9999', 'Test industry', 2025, 2, '2025-06-28',
   'later-source', '2025-07-29', 'fixture', 'complete', 110, 'cash_and_equivalents', 'company_ingest', '10-Q', '2025-09-29');

INSERT INTO public.sector_revenue_filing_facts VALUES
  ('9999', 2024, '9999999999', 'first', '2025-02-01', 100, 'fixture'),
  ('9999', 2024, '9999999998', 'later', '2025-03-01', 200, 'fixture');

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM public.v_company_credit_metrics
    WHERE cik = '9999999999' AND fiscal_year = 2025 AND fiscal_quarter = 1
      AND ttm_fcf_usd_m = 320 AND ttm_ebit_usd_m = 160 AND ttm_ebitda_usd_m = 180
      AND interest_coverage = 4 AND round(net_debt_to_ebitda, 4) = 0.2222
  ) THEN RAISE EXCEPTION 'Four-quarter metrics were not reconciled'; END IF;

  UPDATE public.company_quarterly_facts SET capex_basis = 'capex_ppe_and_intangibles'
    WHERE cik = '9999999999' AND fiscal_year = 2024 AND fiscal_quarter = 4;
  IF NOT EXISTS (
    SELECT 1 FROM public.v_company_credit_metrics WHERE cik = '9999999999' AND fiscal_year = 2025
      AND ttm_fcf_usd_m IS NULL AND ttm_ebit_usd_m = 160
  ) THEN RAISE EXCEPTION 'Incompatible CapEx bases entered TTM FCF'; END IF;

  DELETE FROM public.company_quarterly_facts
    WHERE cik = '9999999999' AND fiscal_year = 2024 AND fiscal_quarter = 3;
  IF EXISTS (
    SELECT 1 FROM public.v_company_credit_metrics WHERE cik = '9999999999' AND ttm_ebit_usd_m IS NOT NULL
  ) THEN RAISE EXCEPTION 'A missing quarter entered TTM EBIT'; END IF;

  IF (SELECT array_agg(accession ORDER BY accession) FROM public.company_facts_as_of('2025-08-01')
      WHERE cik = '9999999999') IS DISTINCT FROM ARRAY['original'] THEN
    RAISE EXCEPTION 'Historical facts used an amendment or a later source before it was available';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM public.company_facts_as_of('2025-08-02') WHERE accession = 'amended') THEN
    RAISE EXCEPTION 'Available amendment was excluded';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM public.v_company_restatement_deltas WHERE accession = 'amended' AND delta_pct = 5) THEN
    RAISE EXCEPTION 'Restatement delta was not tracked';
  END IF;
  IF (SELECT revenue_rank FROM public.sector_members_as_of('2025-02-28') WHERE cik = '9999999999') IS DISTINCT FROM 1::bigint
     OR (SELECT revenue_rank FROM public.sector_members_as_of('2025-03-01') WHERE cik = '9999999999') IS DISTINCT FROM 2::bigint THEN
    RAISE EXCEPTION 'Sector membership used revenue from outside the cutoff';
  END IF;
END $$;
