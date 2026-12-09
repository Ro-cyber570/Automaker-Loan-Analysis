import snapshot from "../../../lib/sec-snapshot.json" with { type: "json" };
import { normalizeRows } from "../../../lib/financials.ts";
import { readDatasetLoads, readPointInTime, readReportingView } from "../../../lib/reporting.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  const connection = process.env.NEON_DATABASE_URL;
  const cutoff = new URL(request.url).searchParams.get("as_of");
  if (cutoff !== null) {
    const parsed = new Date(cutoff);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(cutoff) || !Number.isFinite(parsed.getTime()) ||
        parsed.toISOString().slice(0, 10) !== cutoff || cutoff < "2009-01-01") {
      return Response.json({ error: "Provide an as-of date on or after 2009-01-01." }, { status: 400, headers });
    }
    if (!connection) {
      return Response.json({ error: "Historical filing data is currently unavailable." }, { status: 503, headers });
    }
    try {
      const rows = normalizeRows(await readPointInTime(connection, cutoff));
      return Response.json({ source: "live", as_of: cutoff, rows }, { headers });
    } catch {
      return Response.json({ error: "Historical filing data is currently unavailable." }, { status: 503, headers });
    }
  }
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
        error: "Financial data is currently unavailable. Try again shortly.",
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
      { source: "live", captured_at: latestLoad || null, rows, loads },
      { headers }
    );
  } catch {
    return Response.json(
      {
        error: "Financial data is currently unavailable. Try again shortly.",
      },
      { status: 503, headers }
    );
  }
}
