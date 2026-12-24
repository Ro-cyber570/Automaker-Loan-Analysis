import {
  getInvestigationConnectionString,
  requireAuthenticatedUser,
  submitExceptionDispute,
} from "../../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function POST(
  request: Request,
  context: { params: Promise<{ id: string }> }
) {
  const auth = await requireAuthenticatedUser(request);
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
  let body: {
    resolution_id?: number | string | null;
    parent_id?: number | string | null;
    reason?: string;
    supporting_evidence_refs?: string[];
  };
  try {
    body = await request.json();
  } catch {
    return Response.json({ error: "Invalid JSON payload." }, { status: 400, headers });
  }
  const reason = typeof body?.reason === "string" ? body.reason.trim() : "";
  const refs = Array.isArray(body?.supporting_evidence_refs)
    ? body.supporting_evidence_refs.filter((r): r is string => typeof r === "string" && r.trim().length > 0)
    : [];
  const rawParent = body?.parent_id !== null && body?.parent_id !== undefined && body?.parent_id !== "" ? Number(body.parent_id) : null;
  const parentId = rawParent !== null && Number.isInteger(rawParent) && rawParent > 0 ? rawParent : null;
  const rawResId = body?.resolution_id !== null && body?.resolution_id !== undefined && body?.resolution_id !== "" ? Number(body.resolution_id) : null;
  const resolutionId = rawResId !== null && Number.isInteger(rawResId) && rawResId > 0 ? rawResId : null;
  if (!reason) {
    return Response.json({ error: "Dispute reason or comment is required." }, { status: 400, headers });
  }
  if (reason.length > 2000) {
    return Response.json({ error: "Dispute reason must be 2000 characters or fewer." }, { status: 400, headers });
  }
  if (refs.length > 10 || refs.some((r) => r.length > 200)) {
    return Response.json({ error: "At most 10 evidence references (max 200 chars each) are permitted." }, { status: 400, headers });
  }
  if (parentId === null && refs.length === 0) {
    return Response.json({ error: "Supporting evidence reference is required to submit a dispute." }, { status: 400, headers });
  }
  try {
    const result = await submitExceptionDispute(connection, {
      exceptionId: Number(id),
      resolutionId,
      parentId,
      authorEmail: auth.actor,
      reason,
      supportingEvidenceRefs: refs,
    });
    return Response.json({ status: "ok", ...result }, { status: 201, headers });
  } catch (err) {
    const message = err instanceof Error ? err.message : "Unable to submit dispute.";
    return Response.json({ error: message }, { status: 400, headers });
  }
}
