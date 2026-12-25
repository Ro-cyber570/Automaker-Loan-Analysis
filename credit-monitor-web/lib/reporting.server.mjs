import pg from "pg";

const watchlistEffectiveQuery = `
  SELECT to_jsonb(w) || jsonb_build_object(
    'original_current_debt_usd_m', w.current_debt_usd_m,
    'original_capex_ytd_usd_m', w.capex_ytd_usd_m,
    'original_capex_quarter_usd_m', w.capex_quarter_usd_m,
    'original_cash_to_current_debt', w.cash_to_current_debt,
    'original_free_cash_flow_usd_m', w.free_cash_flow_usd_m,
    'original_debt_basis', w.debt_basis,
    'original_capex_basis', w.capex_basis,
    'original_data_status', w.data_status,
    'current_debt_usd_m', e.effective_current_debt_usd_m,
    'capex_ytd_usd_m', e.effective_capex_ytd_usd_m,
    'capex_quarter_usd_m', e.effective_capex_quarter_usd_m,
    'cash_to_current_debt', e.effective_cash_to_current_debt,
    'free_cash_flow_usd_m', e.effective_free_cash_flow_usd_m,
    'debt_basis', e.effective_debt_basis,
    'capex_basis', e.effective_capex_basis,
    'data_status', e.effective_data_status,
    'debt_overlay_applied', e.debt_overlay_applied,
    'capex_overlay_applied', e.capex_overlay_applied,
    'overlay_resolution_id', e.overlay_resolution_id,
    'overlay_source_run_id', e.overlay_source_run_id,
    'overlay_reviewed_by', e.overlay_reviewed_by,
    'overlay_reviewed_at', e.overlay_reviewed_at
  ) AS observation
  FROM public.v_watchlist_financials AS w
  JOIN public.v_effective_company_quarterly_facts AS e
    ON e.cik = w.cik AND e.fiscal_year = w.fiscal_year AND e.fiscal_quarter = w.fiscal_quarter
  ORDER BY w.cik, w.fiscal_year, w.fiscal_quarter, w.sic
`;

const watchlistQuery = `
  SELECT to_jsonb(f) AS observation
  FROM public.v_watchlist_financials AS f
  ORDER BY cik, fiscal_year, fiscal_quarter, sic
`;

const reportQuery = `
  SELECT to_jsonb(f) AS observation
  FROM public.v_sector_financials AS f
  ORDER BY cik, fiscal_year, fiscal_quarter, sic
`;

const auditQuery = `
  SELECT dataset_signature, sic, cik, company, accession, period_end::text AS period_end,
         field, filing_url, review, next_step, candidates, loaded_at
  FROM public.sector_audit_queue
  WHERE accession = $1
  ORDER BY field
`;

const loadsQuery = `
  SELECT to_jsonb(l) AS load
  FROM public.sector_dataset_loads AS l
  ORDER BY loaded_at DESC
  LIMIT 25
`;

let pools = new Map();

function shouldDisableSsl(connectionString) {
  return (
    /[?&]sslmode=disable\b/i.test(connectionString) ||
    process.env.DATABASE_SSL === "false" ||
    process.env.PGSSLMODE === "disable" ||
    /@(?:localhost|127\.0\.0\.1|postgres|db)(?::\d+)?\//i.test(connectionString)
  );
}

function getPool(connectionString) {
  let pool = pools.get(connectionString);
  if (!pool) {
    const disableSsl = shouldDisableSsl(connectionString);
    const url = new URL(connectionString);
    for (const key of ["ssl", "sslmode", "sslcert", "sslkey", "sslrootcert", "channel_binding"]) {
      url.searchParams.delete(key);
    }
    pool = new pg.Pool({
      connectionString: url.toString(),
      ssl: disableSsl ? false : { rejectUnauthorized: true },
      max: 2,
      connectionTimeoutMillis: 10000,
      idleTimeoutMillis: 15000,
      statement_timeout: 15000,
      options: "-c default_transaction_read_only=on",
      application_name: "creditscope_reporting",
    });
    pool.on("error", () => console.error("Idle reporting connection closed."));
    pools.set(connectionString, pool);
  }
  return pool;
}

export const MAX_REPORTING_PAGE_SIZE = 2000;

export function buildDirectorySummary(items) {
  const industryMap = new Map();
  let totalRows = 0;
  let totalReviewRows = 0;
  let minYear = null;
  let maxYear = null;
  for (const item of items) {
    totalRows += Number(item.quarter_count || 0);
    totalReviewRows += Number(item.review_count || 0);
    if (Number.isInteger(item.min_year)) {
      minYear = minYear === null ? item.min_year : Math.min(minYear, item.min_year);
    }
    if (Number.isInteger(item.max_year)) {
      maxYear = maxYear === null ? item.max_year : Math.max(maxYear, item.max_year);
    }
    if (item.sic) {
      const prev = industryMap.get(item.sic);
      if (prev) {
        prev.count += 1;
        if (!prev.industry && item.industry) prev.industry = item.industry;
      } else {
        industryMap.set(item.sic, {
          sic: item.sic,
          industry: item.industry || "",
          count: 1,
        });
      }
    }
  }
  return {
    total_companies: items.length,
    total_rows: totalRows,
    total_review_rows: totalReviewRows,
    min_year: minYear,
    max_year: maxYear,
    industries: [...industryMap.values()].sort((a, b) => a.sic.localeCompare(b.sic)),
  };
}

export async function readCompanyDirectory(connectionString, poolOverride = null) {
  const pool = poolOverride || getPool(connectionString);
  const baseCte = `
    WITH per_cik AS (
      SELECT cik,
             COUNT(*)::int AS quarter_count,
             COUNT(*) FILTER (WHERE data_status = 'review')::int AS review_count,
             BOOL_OR(is_selected) AS is_ranked_peer,
             MIN(fiscal_year)::int AS min_year,
             MAX(fiscal_year)::int AS max_year
        FROM public.v_watchlist_financials
       GROUP BY cik
    ),
    latest_row AS (
      SELECT DISTINCT ON (w.cik)
             w.cik,
             w.company,
             w.sic,
             w.industry,
             w.period_end::text AS latest_period_end,
             w.fiscal_year::int AS latest_fiscal_year,
             w.fiscal_quarter::int AS latest_fiscal_quarter
        FROM public.v_watchlist_financials AS w
       ORDER BY w.cik, w.fiscal_year DESC, w.fiscal_quarter DESC, w.period_end DESC, w.sic
    )
  `;
  const withRegistrySql = `
    ${baseCte}
    SELECT l.cik,
           COALESCE(r.ticker, '') AS ticker,
           l.company,
           l.sic,
           l.industry,
           COALESCE(r.gics_sector, '') AS gics_sector,
           COALESCE(r.sector_profile, '') AS sector_profile,
           l.latest_period_end,
           l.latest_fiscal_year,
           l.latest_fiscal_quarter,
           p.quarter_count,
           p.review_count,
           p.is_ranked_peer,
           p.min_year,
           p.max_year
      FROM latest_row AS l
      JOIN per_cik AS p ON p.cik = l.cik
      LEFT JOIN public.company_registry AS r ON r.cik = l.cik
     ORDER BY l.company ASC, l.cik ASC
  `;
  const withoutRegistrySql = `
    ${baseCte}
    SELECT l.cik,
           '' AS ticker,
           l.company,
           l.sic,
           l.industry,
           '' AS gics_sector,
           '' AS sector_profile,
           l.latest_period_end,
           l.latest_fiscal_year,
           l.latest_fiscal_quarter,
           p.quarter_count,
           p.review_count,
           p.is_ranked_peer,
           p.min_year,
           p.max_year
      FROM latest_row AS l
      JOIN per_cik AS p ON p.cik = l.cik
     ORDER BY l.company ASC, l.cik ASC
  `;
  let rows;
  try {
    ({ rows } = await pool.query(withRegistrySql));
  } catch (err) {
    if (err && err.code === "42P01") {
      try {
        ({ rows } = await pool.query(withoutRegistrySql));
      } catch (innerErr) {
        if (innerErr && innerErr.code === "42P01") {
          const all = await readReportingView(connectionString, poolOverride);
          const byCik = new Map();
          for (const row of all) {
            const prev = byCik.get(row.cik);
            const isNewer =
              !prev ||
              row.fiscal_year > prev.latest_fiscal_year ||
              (row.fiscal_year === prev.latest_fiscal_year && row.fiscal_quarter > prev.latest_fiscal_quarter);
            const qCount = (prev?.quarter_count || 0) + 1;
            const rCount = (prev?.review_count || 0) + (row.data_status === "review" ? 1 : 0);
            const minY = prev ? Math.min(prev.min_year, row.fiscal_year) : row.fiscal_year;
            const maxY = prev ? Math.max(prev.max_year, row.fiscal_year) : row.fiscal_year;
            const base = isNewer
              ? {
                  cik: row.cik,
                  ticker: "",
                  company: row.company,
                  sic: row.sic,
                  industry: row.industry || "",
                  gics_sector: "",
                  sector_profile: "",
                  latest_period_end: row.period_end,
                  latest_fiscal_year: row.fiscal_year,
                  latest_fiscal_quarter: row.fiscal_quarter,
                }
              : prev;
            byCik.set(row.cik, {
              ...base,
              quarter_count: qCount,
              review_count: rCount,
              is_ranked_peer: Boolean(prev?.is_ranked_peer || row.is_selected),
              min_year: minY,
              max_year: maxY,
            });
          }
          rows = [...byCik.values()].sort((a, b) => a.company.localeCompare(b.company) || a.cik.localeCompare(b.cik));
        } else {
          throw innerErr;
        }
      }
    } else {
      throw err;
    }
  }
  return {
    companies: rows,
    summary: buildDirectorySummary(rows),
  };
}

export async function readReportingView(connectionString, poolOverride = null) {
  const pool = poolOverride || getPool(connectionString);
  try {
    const { rows } = await pool.query(watchlistEffectiveQuery);
    return rows.map(({ observation }) => observation);
  } catch (err) {
    if (err && err.code === "42P01") {
      try {
        const { rows } = await pool.query(watchlistQuery);
        return rows.map(({ observation }) => observation);
      } catch (innerErr) {
        if (innerErr && innerErr.code === "42P01") {
          const { rows } = await pool.query(reportQuery);
          return rows.map(({ observation }) => observation);
        }
        throw innerErr;
      }
    }
    throw err;
  }
}

export async function readReportingPage(connectionString, options = {}, poolOverride = null) {
  const pool = poolOverride || getPool(connectionString);
  const ciks = Array.isArray(options.ciks) ? options.ciks.filter(Boolean) : [];
  const sics = Array.isArray(options.sics) ? options.sics.filter(Boolean) : [];
  const startYear = Number.isInteger(options.startYear) ? options.startYear : null;
  const endYear = Number.isInteger(options.endYear) ? options.endYear : null;
  const limit = Math.min(
    MAX_REPORTING_PAGE_SIZE,
    Math.max(1, Number.isInteger(options.limit) ? options.limit : MAX_REPORTING_PAGE_SIZE)
  );
  const offset = Math.max(0, Number.isInteger(options.offset) ? options.offset : 0);

  const clauses = [];
  const params = [];
  if (ciks.length) {
    params.push(ciks);
    clauses.push(`w.cik = ANY($${params.length}::text[])`);
  }
  if (sics.length) {
    params.push(sics);
    clauses.push(`w.sic = ANY($${params.length}::text[])`);
  }
  if (startYear !== null) {
    params.push(startYear);
    clauses.push(`w.fiscal_year >= $${params.length}`);
  }
  if (endYear !== null) {
    params.push(endYear);
    clauses.push(`w.fiscal_year <= $${params.length}`);
  }
  const whereSql = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";

  const summarySql = `
    SELECT COUNT(*)::int AS total_rows,
           COUNT(DISTINCT w.cik)::int AS total_companies,
           MIN(w.fiscal_year)::int AS min_year,
           MAX(w.fiscal_year)::int AS max_year
      FROM public.v_watchlist_financials AS w
      ${whereSql}
  `;
  const limitParam = params.length + 1;
  const offsetParam = params.length + 2;
  const pageSql = `
    SELECT to_jsonb(w) || jsonb_build_object(
      'original_current_debt_usd_m', w.current_debt_usd_m,
      'original_capex_ytd_usd_m', w.capex_ytd_usd_m,
      'original_capex_quarter_usd_m', w.capex_quarter_usd_m,
      'original_cash_to_current_debt', w.cash_to_current_debt,
      'original_free_cash_flow_usd_m', w.free_cash_flow_usd_m,
      'original_debt_basis', w.debt_basis,
      'original_capex_basis', w.capex_basis,
      'original_data_status', w.data_status,
      'current_debt_usd_m', e.effective_current_debt_usd_m,
      'capex_ytd_usd_m', e.effective_capex_ytd_usd_m,
      'capex_quarter_usd_m', e.effective_capex_quarter_usd_m,
      'cash_to_current_debt', e.effective_cash_to_current_debt,
      'free_cash_flow_usd_m', e.effective_free_cash_flow_usd_m,
      'debt_basis', e.effective_debt_basis,
      'capex_basis', e.effective_capex_basis,
      'data_status', e.effective_data_status,
      'debt_overlay_applied', e.debt_overlay_applied,
      'capex_overlay_applied', e.capex_overlay_applied,
      'overlay_resolution_id', e.overlay_resolution_id,
      'overlay_source_run_id', e.overlay_source_run_id,
      'overlay_reviewed_by', e.overlay_reviewed_by,
      'overlay_reviewed_at', e.overlay_reviewed_at
    ) AS observation
    FROM public.v_watchlist_financials AS w
    JOIN public.v_effective_company_quarterly_facts AS e
      ON e.cik = w.cik AND e.fiscal_year = w.fiscal_year AND e.fiscal_quarter = w.fiscal_quarter
    ${whereSql}
    ORDER BY w.cik, w.fiscal_year, w.fiscal_quarter, w.sic
    LIMIT $${limitParam} OFFSET $${offsetParam}
  `;

  try {
    const [sumRes, pageRes] = await Promise.all([
      pool.query(summarySql, params),
      pool.query(pageSql, [...params, limit, offset]),
    ]);
    const summary = sumRes.rows[0] || { total_rows: 0, total_companies: 0, min_year: null, max_year: null };
    return {
      rows: pageRes.rows.map(({ observation }) => observation),
      summary,
      pagination: {
        total: summary.total_rows,
        limit,
        offset,
        has_more: offset + pageRes.rows.length < summary.total_rows,
      },
    };
  } catch (err) {
    if (err && err.code === "42P01") {
      const all = await readReportingView(connectionString, poolOverride);
      const sliced = all.slice(offset, offset + limit);
      return {
        rows: sliced,
        summary: { total_rows: all.length, total_companies: new Set(all.map((r) => r.cik)).size, min_year: null, max_year: null },
        pagination: { total: all.length, limit, offset, has_more: offset + sliced.length < all.length },
      };
    }
    throw err;
  }
}

export async function readPointInTime(connectionString, cutoff) {
  const pool = getPool(connectionString);
  const { rows } = await pool.query(
    `SELECT to_jsonb(q) || jsonb_build_object(
       'ranking_year', q.fiscal_year, 'revenue_rank', m.revenue_rank,
       'annual_revenue_usd_m', m.annual_revenue_usd_m, 'revenue_source_url', m.revenue_source_url,
       'is_selected', m.revenue_rank IS NOT NULL
     ) AS observation
     FROM public.company_facts_as_of($1::date) AS q
     LEFT JOIN public.sector_members_as_of($1::date) AS m
       ON m.sic = q.sic AND m.ranking_year = q.fiscal_year AND m.cik = q.cik
     ORDER BY q.cik, q.fiscal_year, q.fiscal_quarter`,
    [cutoff],
  );
  return rows.map(({ observation }) => observation);
}

export async function readIngestionCoverage(connectionString, selection, first, last) {
  const pool = getPool(connectionString);
  if ("cik" in selection) {
    const params = [selection.cik, first, last];
    try {
      const { rows } = await pool.query(`SELECT fiscal_year, fiscal_quarter
        FROM public.v_watchlist_financials WHERE cik = $1 AND fiscal_year BETWEEN $2 AND $3`, params);
      return rows;
    } catch (error) {
      if (error?.code !== "42P01") throw error;
      const { rows } = await pool.query(`SELECT fiscal_year, fiscal_quarter
        FROM public.v_sector_financials WHERE cik = $1 AND fiscal_year BETWEEN $2 AND $3`, params);
      return rows;
    }
  }
  const { rows } = await pool.query(`SELECT sic, fiscal_year, fiscal_quarter, revenue_rank
    FROM public.v_sector_financials
    WHERE sic = ANY($1::text[]) AND fiscal_year BETWEEN $2 AND $3 AND revenue_rank BETWEEN 1 AND $4`,
  [selection.sics, first, last, selection.topN]);
  return rows;
}

export async function readAuditByAccession(connectionString, accession) {
  const pool = getPool(connectionString);
  try {
    const { rows } = await pool.query(auditQuery, [accession]);
    return rows;
  } catch (err) {
    if (err && err.code === "42P01") return [];
    throw err;
  }
}

export async function readDatasetLoads(connectionString) {
  const pool = getPool(connectionString);
  try {
    const { rows } = await pool.query(loadsQuery);
    return rows.map(({ load }) => load);
  } catch (err) {
    if (err && (err.code === "42P01" || err.code === "42703")) return [];
    throw err;
  }
}
