# Filing to Funding

Run **Load sector data to Neon** as the entry point. It checks the requested dataset in Neon, reuses a matching successful extraction artifact when available, or triggers **Sector quarterly financials** and follows that specific run until completion.

## Install

1. Copy this package's contents into the root of your GitHub repository. The workflows belong in `.github/workflows/`, Python files in `scripts/`, and regression checks in `tests/`.
2. Commit both workflows and both scripts to `main` before running them.
3. Set repository Actions secrets `SEC_USER_AGENT` and `NEON_DATABASE_URL`. The SEC contact value should identify your project and include your contact email. Use a Neon PostgreSQL connection string.
4. Open **Actions > Load sector data to Neon > Run workflow**. Leave `source_run_id` blank for automatic selection. Uncheck `preview_only` to extract and load.

## Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `industries` | `3711,2834,2911` | SEC SIC codes. Each code is ranked independently. |
| `start_year` | `2021` | First reported fiscal-year label. |
| `end_year` | `2025` | Last reported fiscal-year label. Annual filings must be available. |
| `top_n` | `5` | Number of companies selected per industry per fiscal year, or all eligible companies when fewer exist. |
| `preview_only` | `false` | Inspect an existing matching artifact. If extraction is needed, report that requirement. |
| `source_run_id` | blank | Optional numeric ID from a successful sector extraction run for a repeatable reload. |

SIC 3711 is Motor Vehicles & Passenger Car Bodies. SIC 2834 is Pharmaceutical Preparations. SIC 2911 is Petroleum Refining. The SEC directory supplies the names. These are specific industries. To broaden an energy universe, select the additional relevant SIC industries explicitly.

## Annual selection

The population is historical SEC 10-K filers with a resolved, positive consolidated annual revenue in USD in the SEC Financial Statement Data Sets. Historical SIC assignments come from the filing metadata. Membership follows historical filings, including inactive entities. Each CIK appears once in an industry's annual ranking.

For each SIC/fiscal year, the earliest original 10-K by filing date supplies the revenue. Amendments and transition forms are excluded. Full-year values must have `qtrs=4`, match that filing's current reporting date, use USD and have no segment or coregistrant dimensions. A recognized consolidated revenue presentation row is preferred, followed by documented standard revenue tags. Equal revenues are ordered by numeric-equivalent padded CIK ascending.

FY2021 membership uses FY2021 revenue. FY2022 is ranked independently. These are retrospective rankings. They use annual disclosures published after the period. A historical lending-decision simulation needs an additional information-availability cutoff.

`ranking-candidates.csv` records every discovered annual candidate and its eligibility. Unresolved and nonpositive annual revenues are excluded and counted in the summary. Inspect this coverage before describing the results as industry-wide. Coverage is limited to the eligible SEC 10-K filing population described here. Custom revenue tags can be resolved when their primary-statement total label is recognized. Other custom concepts require a mapping extension.

## Financial values and validation

The current pipeline adds fixed US GAAP mappings for noncurrent debt, current assets and liabilities, EBIT, interest expense, and depreciation and amortization. The three flow metrics are de-cumulated from fiscal YTD facts. `public.v_company_credit_metrics` publishes trailing free cash flow, EBIT, EBITDA, interest coverage, and net debt/EBITDA when the required inputs span four consecutive fiscal quarters. Unsupported inputs remain NULL.

Sector extraction includes `company-history.csv` for quarters in which a selected company filed but did not rank. The loader records historical annual revenue candidates for as-of rankings. Company ingestion archives original and amended filings. The as-of functions use filing and source-availability dates, and `public.v_company_restatement_deltas` tracks comparable changes larger than 1% against the original filing. Run a fresh sector load and re-ingest companies to populate versioned history for existing databases.

The **Refresh ingested companies from SEC** workflow checks EDGAR every six hours for companies previously loaded through single-company ingestion. New quarterly and annual filing accessions, including amendments, use the existing Neon loader once the SEC facts can be resolved. Amendments remain available in filing replay and restatement history. Sector ranking and membership refreshes use the sector workflow. You can also run the company refresh workflow manually in GitHub Actions.

Pull requests run Python checks. Same-repository pull requests also run SQL regression checks on an expiring schema-only branch when `NEON_CI_PROJECT_ID` and `NEON_CI_API_KEY` are configured for the CI Neon project.


`sector-financials.csv` contains annual selection fields on every selected quarterly observation, including `revenue_rank`, `ranking_year`, `annual_revenue_usd_m`, and `revenue_source_accession`. Actual fiscal reporting dates are retained. Period ends follow each company's fiscal reporting calendar.

Quarterly operating cash flow and capital spending are derived from successive YTD values within the same company/fiscal year. An unavailable prior value propagates to an unavailable quarterly value. Capital spending follows the reported source concept, identified in `capex_source_tag`. Review source definitions when comparing firms.

Cash uses cash and cash equivalents at carrying value. Current debt uses a consolidated balance-sheet total with a recognized concept or total label. Sector-v3 also accepts the verified Ford and GM current-debt business groups when both amounts share an accession, date, unit and taxonomy version and their sum reconciles exactly to consolidated current liabilities less the other current liability lines. Nested subsets are excluded. A difference, including possible rounding, leaves the metric under review. Conflicting totals and standalone borrowing components require review. Quarterly capital spending and free cash flow remain unavailable across a change in the YTD capital-spending concept. The next consecutive pair using the same concept can produce a quarterly value again. Segment-only totals, custom concepts and other ambiguous mappings can require manual review. Missing values are represented as NULL, with `data_status=review` and an explanation. NULLs preserve unavailable values explicitly.

A second check compares resolved standard financial concepts with Company Facts using the exact CIK, accession, period, USD unit and fiscal start date when available. `api_verified_fields` lists the successful comparisons. Conflicting values block the dataset. Custom and dimensional concepts can require additional source review.

Blocking checks include conflicting resolved revenue, missing selected quarters, duplicate keys, inconsistent reporting dates, negative balances, API disagreements, altered CSV checksums, incorrect annual membership, and failed cash-flow or coverage arithmetic. The loader repeats the artifact checks before any database write. Negative quarterly capital spending and unresolved metric mappings are review flags. Review rows can be loaded with their NULLs and status fields so the dashboard can show data availability explicitly.

## Resolving missing metrics

Sector-v4 adds filing-specific recovery for Chevron cash excluding time deposits, PACCAR cash split between Truck/Parts/Other and Financial Services, and reconciled current borrowing balances for Chevron, Johnson & Johnson, AbbVie, Marathon Petroleum and Tesla. The cash definitions and exact source concepts remain in the existing source-tag fields. PACCAR's component sum must match the consolidated cash-flow statement's explicitly labeled ending cash and cash equivalents. Debt components must reconcile exactly to the other current-liability balances in the same filing. A reported total continues to take priority.

Each missing cash, debt, operating-cash-flow YTD or capital-spending YTD input now has an entry in validation.json under recovery_queue. Entries give the company, accession, reporting date, field, review explanation and filing link. Candidate evidence includes source tag, label, taxonomy, report, statement line, USD amounts and business/entity scope. An undimensioned candidate with an empty values list means that the presentation line exists but the required fact was unavailable under that period and duration. The queue identifies the evidence needed for the next mapping extension.

Candidate evidence supports a review decision. A segment, restricted-cash amount, or combined investment-spending figure requires a definition and scope check before being used in a consolidated metric. Some issuers combine capital spending with investments or use an unclassified balance sheet. Those cases can require the full filing and its debt or cash-flow notes, including XBRL contexts and calculation relationships. Broader reported amounts should retain their own definitions before a comparable metric is derived.

Local testing on 120 selected FY2024–FY2025 company-quarters increased cash coverage from 106 to 120 and current-debt coverage from 69 to 105. Rows flagged for review decreased from 71 to 35. These comparisons use sector-v3 as the baseline and the local SEC bulk records, without a new Company Facts cross-check. Run a fresh extraction after publishing sector-v4 to measure coverage across the entire requested five-year population. This changes the dataset signature and reuses the established extraction, validation and transactional Neon load process.

## Artifacts

The source run uploads these files for seven days.

- `annual-rankings.csv` gives selected annual members, ranks and revenue sources.
- `ranking-candidates.csv` gives candidates and eligibility outcomes.
- `sector-financials.csv` gives selected company-quarter facts and review status.
- `validation.json` gives row counts, mapping-review counts and blocking errors.
- `manifest.json` records the inputs, selection methodology, source URLs and CSV checksums.

validation.json includes metric_coverage by SIC. Compare each field’s available count with the selected row count before comparing peer groups. The versioned dataset signature requests a fresh extraction on the next automatic load.

The first extraction scans historical SEC quarterly bulk datasets, including adjacent calendar years needed for fiscal calendars. It can download several gigabytes and take substantially longer than the original three-company run. Later matching requests can skip extraction after the loaded values reconcile. Changing industries, years or top-N changes the dataset signature.

## Neon outputs

The loader creates the following objects.

- `public.sector_financials` stores facts, annual ranks, source metadata and review flags.
- `public.sector_dataset_loads` stores load signatures, manifests and reconciliation fingerprints.
- `public.v_sector_financials` exposes the currently selected annual members for Power BI.

All writes, membership updates and readback checks share one transaction. Prior observations are retained. Membership changes set older selections inactive and clear their current rank. The reporting view includes the selected rows. A failed reconciliation rolls back the transaction.

Existing automaker workflows and their database tables can coexist with this package.

## Regression checks

Run `python -m unittest discover -s tests -v` from the repository root. The checks cover annual membership rotation, revenue ties, fiscal dates outside calendar quarter ends, dimensioned facts, missing metric propagation, duplicates and financial reconciliation.

## Verification of this package

The default 2021â€“2025 configuration was exercised against SEC datasets and Company Facts on December 6, 2026. It produced 300 selected company-quarter rows with zero blocking validation errors. Of these, 171 rows had complete metrics and 129 required review of one or more metric mappings. There were 942 matching available field comparisons against Company Facts. The annual candidate audit excluded 1,184 unresolved or nonpositive revenue candidates. This coverage limitation remains relevant when interpreting the rankings.

All eight regression tests passed, and both workflow YAML files were parsed successfully. The live GitHub dispatch and Neon transaction require testing in your repository with your secrets. The package contains code and instructions. Running the workflow generates the data artifacts.

## Scope and operating costs

The extractor uses the Python standard library and public SEC endpoints. The loader installs Psycopg. Dependencies consist of Python, Psycopg, GitHub Actions, Neon and public SEC data. GitHub Actions and Neon usage are subject to your account's free-plan allowances. Live data and hosted service limits can change. Keep credentials in repository secrets and use an appropriate database role for your deployment.

SEC sources

- https://www.sec.gov/data-research/sec-markets-data/financial-statement-data-sets
- https://www.sec.gov/dera/data/fsds.pdf
- https://www.sec.gov/search-filings/standard-industrial-classification-sic-code-list
- https://www.sec.gov/search-filings/edgar-application-programming-interfaces
