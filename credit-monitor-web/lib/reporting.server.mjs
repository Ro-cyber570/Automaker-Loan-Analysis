import pg from "pg";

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

function getPool(connectionString) {
  let pool = pools.get(connectionString);
  if (!pool) {
    const url = new URL(connectionString);
    for (const key of ["ssl", "sslmode", "sslcert", "sslkey", "sslrootcert", "channel_binding"]) {
      url.searchParams.delete(key);
    }
    pool = new pg.Pool({
      connectionString: url.toString(),
      ssl: { rejectUnauthorized: true },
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

export async function readReportingView(connectionString) {
  const pool = getPool(connectionString);
  try {
    const { rows } = await pool.query(watchlistQuery);
    return rows.map(({ observation }) => observation);
  } catch (err) {
    if (err && err.code === "42P01") {
      const { rows } = await pool.query(reportQuery);
      return rows.map(({ observation }) => observation);
    }
    throw err;
  }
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
