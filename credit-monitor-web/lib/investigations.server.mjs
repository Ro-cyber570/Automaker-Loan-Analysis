import pg from "pg";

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
