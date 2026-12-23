import { getInvestigationConnectionString, readInvestigationDetail } from "../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(
  _request: Request,
  context: { params: Promise<{ id: string }> }
) {
  const { id } = await context.params;
  if (!/^\d+$/.test(id)) {
    return Response.json({ error: "Invalid investigation ID." }, { status: 400, headers });
  }
  const connection = getInvestigationConnectionString();
  if (!connection) {
    return Response.json({ error: "Database connection is not configured." }, { status: 503, headers });
  }
  try {
    const detail = await readInvestigationDetail(connection, Number(id));
    if (!detail) {
      return Response.json({ error: "Investigation not found." }, { status: 404, headers });
    }
    return Response.json({ source: "live", ...detail }, { headers });
  } catch {
    return Response.json({ error: "Investigation detail is currently unavailable." }, { status: 503, headers });
  }
}
