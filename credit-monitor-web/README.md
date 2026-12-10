# FilingSignal

FilingSignal reads the same Neon reporting view as Power BI. Search by company name or SEC CIK, select one or more issuers, and choose a fiscal-year range. The company table shows the latest observation in that range. The CSV includes every matching quarterly observation, its filing links and the loader's review explanation.

## Run locally on Windows

Use Node.js 22.13 or newer. From the repository root:

```powershell
cd credit-monitor-web
npm.cmd ci
npm.cmd run dev
```

Open http://127.0.0.1:3000. The development and production start commands bind to the loopback interface. To run a production build locally, use `npm.cmd run build` followed by `npm.cmd start`.

Set `NEON_DATABASE_URL` in the web app's ignored `.env.local` or the server environment. Restart the server after changing the value. Give the PostgreSQL reporting role database CONNECT, public schema USAGE, and SELECT on `public.v_watchlist_financials`, `public.v_sector_financials`, `public.sector_dataset_loads`, and `public.sector_audit_queue`. Historical replay also needs SELECT on `public.company_filing_versions` and `public.sector_revenue_filing_facts` and EXECUTE on `public.company_facts_as_of(date)` and `public.sector_members_as_of(date)`. The server uses TLS and read-only database sessions. Credentials stay on the server.

For an offline dataset preview after dependencies are installed, omit the database URL and set `SEC_SNAPSHOT_PREVIEW=1`. The dashboard labels this saved SEC extract and displays its capture date.

## Reading the dashboard

- The overview ranks companies by projected 12-month cash shortfall under the displayed assumptions. The scenario uses consolidated cash and current debt, total operating cash flow, and property, plant and equipment CapEx. Companies that lack four compatible quarters or have review flags appear under **Coverage-Limited**. The stress model assumes one year of incremental interest on rolled principal and no other cash movements.
- **Replay filings** applies the same assumptions to filing versions and revenue rankings available by the chosen date. A company load captures amendments and a fresh sector load fills annual ranking history. A historical scenario is limited to companies whose quarterly history has been loaded. Offline preview uses the saved baseline and has no historical filing versions.
- Charts skip observations that use a different basis. A financial signal is marked **New this quarter** when the previous quarter had a comparable result and the rule did not trigger then. A mapping review is marked new when the preceding quarter was complete.
- Industrial cash uses exact reconciled XBRL segment balances where available. Ford's supplemental balance sheet and GM's automotive liquidity table can also supply the value in `sector-v5.2`. GM's amount retains the filing's precision in USD billions. PACCAR's Financial Services maturity schedule reports principal payments, so it does not establish a comparable carrying-value debt split. The dashboard leaves that split unavailable.

- Fiscal-year and industry selection follow the loader's annual peer membership. A company can enter or leave the peer group. Each quarter retains its actual reporting date.
- Select a company to isolate its series. Gaps indicate missing values or missing periods.
- Review signals use the latest visible quarter per issuer and look up its comparative quarters in loaded history. The default rules are a cash decline of at least 20% year over year, cash/current debt below 1.0x, and two consecutive quarters of negative operating cash flow. Missing inputs leave the corresponding rule unevaluated.
- Data quality shows pipeline flags and explanations. Tables display unavailable metrics explicitly and CSV preserves them as empty cells. A true reported zero stays zero.
- The filing register links each quarterly observation and its annual revenue ranking to their original SEC filings.
- Power BI reads `public.v_sector_financials`. Refresh the dashboard after a load. Use the company ingestion dialog to add an issuer by ticker or CIK.

Run `npm.cmd test` for reporting tests and `npm.cmd run typecheck` for TypeScript checks. Run the Python pipeline tests from the repository root with `python -m unittest discover -s tests -v`.

## Hosted ingestion requests

Set `SEC_USER_AGENT` to your application name and contact email in the server environment. The industry picker uses the live SEC directory and requires the server to reach `www.sec.gov`. Deploy with `NEON_DATABASE_URL` for live financial data. Snapshot preview is opt-in through `SEC_SNAPSHOT_PREVIEW=1`.

Public ingestion does not require a CAPTCHA. Keep `GH_TOKEN` server-side and limit it to the intended repository's Actions permissions. Set `GITHUB_REPOSITORY` if deploying a fork. Public requests have a tracking ID and do not ask for a name or email. Existing-data checks and active-workflow cooldowns still apply.

The application checks the active Neon reporting data before dispatching. A company request is covered when all quarters in the requested fiscal years are present. **Refresh selected years** directly refreshes the companies plotted on the graph (or the selected companies when that range has no plotted data), including years already covered. No company search is required. A single workflow processes up to 25 companies sequentially. After completion, the app reports each company's loaded quarters, latest period end, and years with no data. Unpublished quarters remain unavailable. For a sector request, each requested rank must have all four quarters of every requested year. In mixed industry requests the application dispatches only the industries with gaps. The SEC workflow remains the source of truth for extracting the data.
