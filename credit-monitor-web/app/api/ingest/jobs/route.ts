import { listWorkflowHistory } from "../../../../lib/github.server.ts";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET() {
  try {
    const history = await listWorkflowHistory();
    return Response.json(history, { headers });
  } catch (err) {
    return Response.json(
      { error: err instanceof Error ? err.message : "Unable to load workflow history." },
      { status: 503, headers }
    );
  }
}
