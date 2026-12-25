import { getInvestigationConnectionString, readInvestigations } from "../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export async function GET() {
  const connection = getInvestigationConnectionString() || process.env.NEON_DATABASE_URL?.trim() || "";
  if (!connection) {
    return Response.json({ status: "ok", mode: "snapshot", db: "unconfigured" });
  }
  try {
    await readInvestigations(connection, {});
    return Response.json({ status: "ok", db: "connected" });
  } catch {
    return Response.json({ status: "error", db: "unavailable" }, { status: 503 });
  }
}
