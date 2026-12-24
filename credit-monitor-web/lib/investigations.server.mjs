import crypto from "node:crypto";
import pg from "pg";

export const REVIEWER_COOKIE_NAME = "filingsignal_reviewer";

function getReviewerSessionSecret() {
  const base =
    process.env.INVESTIGATION_SESSION_SECRET?.trim() ||
    process.env.INVESTIGATION_ADMIN_TOKEN?.trim() ||
    process.env.NEON_DATABASE_URL?.trim() ||
    process.env.INVESTIGATION_DB_URL?.trim() ||
    "filingsignal-local-dev-secret";
  return crypto.createHash("sha256").update(`reviewer-session:${base}`).digest();
}

export function signReviewerCookie(email) {
  const payload = Buffer.from(JSON.stringify({ email: String(email).trim().toLowerCase(), iat: Date.now() })).toString("base64url");
  const sig = crypto.createHmac("sha256", getReviewerSessionSecret()).update(payload).digest("base64url");
  return `${payload}.${sig}`;
}

export function verifyReviewerCookie(rawCookieHeader) {
  if (!rawCookieHeader) return null;
  const parts = String(rawCookieHeader).split(";").map((s) => s.trim());
  const match = parts.find((p) => p.startsWith(`${REVIEWER_COOKIE_NAME}=`));
  if (!match) return null;
  const val = decodeURIComponent(match.slice(REVIEWER_COOKIE_NAME.length + 1));
  const dot = val.indexOf(".");
  if (dot <= 0) return null;
  const payload = val.slice(0, dot);
  const sig = val.slice(dot + 1);
  const expected = crypto.createHmac("sha256", getReviewerSessionSecret()).update(payload).digest("base64url");
  const sigBuf = Buffer.from(sig);
  const expBuf = Buffer.from(expected);
  if (sigBuf.length !== expBuf.length || !crypto.timingSafeEqual(sigBuf, expBuf)) return null;
  try {
    const parsed = JSON.parse(Buffer.from(payload, "base64url").toString("utf8"));
    if (parsed && typeof parsed.email === "string" && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(parsed.email)) {
      return parsed.email;
    }
  } catch {
    return null;
  }
  return null;
}

const pools = new Map();

function getPool(connectionString) {
  let pool = pools.get(connectionString);
  if (!pool) {
    const isLocal = /localhost|127\.0\.0\.1/i.test(connectionString);
    pool = new pg.Pool({
      connectionString,
      ssl: isLocal ? false : { rejectUnauthorized: true },
      max: 4,
      idleTimeoutMillis: 15000,
      connectionTimeoutMillis: 10000,
    });
    pool.on("error", () => console.error("Idle investigation connection closed."));
    pools.set(connectionString, pool);
  }
  return pool;
}

export function getInvestigationConnectionString() {
  return process.env.INVESTIGATION_DB_URL?.trim() || process.env.NEON_DATABASE_URL?.trim() || "";
}

export function secFilingIndexUrl(cik, accession) {
  const numericCik = String(Number(String(cik || "").replace(/\D/g, "") || 0));
  const cleanAcc = String(accession || "").replace(/-/g, "");
  return `https://www.sec.gov/Archives/edgar/data/${numericCik}/${cleanAcc}/${accession}-index.html`;
}

export async function readInvestigations(connectionString, filters = {}, poolOverride = null) {
  const pool = poolOverride || getPool(connectionString);
  const clauses = [];
  const params = [];

  if (filters.company) {
    params.push(`%${String(filters.company).trim()}%`);
    clauses.push(`(COALESCE(q.company, e.cik) ILIKE $${params.length} OR e.cik ILIKE $${params.length})`);
  }
  if (filters.metric) {
    params.push(String(filters.metric).trim());
    clauses.push(`e.metric = $${params.length}`);
  }
  if (filters.quarter) {
    const qMatch = String(filters.quarter).trim().match(/^(?:(\d{4})Q)?([1-4])$/i);
    if (qMatch) {
      if (qMatch[1]) {
        params.push(Number(qMatch[1]));
        clauses.push(`e.fiscal_year = $${params.length}`);
      }
      params.push(Number(qMatch[2]));
      clauses.push(`e.fiscal_quarter = $${params.length}`);
    }
  }
  if (filters.status) {
    params.push(String(filters.status).trim());
    clauses.push(`e.investigation_status = $${params.length}`);
  }

  const whereSql = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";
  const query = `
    SELECT
      e.id,
      e.cik,
      COALESCE(q.company, e.cik) AS company,
      e.accession,
      e.fiscal_year,
      e.fiscal_quarter,
      e.period_end::text AS period_end,
      e.metric,
      e.scope,
      e.filing_version_id,
      e.source_run_id,
      e.source_mode,
      e.investigation_status,
      e.created_at,
      e.updated_at,
      CASE
        WHEN e.metric = 'current_debt_usd_m' THEN q.current_debt_usd_m
        WHEN e.metric = 'capex_ytd_usd_m' THEN q.capex_ytd_usd_m
        ELSE NULL
      END AS original_value_usd_m,
      r.id AS resolution_id,
      r.resolution_path,
      r.proposal_status,
      r.proposed_value_usd_m,
      r.verified_value_usd_m,
      r.verification_decision,
      r.reconciliation_basis,
      r.approval_status,
      r.reviewed_by,
      r.reviewed_at,
      j.id AS job_id,
      j.status AS job_status,
      j.worker_id AS job_worker_id,
      j.attempt_count AS job_attempt_count,
      j.max_attempts AS job_max_attempts,
      j.next_attempt_at AS job_next_attempt_at,
      j.dagster_run_id AS job_dagster_run_id,
      j.failure_reason AS job_failure_reason,
      (SELECT rl.cooldown_until FROM public.api_rate_limits rl WHERE rl.provider = 'groq' AND rl.cooldown_until > now()) AS ai_cooldown_until,
      (SELECT COUNT(*)::int FROM public.evidence ev WHERE ev.exception_id = e.id) AS evidence_count,
      (SELECT COUNT(*)::int FROM public.audit_history ah WHERE ah.exception_id = e.id) AS audit_count
    FROM public.exceptions e
    LEFT JOIN public.company_quarterly_facts q
      ON q.cik = e.cik AND q.fiscal_year = e.fiscal_year AND q.fiscal_quarter = e.fiscal_quarter
    LEFT JOIN LATERAL (
      SELECT *
      FROM public.resolutions res
      WHERE res.exception_id = e.id
      ORDER BY res.created_at DESC, res.id DESC
      LIMIT 1
    ) r ON true
    LEFT JOIN LATERAL (
      SELECT *
      FROM public.investigation_jobs job
      WHERE job.exception_id = e.id
      ORDER BY job.created_at DESC, job.id DESC
      LIMIT 1
    ) j ON true
    ${whereSql}
    ORDER BY e.updated_at DESC, e.id DESC
    LIMIT 200
  `;
  const { rows } = await pool.query(query, params);
  return rows.map((row) => ({
    ...row,
    filing_url: secFilingIndexUrl(row.cik, row.accession),
  }));
}

export async function readInvestigationDetail(connectionString, exceptionId, poolOverride = null) {
  const pool = poolOverride || getPool(connectionString);
  const excRes = await pool.query(
    `
    SELECT
      e.*,
      e.period_end::text AS period_end,
      COALESCE(q.company, e.cik) AS company,
      CASE
        WHEN e.metric = 'current_debt_usd_m' THEN q.current_debt_usd_m
        WHEN e.metric = 'capex_ytd_usd_m' THEN q.capex_ytd_usd_m
        ELSE NULL
      END AS original_value_usd_m
    FROM public.exceptions e
    LEFT JOIN public.company_quarterly_facts q
      ON q.cik = e.cik AND q.fiscal_year = e.fiscal_year AND q.fiscal_quarter = e.fiscal_quarter
    WHERE e.id = $1
    `,
    [exceptionId]
  );
  if (!excRes.rows.length) return null;
  const exception = {
    ...excRes.rows[0],
    filing_url: secFilingIndexUrl(excRes.rows[0].cik, excRes.rows[0].accession),
  };

  const evRes = await pool.query(
    `
    SELECT
      ev.*,
      ev.period_end::text AS period_end,
      df.extraction_method,
      df.table_headers,
      df.row_label,
      df.period_label,
      df.measurement_basis,
      df.is_explicit_zero,
      df.is_missing,
      df.ambiguous_header,
      df.conflict_sources
    FROM public.evidence ev
    LEFT JOIN public.disclosure_facts df ON df.evidence_id = ev.id
    WHERE ev.exception_id = $1
    ORDER BY ev.id ASC
    `,
    [exceptionId]
  );
  const resRes = await pool.query(
    `SELECT * FROM public.resolutions WHERE exception_id = $1 ORDER BY created_at DESC, id DESC`,
    [exceptionId]
  );
  const auditRes = await pool.query(
    `SELECT * FROM public.audit_history WHERE exception_id = $1 ORDER BY created_at ASC, id ASC`,
    [exceptionId]
  );
  const jobRes = await pool.query(
    `SELECT * FROM public.investigation_jobs WHERE exception_id = $1 ORDER BY created_at DESC, id DESC LIMIT 1`,
    [exceptionId]
  );
  const rateLimitRes = await pool.query(
    `SELECT provider, cooldown_until, reason FROM public.api_rate_limits WHERE provider = 'groq' AND cooldown_until > now()`
  );
  const disputesRes = await pool.query(
    `SELECT * FROM public.exception_disputes WHERE exception_id = $1 ORDER BY created_at ASC, id ASC`,
    [exceptionId]
  );

  return {
    exception,
    evidence: evRes.rows,
    resolutions: resRes.rows,
    audit_history: auditRes.rows,
    latest_job: jobRes.rows[0] || null,
    ai_rate_limit: rateLimitRes.rows[0] || null,
    disputes: disputesRes.rows,
  };
}

export async function readCompanyInvestigations(connectionString, filters = {}, poolOverride = null) {
  const pool = poolOverride || getPool(connectionString);
  const regRes = await pool.query(`SELECT to_regclass('public.sector_audit_queue') IS NOT NULL AS has_audit`);
  const hasAuditQueue = Boolean(regRes.rows[0]?.has_audit);

  const recoveryCte = hasAuditQueue
    ? `
      recovery_open AS (
        SELECT DISTINCT ON (q.cik, q.accession, q.period_end, q.field)
          q.cik,
          COALESCE(c.company, q.company, q.cik) AS company,
          COALESCE(c.sic, q.sic, '') AS sic,
          COALESCE(c.industry, '') AS industry,
          q.field AS metric,
          q.period_end,
          'recovery_queue'::text AS bucket_status,
          NULL::numeric AS original_value_usd_m,
          NULL::numeric AS verified_value_usd_m,
          NULL::text AS latest_approval_status,
          NULL::text AS latest_job_status
        FROM public.sector_audit_queue q
        JOIN public.company_quarterly_facts c
          ON c.cik = q.cik AND c.accession = q.accession AND c.period_end = q.period_end
        WHERE q.field IN ('current_debt_usd_m', 'capex_ytd_usd_m')
          AND c.source_run_id IS NOT NULL
          AND (
            (q.field = 'current_debt_usd_m' AND c.current_debt_usd_m IS NULL)
            OR (q.field = 'capex_ytd_usd_m' AND c.capex_ytd_usd_m IS NULL)
            OR c.data_status = 'review'
          )
          AND NOT EXISTS (
            SELECT 1 FROM public.exceptions e
             WHERE e.cik = q.cik AND e.accession = q.accession
               AND e.period_end = q.period_end AND e.metric = q.field
          )
        ORDER BY q.cik, q.accession, q.period_end, q.field, q.loaded_at DESC
      ),`
    : `
      recovery_open AS (
        SELECT NULL::text AS cik, NULL::text AS company, NULL::text AS sic, NULL::text AS industry,
               NULL::text AS metric, NULL::date AS period_end, NULL::text AS bucket_status,
               NULL::numeric AS original_value_usd_m, NULL::numeric AS verified_value_usd_m,
               NULL::text AS latest_approval_status, NULL::text AS latest_job_status
        WHERE false
      ),`;

  const clauses = [];
  const params = [];
  if (filters.company) {
    params.push(`%${String(filters.company).trim()}%`);
    clauses.push(`(agg.company ILIKE $${params.length} OR agg.cik ILIKE $${params.length})`);
  }
  if (filters.sector) {
    params.push(String(filters.sector).trim());
    clauses.push(`(agg.sic = $${params.length} OR agg.industry ILIKE $${params.length})`);
  }
  if (filters.metric) {
    params.push(String(filters.metric).trim());
    clauses.push(`$${params.length} = ANY(agg.affected_metrics)`);
  }
  if (filters.period) {
    params.push(`${String(filters.period).trim()}%`);
    clauses.push(`EXISTS (SELECT 1 FROM unnest(agg.periods) AS p WHERE p LIKE $${params.length})`);
  }
  if (filters.status === "resolved") {
    clauses.push(`agg.resolved_count > 0`);
  } else if (filters.status === "verified") {
    clauses.push(`agg.verified_count > 0`);
  } else if (filters.status === "confirmed") {
    clauses.push(`agg.confirmed_count > 0`);
  } else if (filters.status === "partial") {
    clauses.push(`agg.partial_count > 0`);
  } else if (filters.status === "insufficient_evidence") {
    clauses.push(`agg.insufficient_evidence_count > 0`);
  } else if (filters.status === "verification_rejected") {
    clauses.push(`agg.rejected_count > 0`);
  } else if (filters.status === "queued") {
    clauses.push(`agg.queued_count > 0`);
  } else if (filters.status === "processing") {
    clauses.push(`agg.processing_count > 0`);
  } else if (filters.status === "pending") {
    clauses.push(`agg.pending_count > 0`);
  } else if (filters.status === "waiting_for_ai_capacity") {
    clauses.push(`agg.waiting_count > 0`);
  }
  const whereSql = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";

  const query = `
    WITH company_meta AS (
      SELECT DISTINCT ON (cik) cik, company, sic, industry
      FROM public.company_quarterly_facts
      ORDER BY cik, fiscal_year DESC, fiscal_quarter DESC
    ),
    exc_rows AS (
      SELECT
        e.cik,
        COALESCE(m.company, e.cik) AS company,
        COALESCE(m.sic, '') AS sic,
        COALESCE(m.industry, '') AS industry,
        e.metric,
        e.period_end,
        e.investigation_status AS bucket_status,
        CASE
          WHEN e.metric = 'current_debt_usd_m' THEN q.current_debt_usd_m
          WHEN e.metric = 'capex_ytd_usd_m' THEN q.capex_ytd_usd_m
          ELSE NULL
        END AS original_value_usd_m,
        r.verified_value_usd_m,
        r_lat.approval_status AS latest_approval_status,
        j_lat.status AS latest_job_status
      FROM public.exceptions e
      LEFT JOIN company_meta m ON m.cik = e.cik
      LEFT JOIN public.company_quarterly_facts q
        ON q.cik = e.cik AND q.fiscal_year = e.fiscal_year AND q.fiscal_quarter = e.fiscal_quarter
      LEFT JOIN LATERAL (
        SELECT verified_value_usd_m FROM public.resolutions res
         WHERE res.exception_id = e.id AND res.approval_status = 'approved'
         ORDER BY res.id DESC LIMIT 1
      ) r ON true
      LEFT JOIN LATERAL (
        SELECT approval_status FROM public.resolutions res2
         WHERE res2.exception_id = e.id
         ORDER BY res2.id DESC LIMIT 1
      ) r_lat ON true
      LEFT JOIN LATERAL (
        SELECT status FROM public.investigation_jobs job
         WHERE job.exception_id = e.id
         ORDER BY job.id DESC LIMIT 1
      ) j_lat ON true
      WHERE e.investigation_status <> 'superseded'
    ),
    ${recoveryCte}
    combined AS (
      SELECT * FROM exc_rows
      UNION ALL
      SELECT * FROM recovery_open
    ),
    agg AS (
      SELECT
        c.cik,
        MAX(c.company) AS company,
        MAX(NULLIF(c.sic, '')) AS sic,
        MAX(NULLIF(c.industry, '')) AS industry,
        ARRAY_AGG(DISTINCT c.metric ORDER BY c.metric) AS affected_metrics,
        ARRAY_AGG(DISTINCT c.period_end::text ORDER BY c.period_end::text DESC) AS periods,
        COUNT(*)::int AS total_issues,
        COUNT(*) FILTER (WHERE c.bucket_status = 'approved')::int AS resolved_count,
        COUNT(*) FILTER (
          WHERE c.bucket_status = 'approved'
            AND (c.original_value_usd_m IS NULL OR c.verified_value_usd_m IS DISTINCT FROM c.original_value_usd_m)
        )::int AS verified_count,
        COUNT(*) FILTER (
          WHERE c.bucket_status = 'approved'
            AND (c.original_value_usd_m IS NULL OR c.verified_value_usd_m IS DISTINCT FROM c.original_value_usd_m)
        )::int AS recovered_count,
        COUNT(*) FILTER (
          WHERE c.bucket_status = 'approved'
            AND c.original_value_usd_m IS NOT NULL
            AND c.verified_value_usd_m = c.original_value_usd_m
        )::int AS confirmed_count,
        COUNT(*) FILTER (WHERE c.bucket_status = 'partial_resolution')::int AS partial_count,
        COUNT(*) FILTER (WHERE c.bucket_status = 'abstained')::int AS insufficient_evidence_count,
        COUNT(*) FILTER (WHERE c.bucket_status = 'open' AND c.latest_approval_status = 'rejected')::int AS rejected_count,
        COUNT(*) FILTER (
          WHERE c.latest_job_status = 'queued'
            AND c.bucket_status NOT IN ('waiting_for_ai_capacity', 'approved', 'partial_resolution', 'abstained')
        )::int AS queued_count,
        COUNT(*) FILTER (
          WHERE c.bucket_status = 'in_progress' OR c.latest_job_status = 'claimed'
        )::int AS processing_count,
        COUNT(*) FILTER (
          WHERE (
            c.bucket_status IN ('in_progress', 'waiting_for_ai_capacity', 'awaiting_approval', 'recovery_queue')
            OR (c.bucket_status = 'open' AND COALESCE(c.latest_approval_status, '') <> 'rejected')
          )
        )::int AS pending_count,
        COUNT(*) FILTER (WHERE c.bucket_status = 'waiting_for_ai_capacity')::int AS waiting_count,
        COUNT(*) FILTER (WHERE c.bucket_status = 'recovery_queue')::int AS recovery_queue_count,
        MAX(c.period_end)::text AS latest_period_end
      FROM combined c
      GROUP BY c.cik
    )
    SELECT * FROM agg
    ${whereSql}
    ORDER BY agg.pending_count DESC, agg.total_issues DESC, agg.company ASC
  `;

  const res = await pool.query(query, params);
  const sectorsRes = await pool.query(
    `SELECT DISTINCT sic, industry FROM public.company_quarterly_facts WHERE sic <> '' ORDER BY industry, sic`
  );
  return { companies: res.rows, sectors: sectorsRes.rows };
}

export async function readCompanyInvestigationDetail(connectionString, cik, poolOverride = null) {
  const pool = poolOverride || getPool(connectionString);
  const normCik = String(cik).trim().padStart(10, "0");

  const metaRes = await pool.query(
    `SELECT cik, company, sic, industry FROM public.company_quarterly_facts WHERE cik = $1 ORDER BY fiscal_year DESC, fiscal_quarter DESC LIMIT 1`,
    [normCik]
  );

  const excRes = await pool.query(
    `
    SELECT
      e.id, e.cik, e.accession, e.fiscal_year, e.fiscal_quarter, e.period_end::text AS period_end,
      e.metric, e.scope, e.source_run_id, e.investigation_status, e.created_at, e.updated_at,
      CASE
        WHEN e.metric = 'current_debt_usd_m' THEN q.current_debt_usd_m
        WHEN e.metric = 'capex_ytd_usd_m' THEN q.capex_ytd_usd_m
        ELSE NULL
      END AS original_value_usd_m,
      r.id AS resolution_id, r.resolution_path, r.proposal_status, r.proposed_value_usd_m,
      r.verified_value_usd_m, r.verification_decision, r.reconciliation_basis, r.explanation,
      r.rule_id, r.rule_version, r.calculation_trace, r.partial_resolution, r.approval_status,
      r.reviewed_by, r.reviewed_at,
      j.id AS job_id, j.status AS job_status, j.worker_id AS job_worker_id,
      j.attempt_count AS job_attempt_count, j.max_attempts AS job_max_attempts,
      j.next_attempt_at AS job_next_attempt_at, j.dagster_run_id AS job_dagster_run_id,
      j.failure_reason AS job_failure_reason
    FROM public.exceptions e
    LEFT JOIN public.company_quarterly_facts q
      ON q.cik = e.cik AND q.fiscal_year = e.fiscal_year AND q.fiscal_quarter = e.fiscal_quarter
    LEFT JOIN LATERAL (
      SELECT * FROM public.resolutions res WHERE res.exception_id = e.id ORDER BY res.created_at DESC, res.id DESC LIMIT 1
    ) r ON true
    LEFT JOIN LATERAL (
      SELECT * FROM public.investigation_jobs job WHERE job.exception_id = e.id ORDER BY job.created_at DESC, job.id DESC LIMIT 1
    ) j ON true
    WHERE e.cik = $1 AND e.investigation_status <> 'superseded'
    ORDER BY e.metric ASC, e.period_end DESC
    `,
    [normCik]
  );

  const exceptions = [];
  for (const row of excRes.rows) {
    const [evRes, auditRes, dispRes] = await Promise.all([
      pool.query(`SELECT * FROM public.evidence WHERE exception_id = $1 ORDER BY id ASC LIMIT 25`, [row.id]),
      pool.query(`SELECT * FROM public.audit_history WHERE exception_id = $1 ORDER BY created_at ASC, id ASC`, [row.id]),
      pool.query(`SELECT * FROM public.exception_disputes WHERE exception_id = $1 ORDER BY created_at ASC, id ASC`, [row.id]),
    ]);
    exceptions.push({
      ...row,
      filing_url: secFilingIndexUrl(row.cik, row.accession),
      evidence: evRes.rows,
      audit_history: auditRes.rows,
      disputes: dispRes.rows,
    });
  }

  let recoveryItems = [];
  const regRes = await pool.query(`SELECT to_regclass('public.sector_audit_queue') IS NOT NULL AS has_audit`);
  if (regRes.rows[0]?.has_audit) {
    const recRes = await pool.query(
      `
      SELECT DISTINCT ON (q.cik, q.accession, q.period_end, q.field)
        q.cik, q.accession, q.period_end::text AS period_end, q.field AS metric,
        q.filing_url, q.review, q.next_step, c.fiscal_year, c.fiscal_quarter, c.source_run_id
      FROM public.sector_audit_queue q
      JOIN public.company_quarterly_facts c
        ON c.cik = q.cik AND c.accession = q.accession AND c.period_end = q.period_end
      WHERE q.cik = $1
        AND q.field IN ('current_debt_usd_m', 'capex_ytd_usd_m')
        AND c.source_run_id IS NOT NULL
        AND (
          (q.field = 'current_debt_usd_m' AND c.current_debt_usd_m IS NULL)
          OR (q.field = 'capex_ytd_usd_m' AND c.capex_ytd_usd_m IS NULL)
          OR c.data_status = 'review'
        )
        AND NOT EXISTS (
          SELECT 1 FROM public.exceptions e
           WHERE e.cik = q.cik AND e.accession = q.accession
             AND e.period_end = q.period_end AND e.metric = q.field
        )
      ORDER BY q.cik, q.accession, q.period_end DESC, q.field, q.loaded_at DESC
      `,
      [normCik]
    );
    recoveryItems = recRes.rows;
  }

  return {
    company: metaRes.rows[0] || { cik: normCik, company: normCik, sic: "", industry: "" },
    exceptions,
    recovery_items: recoveryItems,
  };
}

export async function importRecoveryTicketsForCompany(
  connectionString,
  { cik, requestedBy = "recovery_queue_sync", limit = 50 },
  poolOverride = null
) {
  const pool = poolOverride || getPool(connectionString);
  const normCik = String(cik).trim().padStart(10, "0");
  const regRes = await pool.query(`SELECT to_regclass('public.sector_audit_queue') IS NOT NULL AS has_audit`);
  if (!regRes.rows[0]?.has_audit) return { imported: 0, exception_ids: [] };

  await pool.query("BEGIN");
  try {
    const res = await pool.query(
      `
      WITH candidates AS (
        SELECT DISTINCT ON (q.cik, q.accession, q.period_end, q.field)
          q.cik, q.accession, c.fiscal_year, c.fiscal_quarter, q.period_end, q.field AS metric, c.source_run_id
        FROM public.sector_audit_queue q
        JOIN public.company_quarterly_facts c
          ON c.cik = q.cik AND c.accession = q.accession AND c.period_end = q.period_end
        WHERE q.cik = $1
          AND q.field IN ('current_debt_usd_m', 'capex_ytd_usd_m')
          AND c.source_run_id IS NOT NULL
          AND (
            (q.field = 'current_debt_usd_m' AND c.current_debt_usd_m IS NULL)
            OR (q.field = 'capex_ytd_usd_m' AND c.capex_ytd_usd_m IS NULL)
            OR c.data_status = 'review'
          )
        ORDER BY q.cik, q.accession, q.period_end DESC, q.field, q.loaded_at DESC
        LIMIT $2
      )
      INSERT INTO public.exceptions (
        cik, accession, fiscal_year, fiscal_quarter, period_end, metric, scope, source_run_id, investigation_status
      )
      SELECT cik, accession, fiscal_year, fiscal_quarter, period_end, metric, 'consolidated', source_run_id, 'open'
      FROM candidates
      ON CONFLICT (cik, accession, period_end, metric, scope) DO NOTHING
      RETURNING id
      `,
      [normCik, Math.min(200, Math.max(1, Number(limit) || 50))]
    );
    for (const row of res.rows) {
      await pool.query(
        `INSERT INTO public.audit_history (exception_id, event_type, actor, payload) VALUES ($1, 'recovery_ticket_imported', $2, '{}'::jsonb)`,
        [row.id, requestedBy]
      );
    }
    await pool.query("COMMIT");
    return { imported: res.rows.length, exception_ids: res.rows.map((r) => r.id) };
  } catch (err) {
    await pool.query("ROLLBACK");
    throw err;
  }
}

export async function enqueueCompanyInvestigations(
  connectionString,
  { cik, requestedBy = "admin", maxJobs = 5 },
  poolOverride = null
) {
  const pool = poolOverride || getPool(connectionString);
  const normCik = String(cik).trim().padStart(10, "0");
  const boundedMax = Math.min(10, Math.max(1, Number(maxJobs) || 5));

  const imported = await importRecoveryTicketsForCompany(connectionString, { cik: normCik, requestedBy }, poolOverride);
  const excRes = await pool.query(
    `
    SELECT id, cik, accession, period_end::text AS period_end, fiscal_quarter, metric
    FROM public.exceptions
    WHERE cik = $1
      AND investigation_status IN ('open', 'waiting_for_ai_capacity', 'abstained')
    ORDER BY metric ASC, period_end DESC
    LIMIT $2
    `,
    [normCik, boundedMax]
  );

  const jobs = [];
  for (const row of excRes.rows) {
    jobs.push(
      await enqueueInvestigationJob(
        connectionString,
        {
          cik: row.cik,
          accession: row.accession,
          period_end: row.period_end,
          metric: row.metric,
          quarter: row.fiscal_quarter || 4,
          requestedBy,
        },
        poolOverride
      )
    );
  }
  return { cik: normCik, tickets_imported: imported.imported, jobs_enqueued: jobs.length, jobs };
}

export async function requireAuthenticatedUser(request) {
  const configuredToken = process.env.INVESTIGATION_ADMIN_TOKEN?.trim();
  const authHeader = request.headers.get("authorization") || "";
  const bearer = authHeader.toLowerCase().startsWith("bearer ") ? authHeader.slice(7).trim() : "";
  const headerToken = request.headers.get("x-admin-token")?.trim() || bearer;
  if (configuredToken && headerToken && headerToken === configuredToken) {
    return { ok: true, actor: "admin-token" };
  }

  let user = null;
  try {
    const { getChatGPTUser } = await import("../app/chatgpt-auth.ts");
    user = await getChatGPTUser();
  } catch {
    const hdrEmail = request.headers.get("oai-authenticated-user-email");
    const hdrId = request.headers.get("oai-authenticated-user-id");
    if (hdrEmail && hdrId) user = { userId: hdrId, email: hdrEmail };
  }
  if (!user || !user.email) {
    const cookieEmail = verifyReviewerCookie(request.headers.get("cookie") || "");
    if (cookieEmail) {
      return { ok: true, actor: cookieEmail };
    }
    return { ok: false, status: 401, error: "Authentication required to submit disputes." };
  }
  return { ok: true, actor: user.email };
}

export async function requireAdmin(request) {
  const configuredToken = process.env.INVESTIGATION_ADMIN_TOKEN?.trim();
  const authHeader = request.headers.get("authorization") || "";
  const bearer = authHeader.toLowerCase().startsWith("bearer ") ? authHeader.slice(7).trim() : "";
  const headerToken = request.headers.get("x-admin-token")?.trim() || bearer;

  if (configuredToken && headerToken && headerToken === configuredToken) {
    return { ok: true, actor: "admin-token" };
  }

  let user = null;
  try {
    const { getChatGPTUser } = await import("../app/chatgpt-auth.ts");
    user = await getChatGPTUser();
  } catch {
    const hdrEmail = request.headers.get("oai-authenticated-user-email");
    const hdrId = request.headers.get("oai-authenticated-user-id");
    if (hdrEmail && hdrId) user = { userId: hdrId, email: hdrEmail };
  }
  if (!user) {
    return { ok: false, status: 401, error: "Administrator authentication required." };
  }
  const allowList = (process.env.INVESTIGATION_ADMIN_EMAILS || "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
  if (allowList.length > 0 && !allowList.includes(user.email.toLowerCase())) {
    return { ok: false, status: 403, error: "Administrator role required." };
  }
  return { ok: true, actor: user.email };
}

/**
 * Shared PostgreSQL transactional approval/rejection: calls public.approve_exception_resolution
 * directly via pg.Pool so Next.js and Python share one atomic DB-level implementation
 * (with FOR UPDATE locking, stale source_run_id checks, and immutable audit_history).
 */
export async function recordHumanDecision(
  connectionString,
  { exceptionId, resolutionId, approved, reviewer, note },
  poolOverride = null
) {
  const pool = poolOverride || getPool(connectionString);
  const { rows } = await pool.query(
    `SELECT exception_id, resolution_id, approval_status, audit_id
       FROM public.approve_exception_resolution($1, $2, $3, $4, $5)`,
    [exceptionId, resolutionId, approved, reviewer, note || ""]
  );
  return rows[0];
}

export async function enqueueInvestigationJob(
  connectionString,
  { cik, accession, period_end, metric, quarter, requestedBy },
  poolOverride = null
) {
  const pool = poolOverride || getPool(connectionString);
  const normCik = String(cik).trim().padStart(10, "0");
  const fiscalYear = Number(String(period_end).slice(0, 4));

  await pool.query("BEGIN");
  try {
    const cqfRes = await pool.query(
      `
      SELECT fiscal_year, fiscal_quarter, source_run_id
        FROM public.company_quarterly_facts
       WHERE cik = $1 AND accession = $2 AND period_end = $3::date
       ORDER BY fiscal_year DESC, fiscal_quarter DESC
       LIMIT 1
      `,
      [normCik, accession, period_end]
    );
    const cqf = cqfRes.rows[0] || null;
    const resolvedFy = cqf?.fiscal_year ?? fiscalYear;
    const resolvedFq = cqf?.fiscal_quarter ?? quarter;
    const resolvedRunId = cqf?.source_run_id ?? null;

    const excRes = await pool.query(
      `
      INSERT INTO public.exceptions (
        cik, accession, fiscal_year, fiscal_quarter, period_end, metric, scope, source_run_id, investigation_status
      )
      VALUES ($1, $2, $3, $4, $5, $6, 'consolidated', $7, 'open')
      ON CONFLICT (cik, accession, period_end, metric, scope) DO UPDATE
        SET source_run_id = COALESCE(EXCLUDED.source_run_id, public.exceptions.source_run_id),
            fiscal_year = COALESCE(EXCLUDED.fiscal_year, public.exceptions.fiscal_year),
            fiscal_quarter = COALESCE(EXCLUDED.fiscal_quarter, public.exceptions.fiscal_quarter),
            updated_at = now()
      RETURNING id
      `,
      [normCik, accession, resolvedFy, resolvedFq, period_end, metric, resolvedRunId]
    );
    const exceptionId = excRes.rows[0].id;

    const jobRes = await pool.query(
      `
      INSERT INTO public.investigation_jobs (exception_id, status, max_attempts, requested_by)
      VALUES ($1, 'queued', 3, $2)
      ON CONFLICT (exception_id) WHERE status IN ('queued', 'claimed') DO NOTHING
      RETURNING id, status, attempt_count
      `,
      [exceptionId, requestedBy || "admin"]
    );

    let result;
    if (jobRes.rows.length > 0) {
      const row = jobRes.rows[0];
      await pool.query(
        `
        INSERT INTO public.audit_history (exception_id, event_type, actor, payload)
        VALUES ($1, 'investigation_job_enqueued', $2, $3::jsonb)
        `,
        [exceptionId, requestedBy || "admin", JSON.stringify({ job_id: row.id, max_attempts: 3 })]
      );
      result = { job_id: row.id, exception_id: exceptionId, status: row.status, attempt_count: row.attempt_count, deduplicated: false };
    } else {
      const existing = await pool.query(
        `
        SELECT id, status, attempt_count
          FROM public.investigation_jobs
         WHERE exception_id = $1 AND status IN ('queued', 'claimed')
         LIMIT 1
        `,
        [exceptionId]
      );
      const row = existing.rows[0];
      result = { job_id: row.id, exception_id: exceptionId, status: row.status, attempt_count: row.attempt_count, deduplicated: true };
    }
    await pool.query("COMMIT");
    return result;
  } catch (err) {
    await pool.query("ROLLBACK");
    throw err;
  }
}

/**
 * @param {string} connectionString
 * @param {{ exceptionId: number, resolutionId?: number | null, parentId?: number | null, authorEmail: string, reason: string, supportingEvidenceRefs?: string[] }} params
 * @param {any} [poolOverride]
 */
export async function submitExceptionDispute(
  connectionString,
  { exceptionId, resolutionId = null, parentId = null, authorEmail, reason, supportingEvidenceRefs = [] },
  poolOverride = null
) {
  const pool = poolOverride || getPool(connectionString);
  const refs = Array.isArray(supportingEvidenceRefs) ? supportingEvidenceRefs.filter((s) => typeof s === "string" && s.trim()) : [];
  const status = parentId ? "comment" : "open";

  await pool.query("BEGIN");
  let excRow;
  let disputeRow;
  try {
    const excRes = await pool.query(
      `SELECT cik, accession, period_end::text AS period_end, fiscal_quarter, metric FROM public.exceptions WHERE id = $1`,
      [exceptionId]
    );
    if (!excRes.rows.length) {
      throw new Error(`Exception ${exceptionId} not found`);
    }
    excRow = excRes.rows[0];

    if (!parentId) {
      const dupRes = await pool.query(
        `
        SELECT id, exception_id, resolution_id, parent_id, author_email, reason, supporting_evidence_refs, status, created_at
          FROM public.exception_disputes
         WHERE exception_id = $1 AND author_email = $2 AND reason = $3 AND status = 'open'
         ORDER BY id DESC
         LIMIT 1
        `,
        [exceptionId, authorEmail, reason]
      );
      if (dupRes.rows.length > 0) {
        await pool.query("COMMIT");
        return { dispute: dupRes.rows[0], deduplicated: true, reinvestigation_job: null };
      }
    }

    const dRes = await pool.query(
      `
      INSERT INTO public.exception_disputes (
        exception_id, resolution_id, parent_id, author_email, reason, supporting_evidence_refs, status
      )
      VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7)
      RETURNING id, exception_id, resolution_id, parent_id, author_email, reason, supporting_evidence_refs, status, created_at
      `,
      [exceptionId, resolutionId, parentId, authorEmail, reason, JSON.stringify(refs), status]
    );
    disputeRow = dRes.rows[0];

    await pool.query(
      `
      INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
      VALUES ($1, $2, $3, $4, $5::jsonb)
      `,
      [
        exceptionId,
        resolutionId,
        parentId ? "dispute_comment_added" : "dispute_submitted",
        authorEmail,
        JSON.stringify({ dispute_id: disputeRow.id, reason, supporting_evidence_refs: refs }),
      ]
    );
    await pool.query("COMMIT");
  } catch (err) {
    await pool.query("ROLLBACK");
    throw err;
  }

  let reinvestigationJob = null;
  if (!parentId && refs.length > 0) {
    reinvestigationJob = await enqueueInvestigationJob(
      connectionString,
      {
        cik: excRow.cik,
        accession: excRow.accession,
        period_end: excRow.period_end,
        metric: excRow.metric,
        quarter: excRow.fiscal_quarter || 4,
        requestedBy: `dispute:${authorEmail}`,
      },
      poolOverride
    );
  }
  return { dispute: disputeRow, reinvestigation_job: reinvestigationJob };
}
