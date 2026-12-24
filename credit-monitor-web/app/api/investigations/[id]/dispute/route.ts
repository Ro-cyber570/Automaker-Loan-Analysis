import crypto from "node:crypto";
import {
  getInvestigationConnectionString,
  submitExceptionDispute,
} from "../../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

function resolveVisitorActor(request: Request): string {
  const oaiEmail = request.headers.get("oai-authenticated-user-email")?.trim();
  if (oaiEmail) return oaiEmail;
  const fwd = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim() || request.headers.get("x-real-ip")?.trim() || "";
  if (!fwd) return "anonymous-visitor";
  const hash = crypto.createHash("sha256").update(fwd).digest("hex").slice(0, 8);
  return `visitor-${hash}`;
}

export async function POST(
  request: Request,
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
  const rawParent = body?.parent_id !== null && body?.parent_id !== undefined && String(body.parent_id) !== "" ? Number(body.parent_id) : null;
  const parentId = rawParent !== null && Number.isInteger(rawParent) && rawParent > 0 ? rawParent : null;
  const rawResId = body?.resolution_id !== null && body?.resolution_id !== undefined && String(body.resolution_id) !== "" ? Number(body.resolution_id) : null;
  const resolutionId = rawResId !== null && Number.isInteger(rawResId) && rawResId > 0 ? rawResId : null;
  if (!reason) {
    return Response.json({ error: "Comment or financial question is required." }, { status: 400, headers });
  }
  if (reason.length > 2000) {
    return Response.json({ error: "Comment must be 2000 characters or fewer." }, { status: 400, headers });
  }
  if (refs.length > 10 || refs.some((r) => r.length > 200)) {
    return Response.json({ error: "At most 10 evidence references (max 200 chars each) are permitted." }, { status: 400, headers });
  }
  const actor = resolveVisitorActor(request);
  try {
    const result = await submitExceptionDispute(connection, {
      exceptionId: Number(id),
      resolutionId,
      parentId,
      authorEmail: actor,
      reason,
      supportingEvidenceRefs: refs,
    });
    return Response.json({ status: "ok", ...result }, { status: 201, headers });
  } catch (err) {
    const statusCode = (err as { statusCode?: number })?.statusCode === 429 ? 429 : 400;
    const message = err instanceof Error ? err.message : "Unable to post comment.";
    return Response.json({ error: message }, { status: statusCode, headers });
  }
}
