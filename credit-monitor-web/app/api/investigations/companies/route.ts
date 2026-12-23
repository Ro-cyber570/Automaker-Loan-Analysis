import {
  getInvestigationConnectionString,
  readCompanyInvestigations,
  requireAdmin,
} from "../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  const connection = getInvestigationConnectionString();
  const auth = await requireAdmin(request);
  const isAdmin = auth.ok;
  if (!connection) {
    return Response.json({ source: "unconfigured", is_admin: isAdmin, companies: [], sectors: [] }, { headers });
  }
  const url = new URL(request.url);
  const filters = {
    company: url.searchParams.get("company") || "",
    sector: url.searchParams.get("sector") || "",
    status: url.searchParams.get("status") || "",
  };
  try {
    const data = await readCompanyInvestigations(connection, filters);
    return Response.json({ source: "live", is_admin: isAdmin, ...data }, { headers });
  } catch {
    return Response.json({ error: "Company investigations are currently unavailable." }, { status: 503, headers });
  }
}
