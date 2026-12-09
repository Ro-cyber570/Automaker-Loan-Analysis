import { readIngestionCoverage } from "./reporting.server.mjs";

type CoverageRow = { sic?: string; fiscal_year: number; fiscal_quarter: number; revenue_rank?: number };

export function hasRequestedCoverage(rows: CoverageRow[], first: number, last: number, sics: string[] = [], topN = 0) {
  const available = new Set(rows.map((row) => sics.length
    ? `${row.sic}/${row.fiscal_year}/${row.fiscal_quarter}/${row.revenue_rank}`
    : `${row.fiscal_year}/${row.fiscal_quarter}`));
  for (let year = first; year <= last; year++) {
    for (let quarter = 1; quarter <= 4; quarter++) {
      if (!sics.length && !available.has(`${year}/${quarter}`)) return false;
      for (const sic of sics) {
        for (let rank = 1; rank <= topN; rank++) {
          if (!available.has(`${sic}/${year}/${quarter}/${rank}`)) return false;
        }
      }
    }
  }
  return true;
}

async function loadCoverage(selection: { cik: string } | { sics: string[]; topN: number }, first: number, last: number): Promise<CoverageRow[]> {
  const connection = process.env.NEON_DATABASE_URL;
  if (!connection) throw Object.assign(new Error("Ingestion is currently unavailable. Try again shortly."), { status: 503 });
  try {
    return await readIngestionCoverage(connection, selection, first, last);
  } catch {
    throw Object.assign(new Error("Could not check existing data. Try again before requesting ingestion."), { status: 503 });
  }
}

export async function companyAlreadyLoaded(cik: string, first: number, last: number) {
  return hasRequestedCoverage(await loadCoverage({ cik }, first, last), first, last);
}

export async function unloadedIndustries(sics: string[], first: number, last: number, topN: number) {
  const rows = await loadCoverage({ sics, topN }, first, last);
  return sics.filter((sic) => !hasRequestedCoverage(rows, first, last, [sic], topN));
}
