import { readAuditByAccession } from "../../../../lib/reporting.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(
  _request: Request,
  context: { params: Promise<{ accession: string }> }
) {
  const { accession } = await context.params;
  if (!/^\d{10}-\d{2}-\d{6}$/.test(accession)) {
    return Response.json({ error: "Invalid SEC accession format." }, { status: 400, headers });
  }
  const connection = process.env.NEON_DATABASE_URL;
  if (!connection) {
    return Response.json(
      { source: "snapshot", accession, items: [] },
      { headers }
    );
  }
  try {
    const items = await readAuditByAccession(connection, accession);
    return Response.json({ source: "live", accession, items }, { headers });
  } catch {
    return Response.json(
      { error: "Filing evidence is currently unavailable." },
      { status: 503, headers }
    );
  }
}
