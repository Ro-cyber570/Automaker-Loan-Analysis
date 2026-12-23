import { enqueueInvestigationJob, getInvestigationConnectionString, requireAdmin } from "../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function POST(request: Request) {
  const auth = await requireAdmin(request);
  if (!auth.ok) {
    return Response.json({ error: auth.error }, { status: auth.status, headers });
  }
  const connection = getInvestigationConnectionString();
  if (!connection) {
    return Response.json({ error: "Database connection is not configured." }, { status: 503, headers });
  }
  let body: { cik?: string; accession?: string; period_end?: string; metric?: string; quarter?: number };
  try {
    body = await request.json();
  } catch {
    return Response.json({ error: "Invalid JSON payload." }, { status: 400, headers });
  }
  if (
    typeof body?.cik !== "string" || !/^\d{1,10}$/.test(body.cik.trim()) ||
    typeof body?.accession !== "string" || !/^\d{10}-\d{2}-\d{6}$/.test(body.accession) ||
    typeof body?.period_end !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(body.period_end) ||
    (body?.metric !== "current_debt_usd_m" && body?.metric !== "capex_ytd_usd_m") ||
    !Number.isInteger(body?.quarter) || body.quarter! < 1 || body.quarter! > 4
  ) {
    return Response.json({ error: "Invalid investigation trigger parameters." }, { status: 400, headers });
  }
  try {
    const result = await enqueueInvestigationJob(connection, {
      cik: body.cik.trim().padStart(10, "0"),
      accession: body.accession,
      period_end: body.period_end,
      metric: body.metric,
      quarter: body.quarter,
      requestedBy: auth.actor,
    });
    return Response.json(result, { status: result.deduplicated ? 200 : 202, headers });
  } catch {
    return Response.json({ error: "Unable to enqueue investigation job." }, { status: 503, headers });
  }
}
