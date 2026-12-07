# CreditScope

CreditScope reads the same Neon reporting view as Power BI. Search by company name or SEC CIK, select one or more issuers, and choose a fiscal-year range. The company table shows the latest observation in that range. The CSV includes every matching quarterly observation, its filing links and the loader's review explanation.

## Run locally on Windows

Use Node.js 22.13 or newer. From the repository root:

```powershell
cd credit-monitor-web
npm.cmd ci
npm.cmd run dev
```

Open http://127.0.0.1:3000. The development and production start commands bind to the loopback interface. To run a production build locally, use `npm.cmd run build` followed by `npm.cmd start`.

Set `NEON_DATABASE_URL` in the web app's ignored `.env.local` or the server environment. Restart the server after changing the value. Use a PostgreSQL reporting role with database CONNECT, public schema USAGE, and SELECT on public.v_sector_financials. The server uses TLS and read-only database sessions. The browser receives reporting rows via GET /api/financials. Credentials stay on the server. Live connection failures display an error and a retry button.

For an offline dataset preview after dependencies are installed, omit the database URL and set `SEC_SNAPSHOT_PREVIEW=1`. The dashboard labels this saved SEC extract and displays its capture date.

## Reading the dashboard

- The overview ranks the eight highest values in the largest available group with the same metric definition and scope. Charts skip historical observations that use a different basis. A financial signal is marked **New this quarter** when the previous quarter had a comparable result and the rule did not trigger then. A mapping review is marked new when the preceding quarter was complete.
- Industrial cash uses exact reconciled XBRL segment balances where available. Ford's supplemental balance sheet and GM's automotive liquidity table can also supply the value in `sector-v5.2`. GM's amount retains the filing's precision in USD billions. PACCAR's Financial Services maturity schedule reports principal payments, so it does not establish a comparable carrying-value debt split. The dashboard leaves that split unavailable.

- Fiscal-year and industry selection follow the loader's annual peer membership. A company can enter or leave the peer group. Each quarter retains its actual reporting date.
- The trend chart compares up to eight issuers. Select a company to isolate its series. Gaps indicate missing values or missing periods.
- Review signals use the latest visible quarter per issuer and look up its comparative quarters in loaded history. The default rules are a cash decline of at least 20% year over year, cash/current debt below 1.0x, and two consecutive quarters of negative operating cash flow. Missing inputs leave the corresponding rule unevaluated.
- Data quality shows pipeline flags and explanations. Tables display unavailable metrics explicitly and CSV preserves them as empty cells. A true reported zero stays zero.
- The filing register links each quarterly observation and its annual revenue ranking to their original SEC filings.
- Power BI continues using public.v_sector_financials. Refresh the dashboard after a load to see the current selection. Adding arbitrary companies is a separate extraction project.

Run `npm.cmd test` for reporting tests and `npm.cmd run typecheck` for TypeScript checks. Run the Python pipeline tests from the repository root with `python -m unittest discover -s tests -v`.
