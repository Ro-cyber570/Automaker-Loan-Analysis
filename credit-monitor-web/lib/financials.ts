export type Row = {
  cik: string;
  company: string;
  sic: string;
  industry: string;
  fiscal_year: number;
  fiscal_quarter: number;
  ranking_year: number;
  revenue_rank: number | null;
  period_end: string;
  accession: string;
  filing_url: string;
  filing_date: string;
  filing_lag_days: number | null;
  annual_revenue_usd_m: number | null;
  revenue_source_url: string | null;
  cash_usd_m: number | null;
  current_debt_usd_m: number | null;
  cash_to_current_debt: number | null;
  industrial_cash_usd_m: number | null;
  industrial_current_debt_usd_m: number | null;
  captive_finance_current_debt_usd_m: number | null;
  ocf_ytd_usd_m: number | null;
  capex_ytd_usd_m: number | null;
  ocf_quarter_usd_m: number | null;
  capex_quarter_usd_m: number | null;
  free_cash_flow_usd_m: number | null;
  cash_source_tag: string;
  debt_source_tags: string;
  ocf_source_tag: string;
  capex_source_tag: string;
  cash_basis: string;
  debt_basis: string;
  ocf_basis: string;
  capex_basis: string;
  data_status: string;
  review: string;
  api_verified_fields: string;
  source_mode?: string;
  is_selected?: boolean;
  [key: string]: unknown;
};

export type DatasetLoad = {
  signature: string;
  config: {
    start_year: number;
    end_year: number;
    sic_codes: string[];
    top_n: number;
    version?: string;
  };
  row_count: number;
  source_run_id: number;
  metric_coverage?: Record<string, { rows: number; available: Record<string, number> }>;
  loaded_at: string;
};

export type AuditItem = {
  dataset_signature?: string;
  sic?: string;
  cik: string;
  company: string;
  accession: string;
  period_end: string;
  field: string;
  filing_url: string;
  review: string;
  next_step: string;
  candidates: Array<{
    tag: string;
    taxonomy: string;
    label: string;
    statement: string;
    report: string;
    line: string;
    scope: string;
    quarters: number;
    unit: string;
    values: string[];
  }>;
};

export type Dataset = {
  source: "snapshot" | "neon";
  captured_at: string | null;
  rows: Row[];
  loads?: DatasetLoad[];
};

export type Rules = { cashDecline: number; coverage: number };
export type Signal = { kind: string; title: string; detail: string };

const numeric = [
  "fiscal_year",
  "fiscal_quarter",
  "ranking_year",
  "revenue_rank",
  "annual_revenue_usd_m",
  "cash_usd_m",
  "current_debt_usd_m",
  "cash_to_current_debt",
  "industrial_cash_usd_m",
  "industrial_current_debt_usd_m",
  "captive_finance_current_debt_usd_m",
  "ocf_ytd_usd_m",
  "capex_ytd_usd_m",
  "ocf_quarter_usd_m",
  "capex_quarter_usd_m",
  "free_cash_flow_usd_m",
];

function computeFilingLagDays(filingDate: unknown, periodEnd: unknown): number | null {
  if (typeof filingDate !== "string" || typeof periodEnd !== "string") return null;
  const f = Date.parse(filingDate);
  const p = Date.parse(periodEnd);
  if (!Number.isFinite(f) || !Number.isFinite(p)) return null;
  return Math.round((f - p) / 86_400_000);
}

export function normalizeRows(input: Record<string, unknown>[]): Row[] {
  return input.map((raw) => {
    const r = { ...raw };
    if (r.ranking_year == null || r.ranking_year === "") {
      r.ranking_year = r.fiscal_year;
    }
    for (const key of numeric) {
      r[key] = raw[key] === "" || raw[key] == null ? null : Number(raw[key]);
      if (r[key] !== null && !Number.isFinite(r[key]))
        throw Error("Invalid financial value");
    }
    if (r.ranking_year == null) r.ranking_year = r.fiscal_year;
    for (const key of [
      "cik",
      "company",
      "sic",
      "period_end",
      "filing_url",
      "fiscal_year",
      "fiscal_quarter",
    ])
      if (r[key] == null || r[key] === "")
        throw Error("Incomplete financial record");
    if (!/^\d{10}$/.test(String(r.cik)))
      throw Error("Invalid company identifier");
    for (const key of ["filing_url", "revenue_source_url"] as const) {
      if (key === "revenue_source_url" && (r[key] == null || r[key] === "")) {
        r[key] = null;
        continue;
      }
      const url = new URL(String(r[key]));
      if (url.protocol !== "https:" || url.hostname !== "www.sec.gov")
        throw Error("Invalid filing source");
    }
    for (const textKey of [
      "cash_source_tag",
      "debt_source_tags",
      "ocf_source_tag",
      "capex_source_tag",
      "cash_basis",
      "debt_basis",
      "ocf_basis",
      "capex_basis",
      "api_verified_fields",
      "review",
    ]) {
      r[textKey] = r[textKey] == null ? "" : String(r[textKey]);
    }
    r.filing_lag_days = computeFilingLagDays(r.filing_date, r.period_end);
    return r as Row;
  });
}

export function effectiveLiquidity(r: Row, stripCaptive: boolean) {
  if (!stripCaptive) {
    return {
      cash: r.cash_usd_m,
      debt: r.current_debt_usd_m,
      coverage: r.cash_to_current_debt,
      captiveDebt: r.captive_finance_current_debt_usd_m,
      stripped: false,
    };
  }
  const hasIndustrialSplit =
    r.industrial_cash_usd_m != null || r.industrial_current_debt_usd_m != null;
  if (!hasIndustrialSplit) {
    return {
      cash: r.cash_usd_m,
      debt: r.current_debt_usd_m,
      coverage: r.cash_to_current_debt,
      captiveDebt: r.captive_finance_current_debt_usd_m,
      stripped: false,
    };
  }
  const cash = r.industrial_cash_usd_m ?? r.cash_usd_m;
  const debt = r.industrial_current_debt_usd_m ?? r.current_debt_usd_m;
  const coverage = cash != null && debt != null && debt > 0 ? cash / debt : null;
  return {
    cash,
    debt,
    coverage,
    captiveDebt: r.captive_finance_current_debt_usd_m,
    stripped: true,
  };
}

export function liquidityChanges(r: Row, rows: Row[]) {
  const prevYear = r.fiscal_quarter === 1 ? r.fiscal_year - 1 : r.fiscal_year;
  const prevQ = r.fiscal_quarter === 1 ? 4 : r.fiscal_quarter - 1;
  const qoqRow = rows.find(
    (p) => p.cik === r.cik && p.fiscal_year === prevYear && p.fiscal_quarter === prevQ
  );
  const yoyRow = rows.find(
    (p) =>
      p.cik === r.cik &&
      p.fiscal_year === r.fiscal_year - 1 &&
      p.fiscal_quarter === r.fiscal_quarter
  );
  const delta = (cur: Row, prev?: Row) => {
    if (!prev || cur.cash_usd_m == null || prev.cash_usd_m == null || prev.cash_usd_m <= 0) {
      return { pct: null, basisMismatch: false };
    }
    if (cur.cash_basis && prev.cash_basis && cur.cash_basis !== prev.cash_basis) {
      return { pct: null, basisMismatch: true };
    }
    return { pct: (cur.cash_usd_m / prev.cash_usd_m - 1) * 100, basisMismatch: false };
  };
  return {
    qoq: delta(r, qoqRow),
    yoy: delta(r, yoyRow),
  };
}

export function companies(rows: Row[]) {
  const map = new Map<string, Row>();
  for (const r of rows) {
    const previous = map.get(r.cik);
    if (!previous || r.period_end > previous.period_end) map.set(r.cik, r);
  }
  return [...map.values()].sort((a, b) => a.company.localeCompare(b.company));
}

export function signals(r: Row, rows: Row[], rules: Rules, stripCaptive = false): Signal[] {
  const out: Signal[] = [];
  const lastYear = rows.find(
    (p) =>
      p.cik === r.cik &&
      p.fiscal_year === r.fiscal_year - 1 &&
      p.fiscal_quarter === r.fiscal_quarter
  );
  const basisCompatible =
    !r.cash_basis || !lastYear?.cash_basis || r.cash_basis === lastYear.cash_basis;
  const curLiq = effectiveLiquidity(r, stripCaptive);
  const prevLiq = lastYear ? effectiveLiquidity(lastYear, stripCaptive) : null;
  if (
    basisCompatible &&
    curLiq.cash != null &&
    prevLiq?.cash != null &&
    prevLiq.cash > 0
  ) {
    const delta = (curLiq.cash / prevLiq.cash - 1) * 100;
    if (delta <= -rules.cashDecline + 1e-9)
      out.push({
        kind: "cash",
        title: "Cash balance declined",
        detail: `${Math.abs(delta).toFixed(
          1
        )}% below the same fiscal quarter last year.`,
      });
  }
  if (curLiq.coverage != null && curLiq.coverage < rules.coverage)
    out.push({
      kind: "coverage",
      title: "Cash below coverage threshold",
      detail: `Cash / current debt is ${curLiq.coverage.toFixed(
        2
      )}× against your ${rules.coverage.toFixed(2)}× review threshold.`,
    });
  const year = r.fiscal_quarter === 1 ? r.fiscal_year - 1 : r.fiscal_year,
    quarter = r.fiscal_quarter === 1 ? 4 : r.fiscal_quarter - 1;
  const previous = rows.find(
    (p) => p.cik === r.cik && p.fiscal_year === year && p.fiscal_quarter === quarter
  );
  if (
    r.ocf_quarter_usd_m != null &&
    r.ocf_quarter_usd_m < 0 &&
    previous?.ocf_quarter_usd_m != null &&
    previous.ocf_quarter_usd_m < 0
  )
    out.push({
      kind: "cashflow",
      title: "Two quarters of negative operating cash flow",
      detail:
        "Both the latest and preceding fiscal quarter have negative operating cash flow.",
    });
  return out;
}

export function money(v: number | null | undefined) {
  if (v == null) return "Unavailable";
  const n = Math.abs(v);
  return (
    (v < 0 ? "−" : "") +
    "$" +
    (n >= 1000 ? (n / 1000).toFixed(1) + "B" : n.toFixed(n < 10 ? 1 : 0) + "M")
  );
}

export function ratio(v: number | null | undefined) {
  return v == null ? "Unavailable" : v.toFixed(2) + "×";
}

export function shortName(s: string) {
  return s
    .replace(
      /,?\s+(INCORPORATED|CORPORATION|INC\.?|CORP\.?|CO\.?|COMPANY)$/i,
      ""
    )
    .replace(/\b\w+/g, (w) =>
      ["GM", "USA"].includes(w) ? w : w[0] + w.slice(1).toLowerCase()
    );
}

export function industryName(
  s: string,
  rawIndustry?: string,
  sectorMap?: Record<string, string>
) {
  if (rawIndustry && rawIndustry.trim() && rawIndustry.toUpperCase() !== "UNCLASSIFIED") {
    return rawIndustry
      .toLowerCase()
      .replace(/\b\w+/g, (w) => (w === "and" || w === "of" ? w : w[0].toUpperCase() + w.slice(1)));
  }
  const padded = String(s || "").padStart(4, "0");
  if (sectorMap && sectorMap[padded]) {
    return sectorMap[padded];
  }
  return `SEC Sector ${padded}`;
}

export function csvText(rows: Row[]) {
  if (!rows.length) return "";
  const columns = Object.keys(rows[0]);
  const cell = (value: unknown) => {
    let s = value == null ? "" : String(value);
    if (typeof value === "string" && /^[=+\-@\t\r]/.test(s)) s = "'" + s;
    return '"' + s.replaceAll('"', '""') + '"';
  };
  return [
    columns.map(cell).join(","),
    ...rows.map((r) => columns.map((k) => cell(r[k])).join(",")),
  ].join("\r\n");
}

export function buildReviewMemoMarkdown(
  r: Row,
  rows: Row[],
  rules: Rules,
  auditItems: AuditItem[] = []
): string {
  const activeSignals = signals(r, rows, rules);
  const changes = liquidityChanges(r, rows);
  const fmtPct = (x: { pct: number | null; basisMismatch: boolean }) =>
    x.basisMismatch
      ? "Incompatible metric basis"
      : x.pct == null
      ? "Unavailable"
      : `${x.pct >= 0 ? "+" : ""}${x.pct.toFixed(1)}%`;
  const lines = [
    `# CreditScope Analyst Review Record — ${r.company}`,
    ``,
    `- **CIK:** \`${r.cik}\` | **SIC:** \`${r.sic}\` (${industryName(r.sic, r.industry)})`,
    `- **Period:** FY ${r.fiscal_year} Q${r.fiscal_quarter} (Period End: \`${r.period_end}\`)`,
    `- **Filed:** \`${r.filing_date}\`${r.filing_lag_days != null ? ` (${r.filing_lag_days} days lag)` : ""}`,
    `- **Accession:** \`${r.accession}\``,
    `- **SEC Filing URL:** ${r.filing_url}`,
    r.revenue_source_url ? `- **Annual Revenue Filing URL:** ${r.revenue_source_url}` : "",
    ``,
    `## Financial Position`,
    `| Metric | Value | Source Tag | Metric Basis |`,
    `| --- | ---: | --- | --- |`,
    `| Cash & equivalents | ${money(r.cash_usd_m)} | \`${r.cash_source_tag || "N/A"}\` | \`${r.cash_basis || "N/A"}\` |`,
    `| Current debt | ${money(r.current_debt_usd_m)} | \`${r.debt_source_tags || "N/A"}\` | \`${r.debt_basis || "N/A"}\` |`,
    `| Cash / current debt | ${ratio(r.cash_to_current_debt)} | derived | — |`,
    `| Operating cash flow (Qtr) | ${money(r.ocf_quarter_usd_m)} | \`${r.ocf_source_tag || "N/A"}\` | \`${r.ocf_basis || "N/A"}\` |`,
    `| Capital spending (Qtr) | ${money(r.capex_quarter_usd_m)} | \`${r.capex_source_tag || "N/A"}\` | \`${r.capex_basis || "N/A"}\` |`,
    `| Free cash flow (Qtr) | ${money(r.free_cash_flow_usd_m)} | derived | — |`,
    ``,
    `## Liquidity Change Detection`,
    `- **QoQ Cash Delta:** ${fmtPct(changes.qoq)}`,
    `- **YoY Cash Delta:** ${fmtPct(changes.yoy)}`,
    ``,
    `## Provenance & Verification`,
    `- **Data Status:** \`${r.data_status}\``,
    `- **CompanyFacts Verified Fields:** \`${r.api_verified_fields || "None"}\``,
    `- **Review Note:** ${r.review || "None — all tracked metrics resolved."}`,
    ``,
    `## Triggered Screening Signals`,
    ...(activeSignals.length
      ? activeSignals.map((s) => `- **${s.title}:** ${s.detail}`)
      : [`- None triggered under current thresholds.`]),
  ];
  if (auditItems.length) {
    lines.push(``, `## Audit Queue Candidates`);
    for (const item of auditItems) {
      lines.push(`- **${item.field}** (${item.next_step}): ${item.review}`);
      for (const c of item.candidates.slice(0, 5)) {
        lines.push(`  - \`${c.tag}\` (${c.scope}): ${c.label} -> ${c.values.join(", ") || "empty"}`);
      }
    }
  }
  return lines.filter((line) => line !== undefined).join("\n");
}
