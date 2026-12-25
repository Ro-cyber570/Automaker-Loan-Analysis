import snapshot from "../../../lib/sec-snapshot.json" with { type: "json" };
import { normalizeRows } from "../../../lib/financials.ts";
import { buildDirectorySummary, readCompanyDirectory } from "../../../lib/reporting.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

function directoryFromSnapshot() {
  const rows = normalizeRows(snapshot.rows);
  const byCik = new Map<string, {
    cik: string;
    ticker: string;
    company: string;
    sic: string;
    industry: string;
    gics_sector: string;
    sector_profile: string;
    latest_period_end: string;
    latest_fiscal_year: number;
    latest_fiscal_quarter: number;
    quarter_count: number;
    review_count: number;
    is_ranked_peer: boolean;
    min_year: number;
    max_year: number;
  }>();

  for (const row of rows) {
    const prev = byCik.get(row.cik);
    const isNewer =
      !prev ||
      row.fiscal_year > prev.latest_fiscal_year ||
      (row.fiscal_year === prev.latest_fiscal_year && row.fiscal_quarter > prev.latest_fiscal_quarter);
    const quarter_count = (prev?.quarter_count || 0) + 1;
    const review_count = (prev?.review_count || 0) + (row.data_status === "review" ? 1 : 0);
    const min_year = prev ? Math.min(prev.min_year, row.fiscal_year) : row.fiscal_year;
    const max_year = prev ? Math.max(prev.max_year, row.fiscal_year) : row.fiscal_year;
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
      quarter_count,
      review_count,
      is_ranked_peer: Boolean(prev?.is_ranked_peer || row.is_selected),
      min_year,
      max_year,
    });
  }

  const companies = [...byCik.values()].sort(
    (a, b) => a.company.localeCompare(b.company) || a.cik.localeCompare(b.cik)
  );
  return {
    source: "snapshot" as const,
    companies,
    summary: buildDirectorySummary(companies),
  };
}

export async function GET() {
  const connection = process.env.NEON_DATABASE_URL;
  if (!connection) {
    if (process.env.SEC_SNAPSHOT_PREVIEW === "1") {
      return Response.json(directoryFromSnapshot(), { headers });
    }
    return Response.json(
      { error: "Database connection is not configured." },
      { status: 503, headers }
    );
  }
  try {
    const result = await readCompanyDirectory(connection);
    return Response.json({ source: "live", ...result }, { headers });
  } catch {
    return Response.json(
      { error: "Company directory is currently unavailable." },
      { status: 503, headers }
    );
  }
}
