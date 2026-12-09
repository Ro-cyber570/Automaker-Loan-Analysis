import { dispatchWorkflow } from "../../../../lib/github.server.ts";
import { captchaRequired, companyAlreadyLoaded, verifyIngestionCaptcha } from "../../../../lib/ingest.server.ts";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function POST(request: Request) {
  let body: { cik?: string; label?: string; start_year?: number; end_year?: number; captcha_token?: string; recheck?: boolean };
  try {
    body = await request.json();
    if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error();
  } catch {
    return Response.json({ error: "Invalid JSON payload." }, { status: 400, headers });
  }
  const cikRaw = String(body.cik || "").trim();
  if (!/^\d{1,10}$/.test(cikRaw)) {
    return Response.json({ error: "Provide a valid 1-10 digit SEC CIK." }, { status: 400, headers });
  }
  const cik = cikRaw.padStart(10, "0");
  const currentYear = new Date().getUTCFullYear();
  const startYear = Number(body.start_year ?? Math.max(2021, currentYear - 4));
  const endYear = Number(body.end_year ?? currentYear);
  if (
    !Number.isInteger(startYear) ||
    !Number.isInteger(endYear) ||
    startYear < 2009 ||
    endYear > currentYear ||
    startYear > endYear ||
    endYear - startYear > 5
  ) {
    return Response.json(
      { error: "Choose a valid fiscal-year window (max 5 years, from 2009 through current year)." },
      { status: 400, headers }
    );
  }
  try {
    const covered = await companyAlreadyLoaded(cik, startYear, endYear);
    if (covered && !(body.recheck === true && !captchaRequired())) {
      return Response.json({ status: "already_available", cik, message: "This company already has quarterly data for the requested years." }, { headers });
    }
    await verifyIngestionCaptcha(body.captcha_token);
    const agent = process.env.SEC_USER_AGENT?.trim();
    if (agent && agent.includes("@")) {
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
    const labelText = (captchaRequired() ? "" : String(body.label || "").trim().slice(0, 100)) || `CIK ${cik}`;
    const result = await dispatchWorkflow(
      "ingest-company-to-neon.yml",
      "Company request",
      {
        cik,
        start_year: String(startYear),
        end_year: String(endYear),
      },
      {
        kind: "company",
        label: `Company ingest (${labelText})`,
        params: {
          cik,
          company: labelText,
          start_year: startYear,
          end_year: endYear,
        },
      }
    );
    return Response.json(
      { ...result, cik, status: "queued" },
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
