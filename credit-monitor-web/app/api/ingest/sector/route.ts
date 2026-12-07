import { dispatchWorkflow } from "../../../../lib/github.server.ts";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function POST(request: Request) {
  let body: {
    industries?: string;
    industry_names?: string;
    start_year?: number;
    end_year?: number;
    top_n?: number;
  };
  try {
    body = await request.json();
  } catch {
    return Response.json({ error: "Invalid JSON payload." }, { status: 400, headers });
  }
  const sics = String(body.industries || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean)
    .map((s) => s.padStart(4, "0"));
  if (!sics.length || sics.length > 5 || sics.some((s) => !/^\d{4}$/.test(s))) {
    return Response.json(
      { error: "Provide 1 to 5 valid 4-digit SEC SIC codes." },
      { status: 400, headers }
    );
  }
  const currentYear = new Date().getUTCFullYear();
  const startYear = Number(body.start_year ?? 2021);
  const endYear = Number(body.end_year ?? currentYear - 1);
  const topN = Number(body.top_n ?? 5);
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
  if (!Number.isInteger(topN) || topN < 1 || topN > 10) {
    return Response.json({ error: "top_n must be between 1 and 10." }, { status: 400, headers });
  }
  try {
    const uniqueSics = [...new Set(sics)];
    const names = String(body.industry_names || "").trim() || uniqueSics.join(", ");
    const result = await dispatchWorkflow(
      "load-sectors-to-neon.yml",
      "Sector request",
      {
        industries: uniqueSics.join(","),
        start_year: String(startYear),
        end_year: String(endYear),
        top_n: String(topN),
        preview_only: "false",
      },
      {
        kind: "sector",
        label: `Sector ingest (${names})`,
        params: {
          industries: uniqueSics.join(","),
          industry_names: names,
          start_year: startYear,
          end_year: endYear,
          top_n: topN,
        },
      }
    );
    return Response.json(
      { ...result, industries: uniqueSics, status: "queued" },
      { status: 202, headers }
    );
  } catch (err) {
    const status = (err as Error & { status?: number }).status || 503;
    return Response.json(
      { error: err instanceof Error ? err.message : "Unable to dispatch sector ingestion." },
      { status, headers }
    );
  }
}
