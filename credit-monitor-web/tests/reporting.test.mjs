import assert from "node:assert/strict";
import test from "node:test";
import { GET } from "../app/api/financials/route.ts";
import { GET as auditGet } from "../app/api/audit/[accession]/route.ts";
import { GET as pbidsGet } from "../app/api/powerbi/pbids/route.ts";
import { POST as ingestCompanyPost } from "../app/api/ingest/company/route.ts";
import { POST as ingestSectorPost } from "../app/api/ingest/sector/route.ts";
import {
  buildDashboardReportHtml,
  buildReviewMemoMarkdown,
  companies,
  csvText,
  effectiveLiquidity,
  liquidityChanges,
  money,
  normalizeRows,
  quarterReviewChanges,
  screeningPeriodKey,
  screeningRuleLabels,
  signals,
  topDashboardCompanies,
} from "../lib/financials.ts";

test("reporting route requires a connection or explicitly selected preview", async () => {
  delete process.env.NEON_DATABASE_URL;
  delete process.env.SEC_SNAPSHOT_PREVIEW;
  assert.equal((await GET()).status, 503);
  process.env.SEC_SNAPSHOT_PREVIEW = "1";
  const response = await GET();
  assert.equal(response.status, 200);
  const data = await response.json();
  assert.equal(data.source, "snapshot");
  assert.equal(data.rows.length, 300);
  assert.equal(companies(data.rows).length, 16);
  assert.equal(data.rows.filter(r => r.data_status === "review").length, 129);
  const missing = data.rows.find(r => r.current_debt_usd_m === null);
  assert.equal(money(missing.current_debt_usd_m), "Unavailable");
  assert.notEqual(money(0), money(null));
  assert.throws(() => normalizeRows([{ ...missing, filing_url: "https://example.com" }]));
  process.env.NEON_DATABASE_URL = "invalid";
  assert.equal((await GET()).status, 503);
});

test("screening handles threshold equality and missing comparative quarters", () => {
  const current = { cik: "1", fiscal_year: 2025, fiscal_quarter: 1, cash_usd_m: 80,
    cash_to_current_debt: null, ocf_quarter_usd_m: -2, cash_basis: "cash_and_equivalents", ocf_basis: "ocf_total" };
  const yearAgo = { ...current, fiscal_year: 2024, cash_usd_m: 100 };
  const previous = { ...yearAgo, fiscal_quarter: 4 };
  const rules = { cashDecline: 20, coverage: 1 };
  assert.deepEqual(signals(current, [current], rules), []);
  assert.deepEqual(signals(current, [yearAgo, previous], rules).map(s => s.kind), ["cash","cashflow"]);
});

test("CSV keeps nulls empty, actual zeros numeric and filing notes quoted", () => {
  assert.equal(csvText([{cash:null, debt:0, note:'a,"b"', value:-1}]),
    '"cash","debt","note","value"\r\n"","0","a,""b""","-1"');
});

test("custom screening uses the exact issuer and quarter, preserves zero, and honors comparisons", () => {
  const row = { cik: "0000000001", fiscal_year: 2025, fiscal_quarter: 1,
    period_end: "2025-03-31", free_cash_flow_usd_m: -20, ocf_quarter_usd_m: -2,
    ocf_basis: "ocf_total", capex_basis: "capex_ppe" };
  const rules = {
    cashDecline: 20, coverage: 1,
    cashEnabled: false, coverageEnabled: false, ocfEnabled: false,
    custom: [
      { id: "fcf", metric: "fcf", operator: "lt", threshold: 0 },
      { id: "manual", metric: "interest", operator: "lte", threshold: 0 },
      { id: "strict", metric: "interest", operator: "lt", threshold: 0 },
    ],
    metrics: [{ id: "interest", label: "Interest coverage", unit: "×",
      values: { [screeningPeriodKey(row)]: 0 } }],
  };
  const active = signals(row, [], rules);
  assert.deepEqual(active.map((signal) => signal.kind), ["custom-fcf", "custom-manual"]);
  assert.match(active[1].detail, /was 0 ×.*user-entered/);
  assert.deepEqual(signals({ ...row, cik: "0000000002" }, [], rules).map(s => s.kind), ["custom-fcf"]);
  assert.deepEqual(signals({ ...row, fiscal_quarter: 2, free_cash_flow_usd_m: null }, [], rules), []);
  assert.deepEqual(screeningRuleLabels(rules), ["Quarterly free cash flow < 0 USD millions", "Interest coverage ≤ 0 ×", "Interest coverage < 0 ×"]);
});

test("an edited cash-flow streak requires consecutive quarters across fiscal years", () => {
  const row = { cik: "1", fiscal_year: 2025, fiscal_quarter: 1, ocf_quarter_usd_m: -2, ocf_basis: "ocf_total" };
  const prior = { ...row, fiscal_year: 2024, fiscal_quarter: 4 };
  const third = { ...prior, fiscal_quarter: 3 };
  const rules = { cashDecline: 20, coverage: 1, ocfQuarters: 3 };
  assert.deepEqual(signals(row, [row, prior], rules), []);
  assert.equal(signals(row, [row, prior, third], rules)[0].kind, "cashflow");
  assert.deepEqual(signals(row, [row, third], rules), []);
  assert.deepEqual(signals(row, [prior, { ...third, ocf_basis: "ocf_continuing_ops" }], rules), []);
});

test("overview ranks at most eight companies on their latest observation in the selected metric", () => {
  const latest = Array.from({ length: 10 }, (_, i) => ({
    cik: String(i), company: `Company ${i}`, period_end: "2025-12-31",
    cash_usd_m: i, free_cash_flow_usd_m: -i,
    cash_basis: "cash_and_equivalents", ocf_basis: "ocf_total", capex_basis: "capex_ppe",
  }));
  const older = { ...latest[0], period_end: "2025-09-30", cash_usd_m: 100 };
  const missing = { ...latest[9], cash_usd_m: null };
  const rows = companies([older, ...latest.slice(0, 9), missing]);
  const cash = topDashboardCompanies(rows, "cash_usd_m", false);
  assert.deepEqual(cash.map(({ value }) => value), [8, 7, 6, 5, 4, 3, 2, 1]);
  const fcf = topDashboardCompanies(rows, "free_cash_flow_usd_m", false);
  assert.deepEqual(fcf.map(({ row }) => row.cik), ["0", "1", "2", "3", "4", "5", "6", "7"]);
  assert.equal(topDashboardCompanies([...rows, { ...latest[9], cik: "11", cash_usd_m: 999,
    cash_basis: "cash_excl_time_deposits" }], "cash_usd_m", false)[0].value, 8);
});

test("a newly triggered flag requires a comparable prior-quarter result", () => {
  const prior = { cik: "1", fiscal_year: 2024, fiscal_quarter: 4, cash_to_current_debt: 1.1,
    cash_basis: "cash_and_equivalents", debt_basis: "consolidated_current_debt", data_status: "complete" };
  const latest = { ...prior, fiscal_year: 2025, fiscal_quarter: 1, cash_to_current_debt: 0.7,
    data_status: "review" };
  const rules = { cashDecline: 20, coverage: 1 };
  const changed = quarterReviewChanges(latest, [prior], rules);
  assert.equal(changed.mappingNew, true);
  assert.equal(changed.signals[0].isNew, true);
  for (const previous of [{ ...prior, cash_to_current_debt: 0.8 }, { ...prior, cash_to_current_debt: null },
    { ...prior, cash_basis: "cash_excl_time_deposits" }]) {
    assert.equal(quarterReviewChanges(latest, [previous], rules).signals[0].isNew, false);
  }
  assert.equal(quarterReviewChanges(latest, [], rules).mappingNew, false);
});

test("watchlist normalization, captive strip, basis change guard, and memo export", () => {
  const [r1, r2] = normalizeRows([
    {
      cik: "0000037996",
      company: "FORD MOTOR CO",
      sic: "3711",
      industry: "MOTOR VEHICLES",
      fiscal_year: 2025,
      fiscal_quarter: 1,
      period_end: "2025-03-31",
      accession: "0000037996-25-000010",
      filing_date: "2025-04-30",
      filing_url: "https://www.sec.gov/Archives/edgar/data/37996/000003799625000010/0000037996-25-000010-index.html",
      cash_usd_m: 20000,
      current_debt_usd_m: 50000,
      cash_to_current_debt: 0.4,
      industrial_current_debt_usd_m: 2000,
      captive_finance_current_debt_usd_m: 48000,
      cash_basis: "cash_and_equivalents",
      debt_basis: "segment_partition_debt",
      data_status: "complete",
    },
    {
      cik: "0000037996",
      company: "FORD MOTOR CO",
      sic: "3711",
      industry: "MOTOR VEHICLES",
      fiscal_year: 2025,
      fiscal_quarter: 2,
      period_end: "2025-06-30",
      accession: "0000037996-25-000020",
      filing_date: "2025-07-30",
      filing_url: "https://www.sec.gov/Archives/edgar/data/37996/000003799625000020/0000037996-25-000020-index.html",
      cash_usd_m: 22000,
      current_debt_usd_m: 51000,
      cash_to_current_debt: 0.4313,
      industrial_current_debt_usd_m: 2000,
      captive_finance_current_debt_usd_m: 49000,
      cash_basis: "cash_excl_time_deposits",
      debt_basis: "segment_partition_debt",
      data_status: "complete",
    },
  ]);
  assert.equal(r1.revenue_rank, null);
  assert.equal(r1.filing_lag_days, 30);
  // Missing industrial cash must NOT fall back to consolidated cash when stripping captive finance.
  const strippedPartial = effectiveLiquidity(r1, true);
  assert.equal(strippedPartial.stripped, true);
  assert.equal(strippedPartial.cash, null);
  assert.equal(strippedPartial.debt, 2000);
  assert.equal(strippedPartial.coverage, null);

  const [withIndCash] = normalizeRows([
    {
      ...r1,
      industrial_cash_usd_m: 15000,
      capex_source_accession: "0000037996-26-000010",
      capex_source_filing_date: "2026-02-15",
      capex_source_url:
        "https://www.sec.gov/Archives/edgar/data/37996/000003799626000010/0000037996-26-000010-index.html",
    },
  ]);
  const strippedFull = effectiveLiquidity(withIndCash, true);
  assert.equal(strippedFull.stripped, true);
  assert.equal(strippedFull.cash, 15000);
  assert.equal(strippedFull.debt, 2000);
  assert.equal(strippedFull.coverage, 7.5);
  const compMemo = buildReviewMemoMarkdown(withIndCash, [withIndCash], { cashDecline: 20, coverage: 1 });
  assert.match(compMemo, /0000037996-26-000010/);
  assert.match(compMemo, /2026-02-15/);

  const changes = liquidityChanges(r2, [r1, r2]);
  assert.equal(changes.qoq.basisMismatch, true);
  assert.equal(changes.qoq.pct, null);

  const memo = buildReviewMemoMarkdown(r1, [r1, r2], { cashDecline: 20, coverage: 1 });
  assert.match(memo, /FORD MOTOR CO/);
  assert.match(memo, /segment_partition_debt/);

  const html = buildDashboardReportHtml({
    rows: [r1, r2],
    allRows: [r1, r2],
    latest: [r2],
    rules: { cashDecline: 20, coverage: 1 },
    stripCaptive: true,
    start: 2025,
    end: 2025,
    source: "neon",
  });
  assert.match(html, /CreditScope Financial Monitor Report/);
  assert.match(html, /Ford Motor/);
  assert.match(html, /Industrial-only liquidity active/);
});

test("audit and ingest API routes enforce strict input validation", async () => {
  delete process.env.NEON_DATABASE_URL;
  const badAudit = await auditGet(new Request("http://localhost/api/audit/bad"), {
    params: Promise.resolve({ accession: "bad" }),
  });
  assert.equal(badAudit.status, 400);

  const okAudit = await auditGet(new Request("http://localhost/api/audit/0000037996-25-000010"), {
    params: Promise.resolve({ accession: "0000037996-25-000010" }),
  });
  assert.equal(okAudit.status, 200);

  const badCompany = await ingestCompanyPost(
    new Request("http://localhost/api/ingest/company", {
      method: "POST",
      body: JSON.stringify({ cik: "abc" }),
    })
  );
  assert.equal(badCompany.status, 400);

  const badSector = await ingestSectorPost(
    new Request("http://localhost/api/ingest/sector", {
      method: "POST",
      body: JSON.stringify({ industries: "3711", top_n: 25 }),
    })
  );
  assert.equal(badSector.status, 400);

  delete process.env.NEON_DATABASE_URL;
  assert.equal((await pbidsGet(new Request("http://localhost/api/powerbi/pbids"))).status, 503);
  process.env.NEON_DATABASE_URL = "postgresql://secret_user:secret_pass@ep-demo.us-east-2.aws.neon.tech/neondb?sslmode=require";
  const pbidsRes = await pbidsGet(new Request("http://localhost/api/powerbi/pbids"));
  assert.equal(pbidsRes.status, 200);
  const pbidsText = await pbidsRes.text();
  assert.ok(!pbidsText.includes("secret_user") && !pbidsText.includes("secret_pass"));
  const pbidsJson = JSON.parse(pbidsText);
  assert.equal(pbidsJson.connections[0].details.protocol, "postgresql");
  assert.equal(pbidsJson.connections[0].details.address.server, "ep-demo.us-east-2.aws.neon.tech");
  assert.equal(pbidsJson.connections[0].details.address.database, "neondb");
});
