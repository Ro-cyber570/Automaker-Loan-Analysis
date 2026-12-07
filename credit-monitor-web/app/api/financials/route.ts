import snapshot from "../../../lib/sec-snapshot.json" with { type: "json" };
import { normalizeRows } from "../../../lib/financials.ts";
import { readDatasetLoads, readReportingView } from "../../../lib/reporting.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET() {
  const connection = process.env.NEON_DATABASE_URL;
  if (!connection) {
    if (process.env.SEC_SNAPSHOT_PREVIEW === "1") {
      return Response.json(
        {
          source: "snapshot",
          captured_at: snapshot.captured_at,
          rows: normalizeRows(snapshot.rows),
          loads: [],
        },
        { headers }
      );
    }
    return Response.json(
      {
        error:
          "Set NEON_DATABASE_URL in the server environment and restart the dashboard.",
      },
      { status: 503, headers }
    );
  }
  try {
    const [rawRows, loads] = await Promise.all([
      readReportingView(connection),
      readDatasetLoads(connection),
    ]);
    const rows = normalizeRows(rawRows);
    const latestLoad = rows
      .map((row) => String(row.loaded_at || ""))
      .filter(Boolean)
      .sort()
      .at(-1);
    return Response.json(
      { source: "neon", captured_at: latestLoad || null, rows, loads },
      { headers }
    );
  } catch {
    return Response.json(
      {
        error:
          "Unable to read public.v_sector_financials. Check the server connection and the reporting role's SELECT permission.",
      },
      { status: 503, headers }
    );
  }
}
