import { getInvestigationConnectionString, recordHumanDecision, requireAdmin } from "../../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function POST(
  request: Request,
  context: { params: Promise<{ id: string }> }
) {
  const auth = await requireAdmin(request);
  if (!auth.ok) {
    return Response.json({ error: auth.error }, { status: auth.status, headers });
  }
  const { id } = await context.params;
  if (!/^\d+$/.test(id)) {
    return Response.json({ error: "Invalid investigation ID." }, { status: 400, headers });
  }
  const connection = getInvestigationConnectionString();
  if (!connection) {
    return Response.json({ error: "Database connection is not configured." }, { status: 503, headers });
  }
  let body: { resolution_id?: number; approved?: boolean; note?: string };
  try {
    body = await request.json();
  } catch {
    return Response.json({ error: "Invalid JSON payload." }, { status: 400, headers });
  }
  if (!Number.isInteger(body?.resolution_id) || typeof body?.approved !== "boolean") {
    return Response.json({ error: "Provide integer resolution_id and boolean approved." }, { status: 400, headers });
  }
  try {
    const result = await recordHumanDecision(connection, {
      exceptionId: Number(id),
      resolutionId: body.resolution_id,
      approved: body.approved,
      reviewer: auth.actor,
      note: typeof body.note === "string" ? body.note : "",
    });
    return Response.json({ status: "ok", result }, { headers });
  } catch (err) {
    const message = err instanceof Error ? err.message : "Approval failed.";
    return Response.json({ error: message }, { status: 409, headers });
  }
}
