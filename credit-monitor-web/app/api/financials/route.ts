import snapshot from "../../../lib/sec-snapshot.json" with { type: "json" };
import { normalizeRows } from "../../../lib/financials.ts";
import {
  MAX_REPORTING_PAGE_SIZE,
  readDatasetLoads,
  readPointInTime,
  readReportingPage,
} from "../../../lib/reporting.server.mjs";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

function parseFilterOptions(url: URL) {
  const rawLimit = url.searchParams.get("limit");
  const rawOffset = url.searchParams.get("offset");
  const rawCiks = url.searchParams.get("ciks");
  const rawSic = url.searchParams.get("sic");
  const rawStart = url.searchParams.get("start_year");
  const rawEnd = url.searchParams.get("end_year");

  const limit = rawLimit !== null ? Number(rawLimit) : null;
  const offset = rawOffset !== null ? Number(rawOffset) : 0;
  if (limit !== null && (!Number.isInteger(limit) || limit < 1 || limit > MAX_REPORTING_PAGE_SIZE)) {
    return { error: `limit must be an integer between 1 and ${MAX_REPORTING_PAGE_SIZE}.` };
  }
  if (!Number.isInteger(offset) || offset < 0) {
    return { error: "offset must be a non-negative integer." };
  }
  const ciks = rawCiks
    ? rawCiks.split(",").map((s) => s.trim().padStart(10, "0")).filter((s) => /^\d{10}$/.test(s))
    : [];
  const sics = rawSic
    ? rawSic.split(",").map((s) => s.trim().padStart(4, "0")).filter((s) => /^\d{4}$/.test(s))
    : [];
  const startYear = rawStart !== null && /^\d{4}$/.test(rawStart) ? Number(rawStart) : null;
  const endYear = rawEnd !== null && /^\d{4}$/.test(rawEnd) ? Number(rawEnd) : null;
  return {
    limit: limit ?? MAX_REPORTING_PAGE_SIZE,
    offset,
    ciks,
    sics,
    startYear,
    endYear,
  };
}

export async function GET(request: Request) {
  const connection = process.env.NEON_DATABASE_URL;
  const url = new URL(request.url);
  const cutoff = url.searchParams.get("as_of");
  const parsedOpts = parseFilterOptions(url);
  if ("error" in parsedOpts) {
    return Response.json({ error: parsedOpts.error }, { status: 400, headers });
  }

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
      let rows = normalizeRows(await readPointInTime(connection, cutoff));
      if (parsedOpts.ciks.length) {
        const set = new Set(parsedOpts.ciks);
        rows = rows.filter((r) => set.has(r.cik));
      }
      if (parsedOpts.sics.length) {
        const set = new Set(parsedOpts.sics);
        rows = rows.filter((r) => set.has(r.sic));
      }
      const total = rows.length;
      const paged = rows.slice(parsedOpts.offset, parsedOpts.offset + parsedOpts.limit);
      return Response.json(
        {
          source: "live",
          as_of: cutoff,
          rows: paged,
          pagination: {
            total,
            limit: parsedOpts.limit,
            offset: parsedOpts.offset,
            has_more: parsedOpts.offset + paged.length < total,
          },
        },
        { headers }
      );
    } catch {
      return Response.json({ error: "Historical filing data is currently unavailable." }, { status: 503, headers });
    }
  }
  if (!connection) {
    if (process.env.SEC_SNAPSHOT_PREVIEW === "1") {
      const allRows = normalizeRows(snapshot.rows);
      const paged = allRows.slice(parsedOpts.offset, parsedOpts.offset + parsedOpts.limit);
      return Response.json(
        {
          source: "snapshot",
          captured_at: snapshot.captured_at,
          rows: paged,
          loads: [],
          pagination: {
            total: allRows.length,
            limit: parsedOpts.limit,
            offset: parsedOpts.offset,
            has_more: parsedOpts.offset + paged.length < allRows.length,
          },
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
    const [page, loads] = await Promise.all([
      readReportingPage(connection, parsedOpts),
      readDatasetLoads(connection),
    ]);
    const rows = normalizeRows(page.rows);
    const latestLoad = rows
      .map((row) => String(row.loaded_at || ""))
      .filter(Boolean)
      .sort()
      .at(-1);
    return Response.json(
      {
        source: "live",
        captured_at: latestLoad || null,
        rows,
        loads,
        summary: page.summary,
        pagination: page.pagination,
      },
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
