import { dispatchWorkflow } from "../../../../lib/github.server.ts";
import { companyAlreadyLoaded } from "../../../../lib/ingest.server.ts";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function POST(request: Request) {
  let body: { cik?: string; ciks?: string[]; label?: string; start_year?: number; end_year?: number; recheck?: boolean };
  try {
    body = await request.json();
    if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error();
  } catch {
    return Response.json({ error: "Invalid JSON payload." }, { status: 400, headers });
  }
  const rawCiks = body.ciks === undefined ? [body.cik] : body.ciks;
  if (!Array.isArray(rawCiks) || !rawCiks.length || rawCiks.length > 25 ||
    rawCiks.some((value) => typeof value !== "string" || !/^\d{1,10}$/.test(value.trim()))) {
    return Response.json({ error: "Provide 1 to 25 valid SEC CIKs (1-10 digits each)." }, { status: 400, headers });
  }
  const ciks = [...new Set(rawCiks.map((value) => value!.trim().padStart(10, "0")))];
  const cik = ciks[0];
  const currentYear = new Date().getUTCFullYear();
  const startYear = Number(body.start_year ?? Math.max(2009, currentYear - 4));
  const endYear = Number(body.end_year ?? currentYear);
  if (
    !Number.isInteger(startYear) ||
    !Number.isInteger(endYear) ||
    startYear < 2009 ||
    endYear > currentYear ||
    startYear > endYear
  ) {
    return Response.json(
      { error: "Choose a valid fiscal-year window from 2009 through the current year." },
      { status: 400, headers }
    );
  }
  try {
    if (ciks.length > 1 && body.recheck !== true) {
      return Response.json({ error: "Multiple companies require an explicit refresh request." }, { status: 400, headers });
    }
    const covered = ciks.length === 1 && await companyAlreadyLoaded(cik, startYear, endYear);
    if (covered && body.recheck !== true) {
      return Response.json({ status: "already_available", cik, message: "This company already has quarterly data for the requested years." }, { headers });
    }
    const agent = process.env.SEC_USER_AGENT?.trim();
    if (ciks.length === 1 && agent && agent.includes("@")) {
      try {
        const subRes = await fetch(`https://data.sec.gov/submissions/CIK${cik}.json`, {
          headers: { "User-Agent": agent, Accept: "application/json" },
          cache: "no-store",
        });
        if (subRes.ok) {
          const sub = (await subRes.json()) as {
            name?: string;
            filings?: { recent?: { form?: string[]; filingDate?: string[]; reportDate?: string[] } };
          };
          const forms = sub.filings?.recent?.form || [];
          const filingDates = sub.filings?.recent?.filingDate || [];
          const reportDates = sub.filings?.recent?.reportDate || [];
          const periodicYears = forms
            .map((f, i) =>
              f === "10-Q" || f === "10-K" ? Number(String(reportDates[i] || "").slice(0, 4)) : NaN
            )
            .filter((y) => Number.isInteger(y) && y >= 1990)
            .sort((a, b) => a - b);
          if (periodicYears.length === 0) {
            const latestDesc = forms[0]
              ? ` (latest SEC filing: ${forms[0]} on ${filingDates[0] || "unknown date"})`
              : "";
            return Response.json(
              {
                error: `${
                  sub.name || `CIK ${cik}`
                } has no 10-Q or 10-K filings disclosed to the SEC yet${latestDesc}. Quarterly data will be available after its first 10-Q or 10-K.`,
              },
              { status: 422, headers }
            );
          }
        }
      } catch {
        // Proceed with GitHub workflow dispatch if SEC precheck times out
      }
    }
    const labelText = ciks.length > 1 ? `${ciks.length} companies` : (process.env.NODE_ENV === "production" ? "" : String(body.label || "").trim().slice(0, 100)) || `CIK ${cik}`;
    const result = await dispatchWorkflow(
      "ingest-company-to-neon.yml",
      "Company request",
      {
        cik: ciks.join(","),
        start_year: String(startYear),
        end_year: String(endYear),
      },
      {
        kind: "company",
        label: `Company ingest (${labelText})`,
        params: {
          cik,
          ciks: ciks.join(","),
          company: labelText,
          start_year: startYear,
          end_year: endYear,
        },
      }
    );
    return Response.json(
      { ...result, cik, ciks, status: "queued" },
      { status: 202, headers }
    );
  } catch (err) {
    const status = (err as Error & { status?: number }).status || 503;
    return Response.json(
      { error: err instanceof Error ? err.message : "Unable to dispatch company ingestion." },
      { status, headers }
    );
  }
}
