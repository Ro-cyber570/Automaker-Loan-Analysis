import { getInvestigationConnectionString, readCompanyInvestigationDetail } from "../../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(
  _request: Request,
  context: { params: Promise<{ cik: string }> }
) {
  const { cik } = await context.params;
  if (!/^\d{1,10}$/.test(cik.trim())) {
    return Response.json({ error: "Invalid company identifier." }, { status: 400, headers });
  }
  const connection = getInvestigationConnectionString();
  if (!connection) {
    return Response.json({ error: "Database connection is not configured." }, { status: 503, headers });
  }
  try {
    const detail = await readCompanyInvestigationDetail(connection, cik);
    return Response.json(detail, { headers });
  } catch {
    return Response.json({ error: "Unable to load company investigation details." }, { status: 503, headers });
  }
}
