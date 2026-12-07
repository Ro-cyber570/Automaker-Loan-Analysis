export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  const connection = process.env.NEON_DATABASE_URL?.trim();
  if (!connection) {
    return Response.json(
      { error: "Configure NEON_DATABASE_URL on the server before downloading Power BI connection files." },
      { status: 503, headers }
    );
  }
  let server = "";
  let database = "";
  try {
    const parsed = new URL(connection);
    server = parsed.port && parsed.port !== "5432"
      ? `${parsed.hostname},${parsed.port}`
      : parsed.hostname;
    database = parsed.pathname.replace(/^\/+/, "");
  } catch {
    return Response.json(
      { error: "Invalid NEON_DATABASE_URL format on server." },
      { status: 500, headers }
    );
  }
  if (!server || !database) {
    return Response.json(
      { error: "Server NEON_DATABASE_URL is missing host or database name." },
      { status: 500, headers }
    );
  }

  const url = new URL(request.url);
  const format = url.searchParams.get("format") || "pbids";

  if (format === "pq") {
    const pq = `// Power BI Power Query (M) — CreditScope Neon Reporting Views
// Paste into Power BI Desktop: Get Data -> Blank Query -> Advanced Editor
let
    Source = PostgreSQL.Database("${server}", "${database}"),
    WatchlistView = Source{[Schema="public", Item="v_watchlist_financials"]}[Data],
    Typed = Table.TransformColumnTypes(WatchlistView, {
        {"fiscal_year", Int64.Type},
        {"fiscal_quarter", Int64.Type},
        {"ranking_year", Int64.Type},
        {"revenue_rank", Int64.Type},
        {"period_end", type date},
        {"filing_date", type date},
        {"annual_revenue_usd_m", type number},
        {"cash_usd_m", type number},
        {"current_debt_usd_m", type number},
        {"cash_to_current_debt", type number},
        {"industrial_cash_usd_m", type number},
        {"industrial_current_debt_usd_m", type number},
        {"captive_finance_current_debt_usd_m", type number},
        {"ocf_quarter_usd_m", type number},
        {"capex_quarter_usd_m", type number},
        {"free_cash_flow_usd_m", type number}
    })
in
    Typed
`;
    return new Response(pq, {
      status: 200,
      headers: {
        ...headers,
        "Content-Type": "text/plain; charset=utf-8",
        "Content-Disposition": 'attachment; filename="creditscope-powerquery.pq"',
      },
    });
  }

  // Microsoft Power BI Data Source (.pbids) schema — stores no credentials.
  const pbids = {
    version: "0.1",
    connections: [
      {
        details: {
          protocol: "postgresql",
          address: {
            server,
            database,
          },
          authentication: null,
          query: null,
        },
        options: {},
        mode: "Import",
      },
    ],
  };
  return new Response(JSON.stringify(pbids, null, 2), {
    status: 200,
    headers: {
      ...headers,
      "Content-Type": "application/json; charset=utf-8",
      "Content-Disposition": 'attachment; filename="creditscope-neon.pbids"',
    },
  });
}
