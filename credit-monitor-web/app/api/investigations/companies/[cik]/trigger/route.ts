import { enqueueCompanyInvestigations, getInvestigationConnectionString, requireAdmin } from "../../../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function POST(
  request: Request,
  context: { params: Promise<{ cik: string }> }
) {
  const auth = await requireAdmin(request);
  if (!auth.ok) {
    return Response.json({ error: auth.error }, { status: auth.status, headers });
  }
  const { cik } = await context.params;
  if (!/^\d{1,10}$/.test(cik.trim())) {
    return Response.json({ error: "Invalid company identifier." }, { status: 400, headers });
  }
  const connection = getInvestigationConnectionString();
  if (!connection) {
    return Response.json({ error: "Database connection is not configured." }, { status: 503, headers });
  }
  let maxJobs = 5;
  try {
    const body = await request.json();
    if (Number.isInteger(body?.max_jobs) && body.max_jobs >= 1 && body.max_jobs <= 10) {
      maxJobs = body.max_jobs;
    }
  } catch {
    // Optional JSON body
  }
  try {
    const result = await enqueueCompanyInvestigations(connection, {
      cik,
      requestedBy: auth.actor,
      maxJobs,
    });
    return Response.json(result, { status: 202, headers });
  } catch {
    return Response.json({ error: "Unable to enqueue company investigations." }, { status: 503, headers });
  }
}
