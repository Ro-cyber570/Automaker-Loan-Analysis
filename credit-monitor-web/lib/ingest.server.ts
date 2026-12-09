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

export function captchaRequired() {
  return process.env.NODE_ENV === "production" || Boolean(process.env.TURNSTILE_SECRET_KEY || process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY);
}

export async function verifyIngestionCaptcha(token: unknown) {
  if (!captchaRequired()) return;
  const secret = process.env.TURNSTILE_SECRET_KEY?.trim();
  const hostname = process.env.TURNSTILE_HOSTNAME?.trim().toLowerCase();
  if (!secret || !hostname) throw Object.assign(new Error("Hosted ingestion is unavailable until human verification is configured."), { status: 503 });
  if (typeof token !== "string" || !token || token.length > 2048) {
    throw Object.assign(new Error("Complete the human verification and try again."), { status: 403 });
  }
  let result: { success?: boolean; action?: string; hostname?: string };
  try {
    const response = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ secret, response: token }),
      cache: "no-store",
      signal: AbortSignal.timeout(7000),
    });
    if (!response.ok) throw new Error();
    result = await response.json();
  } catch {
    throw Object.assign(new Error("Human verification is temporarily unavailable. Try again."), { status: 503 });
  }
  if (!result?.success || result.action !== "ingest" || result.hostname?.toLowerCase() !== hostname) {
    throw Object.assign(new Error("Human verification expired or failed. Complete a new check and try again."), { status: 403 });
  }
}
