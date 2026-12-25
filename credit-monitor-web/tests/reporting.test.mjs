import assert from "node:assert/strict";
import test from "node:test";
import pg from "pg";
import { GET } from "../app/api/financials/route.ts";
import { GET as auditGet } from "../app/api/audit/[accession]/route.ts";
import { GET as sectorsGet } from "../app/api/sectors/route.ts";
import { GET as pbidsGet } from "../app/api/powerbi/pbids/route.ts";
import { POST as ingestCompanyPost } from "../app/api/ingest/company/route.ts";
import { POST as ingestSectorPost } from "../app/api/ingest/sector/route.ts";
import { hasRequestedCoverage } from "../lib/ingest.server.ts";
import { readReportingView } from "../lib/reporting.server.mjs";
import { projectCashShortfall } from "../lib/stress.ts";
import {
  buildDashboardReportHtml,
  buildReviewMemoMarkdown,
  companies,
  companyRangeSummary,
  csvText,
  effectiveLiquidity,
  endsBeforeLatestQuarter,
  featuredPeers,
  coverageUpperFence,
  reportingCoverage,
  rankedPeerRows,
  liquidityChanges,
  money,
  normalizeRows,
  quarterReviewChanges,
  screeningPeriodKey,
  screeningRuleLabels,
  signals,
} from "../lib/financials.ts";

test("reporting route requires a connection or explicitly selected preview", async () => {
  const request = new Request("http://localhost/api/financials");
  delete process.env.NEON_DATABASE_URL;
  delete process.env.SEC_SNAPSHOT_PREVIEW;
  const unavailable = await GET(request);
  assert.equal(unavailable.status, 503);
  assert.equal((await unavailable.json()).error, "Financial data is currently unavailable. Try again shortly.");
  process.env.SEC_SNAPSHOT_PREVIEW = "1";
  const response = await GET(request);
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
  assert.equal((await GET(request)).status, 503);
});

test("point-in-time requests reject invalid dates and require filing history", async () => {
  delete process.env.NEON_DATABASE_URL;
  const request = (cutoff) => new Request(`http://localhost/api/financials?as_of=${cutoff}`);
  assert.equal((await GET(request("2025-02-30"))).status, 400);
  assert.equal((await GET(request("2025-02-28"))).status, 503);
});

test("industry lookup uses the SEC directory and does not offer preset industries on failure", async (t) => {
  const previousAgent = process.env.SEC_USER_AGENT;
  t.after(() => {
    if (previousAgent === undefined) delete process.env.SEC_USER_AGENT;
    else process.env.SEC_USER_AGENT = previousAgent;
  });
  process.env.SEC_USER_AGENT = "CreditScope tests test@example.com";
  const secFetch = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 403 }));
  const request = new Request("https://example.com/api/sectors?q=semiconductor");
  assert.equal((await sectorsGet(request)).status, 503);
  secFetch.mock.mockImplementation(async () => new Response(
    "<table><tr><td>3674</td><td>Office of Manufacturing</td><td>SEMICONDUCTORS</td></tr></table>"
  ));
  const directory = await (await sectorsGet(request)).json();
  assert.equal(directory.source, "sec");
  assert.deepEqual(directory.items.map((industry) => industry.title), ["Semiconductors"]);
});

test("shortfall uses four consecutive compatible quarters and worsens negative cash flow", () => {
  const values = { cik: "0000000001", cash_usd_m: 10, current_debt_usd_m: 100,
    cash_basis: "cash_and_equivalents", debt_basis: "consolidated_current_debt",
    ocf_basis: "ocf_total", capex_basis: "capex_ppe", ocf_quarter_usd_m: -10,
    capex_quarter_usd_m: 5, data_status: "complete" };
  const latest = { ...values, fiscal_year: 2025, fiscal_quarter: 1 };
  const rows = [2, 3, 4].map((quarter) => ({ ...values, fiscal_year: 2024, fiscal_quarter: quarter })).concat(latest);
  const assumptions = { ocfShockPct: -50, capexFloorPct: 100, rateShockBps: 500, rolloverPct: 80 };
  const result = projectCashShortfall(latest, rows, assumptions);
  assert.equal(result.ttmFcf, -60);
  assert.ok(Math.abs(result.shortfall - 94) < 1e-9);
  assert.ok(Math.abs(result.baselineCash - -70) < 1e-9);
  assert.equal(result.extraInterest, 4);
  assert.deepEqual(result.quarters.map((row) => row.fiscal_quarter), [2, 3, 4, 1]);
  assert.match(projectCashShortfall(latest, rows.slice(1), assumptions).reason, /FY2024 Q2 has no observation/);
  const incompatible = { ...rows[0], capex_basis: "capex_ppe_and_intangibles" };
  const limited = projectCashShortfall(latest, [incompatible, ...rows.slice(1)], assumptions);
  assert.match(limited.reason, /Compatible.*CapEx/);
  assert.equal(limited.evidence, incompatible);
  const missing = projectCashShortfall({ ...latest, cash_usd_m: null, current_debt_usd_m: null }, [
    { ...rows[0], ocf_quarter_usd_m: null, capex_quarter_usd_m: null },
    { ...rows[1], capex_basis: "capex_productive_assets" },
    ...rows.slice(2),
  ], assumptions);
  assert.equal(missing.issues.length, 5);
  assert.match(missing.issues[0].reason, /cash and cash equivalents/);
  assert.match(missing.issues[1].reason, /current debt/);
  assert.equal(missing.issues[2].evidence.fiscal_quarter, 2);
  assert.match(missing.issues[2].reason, /operating cash flow/);
  assert.match(missing.issues[3].reason, /CapEx is missing/);
  assert.match(missing.issues[4].reason, /different or unverified asset category/);
  assert.equal(missing.shortfall, undefined);
  assert.match(projectCashShortfall(latest, [{ ...rows[0], data_status: "review" }, ...rows.slice(1)], assumptions).reason, /review/);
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

test("duplicate requests require every requested quarter, sector and rank", () => {
  const rows = [1, 2, 3, 4].map(fiscal_quarter => ({ sic: "3711", fiscal_year: 2025, fiscal_quarter, revenue_rank: 1 }));
  assert.equal(hasRequestedCoverage(rows, 2025, 2025), true);
  assert.equal(hasRequestedCoverage(rows.slice(0, 3), 2025, 2025), false);
  assert.equal(hasRequestedCoverage(rows, 2024, 2025), false);
  assert.equal(hasRequestedCoverage(rows, 2025, 2025, ["3711"], 1), true);
  assert.equal(hasRequestedCoverage(rows, 2025, 2025, ["3711"], 2), false);
  assert.equal(hasRequestedCoverage(rows, 2025, 2025, ["3711", "2834"], 1), false);
});

test("range coverage distinguishes partial years, missing years and duplicate observations", () => {
  const rows = [
    { cik: "A", fiscal_year: 2024, fiscal_quarter: 4, period_end: "2024-12-31" },
    { cik: "A", fiscal_year: 2025, fiscal_quarter: 1, period_end: "2025-03-31" },
    { cik: "A", fiscal_year: 2025, fiscal_quarter: 1, period_end: "2025-03-31" },
    { cik: "B", fiscal_year: 2025, fiscal_quarter: 2, period_end: "2025-06-30" },
  ];
  assert.match(companyRangeSummary(rows, "A", 2025, 2025), /1 loaded quarter.*Latest period end: 2025-03-31/);
  assert.match(companyRangeSummary(rows, "A", 2024, 2026), /2 loaded quarters.*No data present for FY 2026/);
  assert.match(companyRangeSummary(rows, "A", 2026, 2026), /0 loaded quarters.*No data present for this range/);
  assert.match(companyRangeSummary(rows, "A", 2, 2025), /Choose a valid/);
  assert.match(companyRangeSummary(rows, "A", 2025, 999999999), /Choose a valid/);
});


test("production ingestion dispatches without CAPTCHA and retains the active-run guard", async (t) => {
  const keys = ["NODE_ENV", "GH_TOKEN", "NEON_DATABASE_URL", "SEC_USER_AGENT"];
  const saved = keys.map(key => process.env[key]);
  t.after(() => keys.forEach((key, index) => {
    if (saved[index] === undefined) delete process.env[key];
    else process.env[key] = saved[index];
  }));
  process.env.NODE_ENV = "production";
  process.env.GH_TOKEN = "test-token";
  process.env.NEON_DATABASE_URL = "postgres://example:example@localhost/captcha-removal-test";
  delete process.env.SEC_USER_AGENT;
  let coverage = [];
  t.mock.method(pg.Pool.prototype, "query", async () => ({ rows: coverage }));
  const dispatched = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (options?.method === "POST") {
      assert.match(String(url), /\/actions\/workflows\/.*\/dispatches$/);
      dispatched.push(JSON.parse(options.body));
      return new Response(null, { status: 204 });
    }
    return Response.json({ workflow_runs: [] });
  });
  for (const [post, body] of [
    [ingestCompanyPost, { ciks: ["123", "456", "0000000123"], start_year: 2024, end_year: 2024, recheck: true }],
    [ingestSectorPost, { industries: "3711", top_n: 1, start_year: 2024, end_year: 2024 }],
  ]) {
    if (post === ingestCompanyPost) {
      coverage = [1, 2, 3, 4].map(fiscal_quarter => ({ fiscal_year: 2024, fiscal_quarter }));
      const existing = await post(new Request("http://localhost/api/ingest", { method: "POST", body: JSON.stringify({ cik: "123", start_year: 2024, end_year: 2024 }) }));
      assert.equal((await existing.json()).status, "already_available");
    } else coverage = [];
    const request = () => new Request("http://localhost/api/ingest", { method: "POST", body: JSON.stringify(body) });
    const response = await post(request());
    assert.equal(response.status, 202);
    assert.equal((await response.json()).status, "queued");
    assert.equal((await post(request())).status, 429);
  }
  assert.equal(dispatched.length, 2);
  assert.equal(dispatched[0].inputs.cik, "0000000123,0000000456");
  assert.ok(dispatched.every(({ ref, inputs }) => ref === "main" && inputs.start_year === "2024" && inputs.request_id));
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
    source: "live",
  });
  assert.match(html, /FilingSignal Financial Monitor Report/);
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
  for (const ciks of [[], "123", ["123;echo unsafe"], [123], Array(26).fill("123")]) {
    const response = await ingestCompanyPost(new Request("http://localhost/api/ingest/company", {
      method: "POST", body: JSON.stringify({ ciks, recheck: true }),
    }));
    assert.equal(response.status, 400);
  }
  const unconfirmedBatch = await ingestCompanyPost(new Request("http://localhost/api/ingest/company", {
    method: "POST", body: JSON.stringify({ ciks: ["123", "456"], start_year: 2024, end_year: 2024 }),
  }));
  assert.equal(unconfirmedBatch.status, 400);

  const badSector = await ingestSectorPost(
    new Request("http://localhost/api/ingest/sector", {
      method: "POST",
      body: JSON.stringify({ industries: "3711", top_n: 25 }),
    })
  );
  assert.equal(badSector.status, 400);

  for (const suffix of ["", "?format=pq"]) {
    const response = await pbidsGet(new Request("http://localhost/api/powerbi/pbids" + suffix));
    assert.equal(response.status, 404);
    assert.equal(await response.text(), "");
  }
});

test("public job responses preserve status without GitHub run details", async (t) => {
  const previousToken = process.env.GH_TOKEN;
  process.env.GH_TOKEN = "test-token";
  t.after(() => {
    if (previousToken === undefined) delete process.env.GH_TOKEN;
    else process.env.GH_TOKEN = previousToken;
  });

  const requestId = "Company request 00000000-0000-4000-8000-000000000001";
  const repo = "example-owner/private-repo";
  let failedStep = "Run Python pipeline tests";
  let attempt = 1;
  t.mock.method(globalThis, "fetch", async (url) => String(url).includes("/jobs?")
    ? Response.json({ jobs: [{ steps: [{ name: failedStep, conclusion: "failure", log: repo }] }] })
    : Response.json({
        workflow_runs: [{
          id: 987654321,
          name: repo,
          display_title: requestId,
          path: ".github/workflows/ingest-company-to-neon.yml",
          status: "completed",
          run_attempt: attempt,
          conclusion: "failure",
          html_url: "https://github.com/" + repo + "/actions/runs/987654321",
          actor: { login: "example-owner" },
          created_at: new Date().toISOString(),
        }],
    }));
  const { GET: listJobs } = await import("../app/api/ingest/jobs/route.ts");
  const { GET: pollJob } = await import("../app/api/ingest/jobs/[requestId]/route.ts");
  const history = await (await listJobs()).json();
  const poll = await (await pollJob(new Request("http://localhost"), {
    params: Promise.resolve({ requestId }),
  })).json();

  assert.equal(history.latestRun.failure_reason, "The pipeline tests failed before ingestion started.");
  assert.equal(poll.failure_reason, history.latestRun.failure_reason);
  assert.doesNotMatch(JSON.stringify({ history, poll }), /example-owner|private-repo|html_url|run_id|987654321|actor/);
  attempt = 2;
  failedStep = repo;
  const rerun = await (await listJobs()).json();
  assert.match(rerun.latestRun.failure_reason, /could not be identified/);
  assert.doesNotMatch(JSON.stringify(rerun), /private-repo/);
});

test("ranked peers include newer quarterly facts until their industry has newer rankings", () => {
  const row = (cik, year, rank = null, sic = "one") => ({
    cik, sic, fiscal_year: year, revenue_rank: rank, is_selected: rank != null,
  });
  const historical = row("former", 2024, 1);
  const ranked = row("peer", 2025, 1);
  const newer = row("peer", 2026);
  const otherIndustry = row("other", 2025, 1, "two");
  const otherNewer = row("other", 2026, null, "two");
  const rows = [historical, ranked, newer, row("former", 2026), row("watchlist", 2026),
    row("peer", 2024), row("peer", 2026, null, "changed"), otherIndustry, otherNewer];
  assert.deepEqual(rankedPeerRows(rows), [historical, ranked, newer, otherIndustry, otherNewer]);
  const newRanking = row("replacement", 2026, 1);
  assert.deepEqual(rankedPeerRows([...rows, newRanking]), [historical, ranked, otherIndustry, otherNewer, newRanking]);
  assert.deepEqual(rankedPeerRows([row("watchlist", 2026)]), []);
});

test("coverage and opening peers reflect the loaded observations", () => {
  const observation = (cik, sic, period_end, cash, debt) => ({
    cik, company: cik, sic, period_end, cash_usd_m: cash, current_debt_usd_m: debt,
    cash_to_current_debt: debt > 0 ? cash / debt : null,
    revenue_rank: 1,
  });
  const rows = [
    observation("A", "one", "2025-06-30", 5, 1),
    observation("A", "one", "2025-09-30", 6, 1),
    observation("B", "one", "2025-06-30", 5, 1),
    observation("B", "one", "2025-09-30", 6, 1),
    observation("C", "two", "2025-06-30", 900, 1),
    observation("D", "two", "2025-12-31", 1, 0),
  ];
  const { first, last } = reportingCoverage(rows);
  assert.equal(first.period_end, "2025-06-30");
  assert.equal(last.period_end, "2025-12-31");
  assert.equal(endsBeforeLatestQuarter("2025-09-30", last.period_end), true);
  assert.equal(endsBeforeLatestQuarter("2025-12-27", last.period_end), false);
  assert.deepEqual(featuredPeers(rows, "cash_usd_m", false).map((row) => row.cik), ["A", "B"]);
  const fence = coverageUpperFence(rows, false);
  assert.ok(fence >= 6 && fence < 900);
});

test("readReportingView merges effective overlays into normalizeRows and stress simulation while preserving originals", async () => {
  const mkRow = (q, capexQ, debt, dataStatus = "complete", overlay = false) => ({
    cik: "0000000001",
    company: "OVERLAY TEST CORP",
    sic: "2834",
    industry: "Pharmaceuticals",
    fiscal_year: 2025,
    fiscal_quarter: q,
    ranking_year: 2025,
    revenue_rank: 1,
    period_end: `2025-0${q * 3}-28`,
    accession: `0000000001-25-00000${q}`,
    filing_date: "2025-08-01",
    filing_url: `https://www.sec.gov/Archives/edgar/data/1/00000000012500000${q}/0000000001-25-00000${q}-index.html`,
    cash_usd_m: 100,
    current_debt_usd_m: debt,
    cash_to_current_debt: debt > 0 ? 100 / debt : null,
    ocf_quarter_usd_m: 20,
    capex_quarter_usd_m: capexQ,
    free_cash_flow_usd_m: 20 - capexQ,
    cash_basis: "cash_and_equivalents",
    debt_basis: "consolidated_current_debt",
    ocf_basis: "ocf_total",
    capex_basis: overlay ? "ppe_machinery_equipment_conditional" : "capex_ppe",
    data_status: dataStatus,
    original_current_debt_usd_m: overlay ? null : debt,
    original_capex_quarter_usd_m: overlay ? null : capexQ,
    original_data_status: overlay ? "review" : dataStatus,
    debt_overlay_applied: overlay,
    capex_overlay_applied: overlay,
    overlay_resolution_id: overlay ? 42 : null,
    overlay_reviewed_by: overlay ? "auto_publisher" : null,
  });

  const mockPool = {
    async query(sql) {
      assert.match(sql, /v_effective_company_quarterly_facts/);
      return {
        rows: [
          { observation: mkRow(1, 5, 40) },
          { observation: mkRow(2, 5, 40) },
          { observation: mkRow(3, 5, 40) },
          { observation: mkRow(4, 10, 50, "complete", true) },
        ],
      };
    },
  };

  const rawRows = await readReportingView(null, mockPool);
  const rows = normalizeRows(rawRows);
  assert.equal(rows[3].current_debt_usd_m, 50);
  assert.equal(rows[3].original_current_debt_usd_m, null);
  assert.equal(rows[3].capex_basis, "ppe_machinery_equipment_conditional");
  assert.equal(rows[3].debt_overlay_applied, true);
  assert.equal(rows[3].overlay_resolution_id, 42);

  const stress = projectCashShortfall(rows[3], rows, {
    ocfShockPct: 0,
    capexFloorPct: 100,
    rateShockBps: 0,
    rolloverPct: 100,
  });
  assert.equal(stress.shortfall, 0);
  assert.equal(stress.ttmFcf, 55);

  // Verify fallback to v_watchlist_financials when v_effective_company_quarterly_facts is absent (42P01)
  let calls = 0;
  const fallbackPool = {
    async query() {
      calls += 1;
      if (calls === 1) {
        const err = new Error("relation does not exist");
        err.code = "42P01";
        throw err;
      }
      return { rows: [{ observation: mkRow(1, 5, 40) }] };
    },
  };
  const fallbackRows = await readReportingView(null, fallbackPool);
  assert.equal(fallbackRows.length, 1);
  assert.equal(calls, 2);
});

test("company directory API deduplicates by CIK, computes summary, and falls back cleanly", async (t) => {
  const { readCompanyDirectory } = await import("../lib/reporting.server.mjs");
  const { GET: getCompanies } = await import("../app/api/companies/route.ts");

  let calls = 0;
  const mockPool = {
    async query() {
      calls += 1;
      if (calls === 1) {
        const err = new Error("relation public.company_registry does not exist");
        err.code = "42P01";
        throw err;
      }
      return {
        rows: [
          {
            cik: "0000320193",
            ticker: "",
            company: "Apple Inc.",
            sic: "3571",
            industry: "Electronic Computers",
            gics_sector: "",
            sector_profile: "",
            latest_period_end: "2026-09-26",
            latest_fiscal_year: 2026,
            latest_fiscal_quarter: 4,
            quarter_count: 24,
            review_count: 2,
            is_ranked_peer: false,
            min_year: 2021,
            max_year: 2026,
          },
          {
            cik: "0000037996",
            ticker: "",
            company: "FORD MOTOR CO",
            sic: "3711",
            industry: "Motor Vehicles & Passenger Car Bodies",
            gics_sector: "",
            sector_profile: "",
            latest_period_end: "2026-09-30",
            latest_fiscal_year: 2026,
            latest_fiscal_quarter: 3,
            quarter_count: 23,
            review_count: 0,
            is_ranked_peer: true,
            min_year: 2021,
            max_year: 2026,
          },
        ],
      };
    },
  };

  const dir = await readCompanyDirectory(null, mockPool);
  assert.equal(calls, 2);
  assert.equal(dir.companies.length, 2);
  assert.equal(dir.summary.total_companies, 2);
  assert.equal(dir.summary.total_rows, 47);
  assert.equal(dir.summary.total_review_rows, 2);
  assert.equal(dir.summary.industries.length, 2);

  const prevUrl = process.env.NEON_DATABASE_URL;
  const prevPreview = process.env.SEC_SNAPSHOT_PREVIEW;
  delete process.env.NEON_DATABASE_URL;
  process.env.SEC_SNAPSHOT_PREVIEW = "1";
  t.after(() => {
    if (prevUrl !== undefined) process.env.NEON_DATABASE_URL = prevUrl;
    if (prevPreview === undefined) delete process.env.SEC_SNAPSHOT_PREVIEW;
    else process.env.SEC_SNAPSHOT_PREVIEW = prevPreview;
  });

  const resp = await getCompanies();
  assert.equal(resp.status, 200);
  const body = await resp.json();
  assert.equal(body.source, "snapshot");
  assert.ok(body.companies.length > 0);
  assert.equal(new Set(body.companies.map((c) => c.cik)).size, body.companies.length);
  assert.equal(body.summary.total_companies, body.companies.length);
});
