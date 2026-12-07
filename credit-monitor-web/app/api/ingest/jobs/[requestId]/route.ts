import { findRunByRequestId } from "../../../../../lib/github.server.ts";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(
  _request: Request,
  context: { params: Promise<{ requestId: string }> }
) {
  const { requestId } = await context.params;
  const decoded = decodeURIComponent(requestId || "").trim();
  if (!/^(Company|Sector) request [0-9a-f-]{8,64}$/i.test(decoded)) {
    return Response.json({ error: "Invalid request ID." }, { status: 400, headers });
  }
  try {
    const status = await findRunByRequestId(decoded);
    return Response.json(status, { headers });
  } catch (err) {
    return Response.json(
      { error: err instanceof Error ? err.message : "Unable to poll job status." },
      { status: 503, headers }
    );
  }
}
