import {
  getInvestigationConnectionString,
  readCompanyInvestigations,
  requireAdmin,
  requireAuthenticatedUser,
} from "../../../../lib/investigations.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  const connection = getInvestigationConnectionString();
  const [adminAuth, userAuth] = await Promise.all([
    requireAdmin(request),
    requireAuthenticatedUser(request),
  ]);
  const isAdmin = adminAuth.ok;
  const isAuthenticated = userAuth.ok;
  const actor = userAuth.ok ? userAuth.actor : adminAuth.ok ? adminAuth.actor : null;
  if (!connection) {
    return Response.json(
      { source: "unconfigured", is_admin: isAdmin, is_authenticated: isAuthenticated, actor, companies: [], sectors: [] },
      { headers }
    );
  }
  const url = new URL(request.url);
  const filters = {
    company: url.searchParams.get("company") || "",
    sector: url.searchParams.get("sector") || "",
    status: url.searchParams.get("status") || "",
    metric: url.searchParams.get("metric") || "",
    period: url.searchParams.get("period") || "",
  };
  try {
    const data = await readCompanyInvestigations(connection, filters);
    return Response.json(
      { source: "live", is_admin: isAdmin, is_authenticated: isAuthenticated, actor, ...data },
      { headers }
    );
  } catch {
    return Response.json({ error: "Company investigations are currently unavailable." }, { status: 503, headers });
  }
}
