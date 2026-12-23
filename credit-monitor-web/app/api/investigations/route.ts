import { getInvestigationConnectionString, readInvestigations } from "../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  const connection = getInvestigationConnectionString();
  if (!connection) {
    return Response.json({ source: "unconfigured", items: [] }, { headers });
  }
  const url = new URL(request.url);
  const filters = {
    company: url.searchParams.get("company") || "",
    metric: url.searchParams.get("metric") || "",
    quarter: url.searchParams.get("quarter") || "",
    status: url.searchParams.get("status") || "",
  };
  try {
    const items = await readInvestigations(connection, filters);
    return Response.json({ source: "live", items }, { headers });
  } catch {
    return Response.json({ error: "Investigations are currently unavailable." }, { status: 503, headers });
  }
}
