import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { PGlite } from "../../../../FilingSignal-Debug-8fe1ad7/phase4/vendor/pglite/package/dist/index.js";
import {
  enqueueCompanyInvestigations,
  enqueueInvestigationJob,
  importRecoveryTicketsForCompany,
  readCompanyInvestigationDetail,
  readCompanyInvestigations,
  readInvestigationDetail,
  readInvestigations,
  requireAdmin,
  requireAuthenticatedUser,
  submitExceptionDispute,
} from "../lib/investigations.server.mjs";
import { POST as disputePost } from "../app/api/investigations/[id]/dispute/route.ts";
import { POST as companyTriggerPost } from "../app/api/investigations/companies/[cik]/trigger/route.ts";
import { GET as companiesGet } from "../app/api/investigations/companies/route.ts";
import { GET as listGet } from "../app/api/investigations/route.ts";
import { GET as detailGet } from "../app/api/investigations/[id]/route.ts";
import { POST as decisionPost } from "../app/api/investigations/[id]/decision/route.ts";
import { POST as triggerPost } from "../app/api/investigations/trigger/route.ts";

const REPO_ROOT = path.resolve(process.cwd(), "..");

test("Investigation Center reads exceptions, evidence, resolutions and audit_history from isolated PGlite", async () => {
  const db = new PGlite();
  try {
    const baseSql = fs.readFileSync(path.join(REPO_ROOT, "sql", "migrations.sql"), "utf8");
    const cqfStart = baseSql.indexOf("CREATE TABLE IF NOT EXISTS public.company_quarterly_facts");
    const cqfEnd = baseSql.indexOf("CREATE TABLE IF NOT EXISTS public.company_filing_versions");
    await db.exec(baseSql.slice(cqfStart, cqfEnd));
    const overlaySql = fs.readFileSync(path.join(REPO_ROOT, "sql", "exception_workflow_migrations.sql"), "utf8");
    await db.exec(overlaySql);

    await db.exec(`
      INSERT INTO public.company_quarterly_facts (
        cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
        accession, filing_date, filing_url, cash_usd_m, current_debt_usd_m,
        data_status, source_mode, source_run_id
      ) VALUES
      ('0000037996', 'FORD MOTOR CO', '3711', 'Motor Vehicles', 2026, 1, '2026-03-31',
       '0000037996-26-000086', '2026-04-30', 'https://sec.gov/f', 17649, NULL, 'review', 'company_ingest', 48440106927),
      ('0000075362', 'PACCAR INC', '3711', 'Motor Vehicles', 2025, 4, '2025-12-31',
       '0001193125-26-057025', '2026-02-18', 'https://sec.gov/p', 6307.9, NULL, 'review', 'sector_fsds', 47926007422);

      INSERT INTO public.exceptions (cik, accession, fiscal_year, fiscal_quarter, period_end, metric, scope, source_run_id, investigation_status)
      VALUES
      ('0000037996', '0000037996-26-000086', 2026, 1, '2026-03-31', 'current_debt_usd_m', 'consolidated', 48440106927, 'awaiting_approval'),
      ('0000075362', '0001193125-26-057025', 2025, 4, '2025-12-31', 'current_debt_usd_m', 'consolidated', 47926007422, 'abstained');

      INSERT INTO public.evidence (exception_id, evidence_id, cik, accession, period_end, concept, taxonomy_version, dimensions, value, source_ref)
      VALUES (1, 'ev-ford-1', '0000037996', '0000037996-26-000086', '2026-03-31', 'DebtCurrent', 'us-gaap/2025', 'BusinessSegments=FordCredit;', 47523000000, 'sector-march-reconstruction#0000037996-26-000086');

      INSERT INTO public.resolutions (exception_id, idempotency_key, resolution_path, proposal_status, proposed_value_usd_m, verified_value_usd_m, verification_decision, reconciliation_basis, approval_status)
      VALUES (1, 'idem-ford-1', 'deterministic_only', 'deterministic_resolved', 50791, 50791, 'accept_deterministic', 'segment_partition_debt', 'pending_human_approval');

      INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
      VALUES (1, 1, 'proposal_verified_awaiting_approval', 'dagster_investigation', '{"value_usd_m":"50791"}'::jsonb);
    `);

    const all = await readInvestigations("pglite://isolated", {}, db);
    assert.equal(all.length, 2);

    const fordOnly = await readInvestigations("pglite://isolated", { company: "FORD", quarter: "1", status: "awaiting_approval", metric: "current_debt_usd_m" }, db);
    assert.equal(fordOnly.length, 1);
    assert.equal(fordOnly[0].company, "FORD MOTOR CO");
    assert.equal(fordOnly[0].original_value_usd_m, null);
    assert.equal(Number(fordOnly[0].verified_value_usd_m), 50791);
    assert.match(fordOnly[0].filing_url, /sec\.gov\/Archives\/edgar\/data\/37996/);

    const detail = await readInvestigationDetail("pglite://isolated", fordOnly[0].id, db);
    assert.equal(detail.evidence.length, 1);
    assert.equal(detail.resolutions.length, 1);
    assert.equal(detail.audit_history.length, 1);
    assert.equal(detail.audit_history[0].event_type, "proposal_verified_awaiting_approval");

    const j1 = await enqueueInvestigationJob(
      "pglite://isolated",
      { cik: "37996", accession: "0000037996-26-000086", period_end: "2026-03-31", metric: "current_debt_usd_m", quarter: 1, requestedBy: "admin" },
      db
    );
    assert.equal(j1.deduplicated, false);
    assert.equal(j1.status, "queued");
    const j2 = await enqueueInvestigationJob(
      "pglite://isolated",
      { cik: "37996", accession: "0000037996-26-000086", period_end: "2026-03-31", metric: "current_debt_usd_m", quarter: 1, requestedBy: "admin" },
      db
    );
    assert.equal(j2.deduplicated, true);
    assert.equal(j2.job_id, j1.job_id);
  } finally {
    await db.close();
  }
});

test("Investigation API routes enforce validation, server-side DB config and admin auth", async () => {
  delete process.env.INVESTIGATION_DB_URL;
  delete process.env.NEON_DATABASE_URL;
  delete process.env.INVESTIGATION_ADMIN_TOKEN;

  const unconfigured = await listGet(new Request("http://localhost/api/investigations"));
  assert.equal(unconfigured.status, 200);
  assert.equal((await unconfigured.json()).source, "unconfigured");

  const badId = await detailGet(new Request("http://localhost/api/investigations/abc"), { params: Promise.resolve({ id: "abc" }) });
  assert.equal(badId.status, 400);

  const unauthDecision = await decisionPost(
    new Request("http://localhost/api/investigations/1/decision", { method: "POST", body: "{}" }),
    { params: Promise.resolve({ id: "1" }) }
  );
  assert.equal(unauthDecision.status, 401);

  const unauthTrigger = await triggerPost(
    new Request("http://localhost/api/investigations/trigger", { method: "POST", body: "{}" })
  );
  assert.equal(unauthTrigger.status, 401);

  process.env.INVESTIGATION_ADMIN_TOKEN = "secret-admin-tok";
  const okAdmin = await requireAdmin(
    new Request("http://localhost/api/investigations/1/decision", {
      method: "POST",
      headers: { "x-admin-token": "secret-admin-tok" },
    })
  );
  assert.equal(okAdmin.ok, true);
  assert.equal(okAdmin.actor, "admin-token");
  delete process.env.INVESTIGATION_ADMIN_TOKEN;
});

test("Authenticated non-admin disputes succeed while admin actions reject non-admins, with abuse prevention", async () => {
  const prevAdmins = process.env.INVESTIGATION_ADMIN_EMAILS;
  const prevDb = process.env.INVESTIGATION_DB_URL;
  process.env.INVESTIGATION_ADMIN_EMAILS = "admin@creditscope.test";
  process.env.INVESTIGATION_DB_URL = "postgres://127.0.0.1:5432/unused";
  try {
    const nonAdminReq = new Request("http://localhost/api/investigations/1/dispute", {
      method: "POST",
      headers: {
        "oai-authenticated-user-email": "analyst@creditscope.test",
        "oai-authenticated-user-id": "user-123",
      },
    });
    const authUser = await requireAuthenticatedUser(nonAdminReq);
    assert.equal(authUser.ok, true);
    assert.equal(authUser.actor, "analyst@creditscope.test");

    const adminCheck = await requireAdmin(nonAdminReq);
    assert.equal(adminCheck.ok, false);
    assert.equal(adminCheck.status, 403);

    const longRes = await disputePost(
      new Request("http://localhost/api/investigations/1/dispute", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "oai-authenticated-user-email": "analyst@creditscope.test",
          "oai-authenticated-user-id": "user-123",
        },
        body: JSON.stringify({ reason: "x".repeat(2001), supporting_evidence_refs: ["ev1"] }),
      }),
      { params: Promise.resolve({ id: "1" }) }
    );
    assert.equal(longRes.status, 400);

    const db = new PGlite();
    await db.exec(
      "CREATE TABLE IF NOT EXISTS public.company_quarterly_facts (cik text, accession text, fiscal_year integer, fiscal_quarter integer, period_end date, source_run_id bigint);" +
      "CREATE TABLE IF NOT EXISTS public.exceptions (id bigserial PRIMARY KEY, cik text, accession text, fiscal_year integer, fiscal_quarter integer, period_end date, metric text, scope text DEFAULT 'consolidated', source_run_id bigint, investigation_status text DEFAULT 'open', created_at timestamptz DEFAULT now(), updated_at timestamptz DEFAULT now(), UNIQUE (cik, accession, period_end, metric, scope));" +
      "CREATE TABLE IF NOT EXISTS public.resolutions (id bigserial PRIMARY KEY);" +
      "CREATE TABLE IF NOT EXISTS public.investigation_jobs (id bigserial PRIMARY KEY, exception_id bigint, status text, worker_id text, claim_token text, attempt_count integer DEFAULT 0, max_attempts integer DEFAULT 3, next_attempt_at timestamptz, dagster_run_id text, failure_reason text DEFAULT '', requested_by text, created_at timestamptz DEFAULT now(), updated_at timestamptz DEFAULT now());" +
      "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_active ON public.investigation_jobs (exception_id) WHERE status IN ('queued', 'claimed');" +
      "CREATE TABLE IF NOT EXISTS public.exception_disputes (id bigserial PRIMARY KEY, exception_id bigint, resolution_id bigint, parent_id bigint, author_email text, reason text, supporting_evidence_refs jsonb, status text, created_at timestamptz DEFAULT now());" +
      "CREATE TABLE IF NOT EXISTS public.audit_history (id bigserial PRIMARY KEY, exception_id bigint, resolution_id bigint, event_type text, actor text, payload jsonb, created_at timestamptz DEFAULT now());" +
      "INSERT INTO public.exceptions (cik, accession, fiscal_quarter, period_end, metric) VALUES ('0000037996', '0000037996-26-000086', 1, '2026-03-31', 'current_debt_usd_m');"
    );
    const poolAdapter = { query: (sql, params) => db.query(sql, params) };
    const first = await submitExceptionDispute(null, {
      exceptionId: 1,
      authorEmail: "anonymous-visitor",
      reason: "Check Note 9 maturity table",
      supportingEvidenceRefs: [],
    }, poolAdapter);
    assert.equal(first.deduplicated, undefined);

    const dup = await submitExceptionDispute(null, {
      exceptionId: 1,
      authorEmail: "anonymous-visitor",
      reason: "Check Note 9 maturity table",
      supportingEvidenceRefs: [],
    }, poolAdapter);
    assert.equal(dup.deduplicated, true);
    assert.equal(dup.dispute.id, first.dispute.id);

    await submitExceptionDispute(null, { exceptionId: 1, authorEmail: "anonymous-visitor", reason: "Second comment", supportingEvidenceRefs: [] }, poolAdapter);
    await submitExceptionDispute(null, { exceptionId: 1, authorEmail: "anonymous-visitor", reason: "Third comment", supportingEvidenceRefs: [] }, poolAdapter);
    await assert.rejects(
      () => submitExceptionDispute(null, { exceptionId: 1, authorEmail: "anonymous-visitor", reason: "Fourth comment", supportingEvidenceRefs: [] }, poolAdapter),
      (err) => err?.statusCode === 429
    );
    await db.close();
  } finally {
    if (prevAdmins === undefined) delete process.env.INVESTIGATION_ADMIN_EMAILS;
    else process.env.INVESTIGATION_ADMIN_EMAILS = prevAdmins;
    if (prevDb === undefined) delete process.env.INVESTIGATION_DB_URL;
    else process.env.INVESTIGATION_DB_URL = prevDb;
  }
});

test("Company-level aggregation, recovery queue import, filtering and admin trigger", async () => {
  const db = new PGlite();
  await db.exec(
    "CREATE TABLE public.company_quarterly_facts (cik text, company text, sic text, industry text, fiscal_year integer, fiscal_quarter integer, period_end date, accession text, current_debt_usd_m numeric, capex_ytd_usd_m numeric, data_status text, source_run_id bigint);" +
    "CREATE TABLE public.sector_audit_queue (id bigserial PRIMARY KEY, sic text, cik text, company text, accession text, period_end date, field text, filing_url text, review text, next_step text, loaded_at timestamptz DEFAULT now());" +
    "CREATE TABLE public.exceptions (id bigserial PRIMARY KEY, cik text, accession text, fiscal_year integer, fiscal_quarter integer, period_end date, metric text, scope text DEFAULT 'consolidated', source_run_id bigint, investigation_status text DEFAULT 'open', created_at timestamptz DEFAULT now(), updated_at timestamptz DEFAULT now(), UNIQUE (cik, accession, period_end, metric, scope));" +
    "CREATE TABLE public.resolutions (id bigserial PRIMARY KEY, exception_id bigint, resolution_path text, proposal_status text, proposed_value_usd_m numeric, verified_value_usd_m numeric, verification_decision text, reconciliation_basis text, explanation text, rule_id text, rule_version text, calculation_trace jsonb, partial_resolution jsonb, approval_status text, reviewed_by text, reviewed_at timestamptz, created_at timestamptz DEFAULT now());" +
    "CREATE TABLE public.investigation_jobs (id bigserial PRIMARY KEY, exception_id bigint, status text, worker_id text, claim_token text, attempt_count integer DEFAULT 0, max_attempts integer DEFAULT 3, next_attempt_at timestamptz, dagster_run_id text, failure_reason text DEFAULT '', requested_by text, created_at timestamptz DEFAULT now(), updated_at timestamptz DEFAULT now());" +
    "CREATE UNIQUE INDEX idx_jobs_active ON public.investigation_jobs (exception_id) WHERE status IN ('queued', 'claimed');" +
    "CREATE TABLE public.evidence (id bigserial PRIMARY KEY, exception_id bigint, evidence_id text, concept text, value numeric, unit text, conflict boolean, source_ref text);" +
    "CREATE TABLE public.audit_history (id bigserial PRIMARY KEY, exception_id bigint, resolution_id bigint, event_type text, actor text, payload jsonb, created_at timestamptz DEFAULT now());" +
    "CREATE TABLE public.exception_disputes (id bigserial PRIMARY KEY, exception_id bigint, resolution_id bigint, parent_id bigint, author_email text, reason text, supporting_evidence_refs jsonb, status text, created_at timestamptz DEFAULT now());" +
    "INSERT INTO public.company_quarterly_facts VALUES ('0000037996', 'FORD MOTOR CO', '3711', 'MOTOR VEHICLES', 2026, 1, '2026-03-31', '0000037996-26-000086', NULL, 100, 'review', 100);" +
    "INSERT INTO public.company_quarterly_facts VALUES ('0000037996', 'FORD MOTOR CO', '3711', 'MOTOR VEHICLES', 2026, 2, '2026-06-30', '0000037996-26-000156', NULL, 200, 'review', 100);" +
    "INSERT INTO public.company_quarterly_facts VALUES ('0001534701', 'PHILLIPS 66', '2911', 'PETROLEUM REFINING', 2025, 4, '2025-12-31', '0001534701-26-000006', 1038, NULL, 'review', 100);" +
    "INSERT INTO public.exceptions (cik, accession, fiscal_year, fiscal_quarter, period_end, metric, source_run_id, investigation_status) VALUES ('0000037996', '0000037996-26-000086', 2026, 1, '2026-03-31', 'current_debt_usd_m', 100, 'approved');" +
    "INSERT INTO public.sector_audit_queue (cik, company, accession, period_end, field, filing_url, review, next_step) VALUES ('0000037996', 'FORD MOTOR CO', '0000037996-26-000156', '2026-06-30', 'current_debt_usd_m', 'https://www.sec.gov/f2', 'missing debt', 'review');" +
    "INSERT INTO public.sector_audit_queue (cik, company, accession, period_end, field, filing_url, review, next_step) VALUES ('0001534701', 'PHILLIPS 66', '0001534701-26-000006', '2025-12-31', 'capex_ytd_usd_m', 'https://www.sec.gov/p1', 'missing capex', 'review');"
  );
  const poolAdapter = { query: (sql, params) => db.query(sql, params) };

  const all = await readCompanyInvestigations(null, {}, poolAdapter);
  assert.equal(all.companies.length, 2);
  const ford = all.companies.find((c) => c.cik === "0000037996");
  assert.equal(ford.total_issues, 2);
  assert.equal(ford.resolved_count, 1);
  assert.equal(ford.pending_count, 1);
  assert.equal(ford.recovery_queue_count, 1);

  const bySector = await readCompanyInvestigations(null, { sector: "2911" }, poolAdapter);
  assert.equal(bySector.companies.length, 1);
  assert.equal(bySector.companies[0].cik, "0001534701");

  const detail = await readCompanyInvestigationDetail(null, "37996", poolAdapter);
  assert.equal(detail.exceptions.length, 1);
  assert.equal(detail.recovery_items.length, 1);

  // Separate ticket creation from job execution
  const imp = await importRecoveryTicketsForCompany(null, { cik: "37996" }, poolAdapter);
  assert.equal(imp.imported, 1);
  const jobsBefore = await db.query("SELECT COUNT(*)::int AS cnt FROM public.investigation_jobs");
  assert.equal(jobsBefore.rows[0].cnt, 0);

  // Enqueue company investigation jobs in controlled batch
  const enq = await enqueueCompanyInvestigations(null, { cik: "37996", maxJobs: 5 }, poolAdapter);
  assert.equal(enq.jobs_enqueued, 1);

  // Admin authorization enforced on company trigger route and admin visibility flag
  const prevDb = process.env.INVESTIGATION_DB_URL;
  const prevTok = process.env.INVESTIGATION_ADMIN_TOKEN;
  delete process.env.INVESTIGATION_DB_URL;
  process.env.INVESTIGATION_ADMIN_TOKEN = "adm-secret";
  try {
    const anonCompanies = await (await companiesGet(new Request("http://localhost/api/investigations/companies"))).json();
    assert.equal(anonCompanies.is_admin, false);
    const adminCompanies = await (await companiesGet(new Request("http://localhost/api/investigations/companies", {
      headers: { "x-admin-token": "adm-secret" },
    }))).json();
    assert.equal(adminCompanies.is_admin, true);
  } finally {
    if (prevDb === undefined) delete process.env.INVESTIGATION_DB_URL;
    else process.env.INVESTIGATION_DB_URL = prevDb;
    if (prevTok === undefined) delete process.env.INVESTIGATION_ADMIN_TOKEN;
    else process.env.INVESTIGATION_ADMIN_TOKEN = prevTok;
  }

  const unauthTrigger = await companyTriggerPost(
    new Request("http://localhost/api/investigations/companies/37996/trigger", { method: "POST" }),
    { params: Promise.resolve({ cik: "37996" }) }
  );
  assert.equal(unauthTrigger.status, 401);

  // Granular status counts: abstained & verification-rejected must NOT be counted in pending_count
  await db.exec(
    "INSERT INTO public.exceptions (cik, accession, fiscal_year, fiscal_quarter, period_end, metric, source_run_id, investigation_status) VALUES ('0001534701', '0001534701-24-000104', 2024, 1, '2024-03-31', 'capex_ytd_usd_m', 100, 'open');" +
    "INSERT INTO public.resolutions (exception_id, approval_status) SELECT id, 'rejected' FROM public.exceptions WHERE accession = '0001534701-24-000104';" +
    "INSERT INTO public.exceptions (cik, accession, fiscal_year, fiscal_quarter, period_end, metric, source_run_id, investigation_status) VALUES ('0001534701', '0001534701-25-000006', 2025, 1, '2025-03-31', 'capex_ytd_usd_m', 100, 'abstained');"
  );
  const psxAll = await readCompanyInvestigations(null, { company: "PHILLIPS" }, poolAdapter);
  assert.equal(psxAll.companies[0].rejected_count, 1);
  assert.equal(psxAll.companies[0].insufficient_evidence_count, 1);
  assert.equal(psxAll.companies[0].pending_count, 1); // only the un-imported recovery_queue item
  const psxRej = await readCompanyInvestigations(null, { status: "verification_rejected" }, poolAdapter);
  assert.equal(psxRej.companies.length, 1);
  const psxInsuff = await readCompanyInvestigations(null, { status: "insufficient_evidence" }, poolAdapter);
  assert.equal(psxInsuff.companies.length, 1);

  await db.close();
});
