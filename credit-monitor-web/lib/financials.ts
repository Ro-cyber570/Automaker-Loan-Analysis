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
  industrial_cash_source?: string | null;
  industrial_current_debt_usd_m: number | null;
  captive_finance_current_debt_usd_m: number | null;
  ocf_ytd_usd_m: number | null;
  capex_ytd_usd_m: number | null;
  ocf_quarter_usd_m: number | null;
  capex_quarter_usd_m: number | null;
  free_cash_flow_usd_m: number | null;
  long_term_debt_usd_m: number | null;
  current_assets_usd_m: number | null;
  current_liabilities_usd_m: number | null;
  ebit_usd_m: number | null;
  interest_expense_usd_m: number | null;
  da_usd_m: number | null;
  cash_source_tag: string;
  debt_source_tags: string;
  ocf_source_tag: string;
  capex_source_tag: string;
  capex_source_accession?: string | null;
  capex_source_filing_date?: string | null;
  capex_source_url?: string | null;
  cash_basis: string;
  debt_basis: string;
  ocf_basis: string;
  capex_basis: string;
  data_status: string;
  review: string;
  api_verified_fields: string;
  source_mode?: string;
  is_selected?: boolean;
  original_current_debt_usd_m?: number | null;
  original_capex_ytd_usd_m?: number | null;
  original_capex_quarter_usd_m?: number | null;
  original_cash_to_current_debt?: number | null;
  original_free_cash_flow_usd_m?: number | null;
  original_debt_basis?: string;
  original_capex_basis?: string;
  original_data_status?: string;
  debt_overlay_applied?: boolean;
  capex_overlay_applied?: boolean;
  overlay_resolution_id?: number | null;
  overlay_source_run_id?: number | null;
  overlay_reviewed_by?: string | null;
  overlay_reviewed_at?: string | null;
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
  source: "snapshot" | "live";
  captured_at: string | null;
  rows: Row[];
  loads?: DatasetLoad[];
};

export const screeningMetrics = {
  cash: { label: "Cash and equivalents", unit: "USD millions" },
  debt: { label: "Current debt", unit: "USD millions" },
  coverage: { label: "Cash / current debt", unit: "×" },
  ocf: { label: "Quarterly operating cash flow", unit: "USD millions" },
  capex: { label: "Quarterly capital spending", unit: "USD millions" },
  fcf: { label: "Quarterly free cash flow", unit: "USD millions" },
} as const;

export const screeningOperators = { lt: "<", lte: "≤", gt: ">", gte: "≥" } as const;

export type CustomMetric = {
  id: string;
  label: string;
  unit: string;
  values: Record<string, number>;
};
export type CustomRule = {
  id: string;
  metric: string;
  operator: keyof typeof screeningOperators;
  threshold: number;
};
export type Rules = {
  cashDecline: number;
  coverage: number;
  cashEnabled?: boolean;
  coverageEnabled?: boolean;
  ocfEnabled?: boolean;
  ocfQuarters?: number;
  custom?: CustomRule[];
  metrics?: CustomMetric[];
};
export type Signal = { kind: string; title: string; detail: string };

export function screeningPeriodKey(row: Row) {
  return `${row.cik}/${row.fiscal_year}/${row.fiscal_quarter}/${row.period_end}`;
}

export function screeningRuleLabels(rules: Rules) {
  const labels: string[] = [];
  if (rules.cashEnabled !== false) labels.push(`Year-over-year cash decline ≥ ${rules.cashDecline}%`);
  if (rules.coverageEnabled !== false) labels.push(`Cash / current debt < ${rules.coverage.toFixed(2)}×`);
  if (rules.ocfEnabled !== false) labels.push(`${rules.ocfQuarters ?? 2} consecutive quarters of negative operating cash flow`);
  for (const rule of rules.custom ?? []) {
    const metric = screeningMetrics[rule.metric as keyof typeof screeningMetrics]
      ?? rules.metrics?.find((item) => item.id === rule.metric);
    if (metric) labels.push(`${metric.label} ${screeningOperators[rule.operator]} ${rule.threshold} ${metric.unit}`);
  }
  return labels;
}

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
  "long_term_debt_usd_m",
  "current_assets_usd_m",
  "current_liabilities_usd_m",
  "ebit_usd_m",
  "interest_expense_usd_m",
  "da_usd_m",
  "original_current_debt_usd_m",
  "original_capex_ytd_usd_m",
  "original_capex_quarter_usd_m",
  "original_cash_to_current_debt",
  "original_free_cash_flow_usd_m",
  "overlay_resolution_id",
  "overlay_source_run_id",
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
      const value = raw[key];
      if (value != null && typeof value !== "number" &&
          (typeof value !== "string" || (value !== "" && !/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(value)))) {
        throw Error("Invalid financial value");
      }
      r[key] = value === "" || value == null ? null : Number(value);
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
    if (!Number.isInteger(r.fiscal_year) || ![1, 2, 3, 4].includes(Number(r.fiscal_quarter)))
      throw Error("Invalid fiscal period");
    for (const key of ["filing_url", "revenue_source_url", "capex_source_url"] as const) {
      if (
        (key === "revenue_source_url" || key === "capex_source_url") &&
        (r[key] == null || r[key] === "")
      ) {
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
    r.industrial_cash_usd_m != null ||
    r.industrial_current_debt_usd_m != null ||
    r.captive_finance_current_debt_usd_m != null;
  if (!hasIndustrialSplit) {
    return {
      cash: r.cash_usd_m,
      debt: r.current_debt_usd_m,
      coverage: r.cash_to_current_debt,
      captiveDebt: r.captive_finance_current_debt_usd_m,
      stripped: false,
    };
  }
  // Require matching industrial scope for both cash and debt; never blend consolidated cash with industrial debt.
  const cash = r.industrial_cash_usd_m ?? null;
  const debt = r.industrial_current_debt_usd_m ?? null;
  const coverage = cash != null && debt != null && debt > 0 ? cash / debt : null;
  return {
    cash,
    debt,
    coverage,
    captiveDebt: r.captive_finance_current_debt_usd_m,
    stripped: true,
  };
}

function quarterIndex(row: Row) {
  return row.fiscal_year * 4 + row.fiscal_quarter;
}

function earlierQuarter(row: Row, rows: Row[], offset: number) {
  return rows.find((previous) => previous.cik === row.cik && quarterIndex(previous) === quarterIndex(row) - offset);
}

export function liquidityChanges(r: Row, rows: Row[], stripCaptive = false) {
  const qoqRow = earlierQuarter(r, rows, 1);
  const yoyRow = earlierQuarter(r, rows, 4);
  const delta = (cur: Row, prev?: Row) => {
    const cash = effectiveLiquidity(cur, stripCaptive).cash;
    const previousCash = prev ? effectiveLiquidity(prev, stripCaptive).cash : null;
    if (!prev || cash == null || previousCash == null || previousCash <= 0) {
      return { pct: null, basisMismatch: false };
    }
    if (!comparableMetric(cur, prev, "cash_usd_m", stripCaptive)) {
      return { pct: null, basisMismatch: true };
    }
    return { pct: (cash / previousCash - 1) * 100, basisMismatch: false };
  };
  return {
    qoq: delta(r, qoqRow),
    yoy: delta(r, yoyRow),
  };
}

export function rankedPeerRows(rows: Row[]) {
  const ranked = rows.filter((row) => row.revenue_rank != null && row.is_selected !== false);
  const latestYear = new Map<string, number>();
  for (const row of ranked) {
    latestYear.set(row.sic, Math.max(latestYear.get(row.sic) ?? 0, row.fiscal_year));
  }
  const latestMembers = new Set(ranked
    .filter((row) => row.fiscal_year === latestYear.get(row.sic))
    .map((row) => `${row.sic}/${row.cik}`));
  // Annual rankings lag quarterly filings; keep following the latest ranked members.
  return rows.filter((row) => (row.revenue_rank != null && row.is_selected !== false) ||
    (row.fiscal_year > (latestYear.get(row.sic) ?? Infinity) && latestMembers.has(`${row.sic}/${row.cik}`)));
}

export function companies(rows: Row[]) {
  const map = new Map<string, Row>();
  for (const r of rows) {
    const previous = map.get(r.cik);
    if (!previous || r.period_end > previous.period_end) map.set(r.cik, r);
  }
  return [...map.values()].sort((a, b) => a.company.localeCompare(b.company));
}

export function reportingCoverage(rows: Row[]) {
  let first: Row | undefined;
  let last: Row | undefined;
  for (const row of rows) {
    if (!first || row.period_end < first.period_end) first = row;
    if (!last || row.period_end > last.period_end) last = row;
  }
  return { first, last };
}

export function companyRangeSummary(rows: Row[], cik: string, first: number, last: number) {
  if (!Number.isInteger(first) || !Number.isInteger(last) || first < 2009 || last > new Date().getUTCFullYear() || first > last) {
    return "Choose a valid fiscal-year range.";
  }
  const observations = rows.filter((row) => row.cik === cik && row.fiscal_year >= first && row.fiscal_year <= last);
  const periods = new Set(observations.map((row) => `${row.fiscal_year}/${row.fiscal_quarter}`));
  const missingYears = [];
  for (let year = first; year <= last; year++) {
    if (!observations.some((row) => row.fiscal_year === year)) missingYears.push(year);
  }
  const latest = reportingCoverage(observations).last;
  return `${periods.size} loaded quarter${periods.size === 1 ? "" : "s"} for FY ${first}–${last}.`
    + (latest ? ` Latest period end: ${latest.period_end}.` : " No data present for this range.")
    + (latest && missingYears.length ? ` No data present for FY ${missingYears.join(", ")}.` : "");
}

export function endsBeforeLatestQuarter(period: string, latest: string | undefined) {
  if (!latest) return false;
  const quarter = (date: string) =>
    Number(date.slice(0, 4)) * 4 + Math.floor((Number(date.slice(5, 7)) - 1) / 3);
  return quarter(period) < quarter(latest);
}

export function featuredPeers(rows: Row[], metric: DashboardMetric, stripCaptive: boolean) {
  const counts = new Map<string, number>();
  for (const row of rows) {
    if (dashboardMetricValue(row, metric, stripCaptive) != null) {
      counts.set(row.cik, (counts.get(row.cik) ?? 0) + 1);
    }
  }
  const groups = new Map<string, Row[]>();
  for (const row of companies(rows)) {
    if (!counts.has(row.cik)) continue;
    const peers = groups.get(row.sic) ?? [];
    peers.push(row);
    groups.set(row.sic, peers);
  }
  const peers = [...groups.values()].sort((a, b) =>
    b.filter((r) => counts.get(r.cik)! > 1).length - a.filter((r) => counts.get(r.cik)! > 1).length ||
    b.length - a.length ||
    a[0].sic.localeCompare(b[0].sic)
  )[0] ?? [];
  return peers.sort((a, b) =>
    counts.get(b.cik)! - counts.get(a.cik)! ||
    (a.revenue_rank ?? Infinity) - (b.revenue_rank ?? Infinity) ||
    a.cik.localeCompare(b.cik)
  ).slice(0, 3);
}

export function coverageUpperFence(rows: Row[], stripCaptive: boolean) {
  const values = rows.flatMap((row) => {
    const { coverage, debt } = effectiveLiquidity(row, stripCaptive);
    return debt != null && debt > 0 && coverage != null && Number.isFinite(coverage) ? [coverage] : [];
  }).sort((a, b) => a - b);
  if (values.length < 4) return Infinity;
  const q1 = values[Math.floor((values.length - 1) / 4)];
  const q3 = values[Math.ceil((values.length - 1) * 3 / 4)];
  return q3 + 1.5 * (q3 - q1);
}

export const dashboardMetrics = {
  cash_usd_m: "Cash & equivalents",
  current_debt_usd_m: "Current debt",
  cash_to_current_debt: "Cash / current debt",
  ocf_quarter_usd_m: "Operating cash flow",
  capex_quarter_usd_m: "Capital spending",
  free_cash_flow_usd_m: "Free cash flow",
} as const;

export type DashboardMetric = keyof typeof dashboardMetrics;
const ruleDashboardMetrics: Record<string, DashboardMetric> = {
  cash: "cash_usd_m", debt: "current_debt_usd_m", coverage: "cash_to_current_debt",
  ocf: "ocf_quarter_usd_m", capex: "capex_quarter_usd_m", fcf: "free_cash_flow_usd_m",
};

export function dashboardMetricBasis(row: Row, metric: DashboardMetric, stripCaptive: boolean): string | null {
  const consolidatedCash = row.cash_basis === "segment_sum_cash" ? "cash_and_equivalents" : row.cash_basis;
  const consolidatedDebt = ["segment_partition_debt", "balance_sheet_reconciled_debt", "additive_current_debt", "zero_debt_reconciled"].includes(row.debt_basis)
    ? "consolidated_current_debt" : row.debt_basis;
  switch (metric) {
    case "cash_usd_m":
      return effectiveLiquidity(row, stripCaptive).stripped ? "industrial_cash_and_equivalents" : consolidatedCash || null;
    case "current_debt_usd_m":
      return effectiveLiquidity(row, stripCaptive).stripped ? "industrial_current_debt" : consolidatedDebt || null;
    case "cash_to_current_debt": {
      const cash = dashboardMetricBasis(row, "cash_usd_m", stripCaptive);
      const debt = dashboardMetricBasis(row, "current_debt_usd_m", stripCaptive);
      return cash && debt ? `${cash} / ${debt}` : null;
    }
    case "ocf_quarter_usd_m": return row.ocf_basis || null;
    case "capex_quarter_usd_m": return row.capex_basis || null;
    case "free_cash_flow_usd_m": return row.ocf_basis && row.capex_basis ? `${row.ocf_basis} / ${row.capex_basis}` : null;
  }
}

function comparableMetric(current: Row, previous: Row, metric: DashboardMetric, stripCaptive: boolean) {
  const basis = dashboardMetricBasis(current, metric, stripCaptive);
  return basis !== null && basis === dashboardMetricBasis(previous, metric, stripCaptive);
}

export function dashboardMetricValue(row: Row, metric: DashboardMetric, stripCaptive: boolean) {
  if (metric === "cash_usd_m" || metric === "current_debt_usd_m" || metric === "cash_to_current_debt") {
    const liquidity = effectiveLiquidity(row, stripCaptive);
    if (metric === "cash_usd_m") return liquidity.cash;
    if (metric === "current_debt_usd_m") return liquidity.debt;
    return liquidity.coverage;
  }
  return row[metric];
}

export function largestMetricBasis(rows: Row[], metric: DashboardMetric) {
  const counts = new Map<string, number>();
  for (const row of rows) {
    const basis = dashboardMetricBasis(row, metric, false);
    if (basis && dashboardMetricValue(row, metric, false) != null) counts.set(basis, (counts.get(basis) ?? 0) + 1);
  }
  return [...counts.entries()].sort(([basisA, countA], [basisB, countB]) => countB - countA || basisA.localeCompare(basisB))[0]?.[0] ?? null;
}

export function signals(r: Row, rows: Row[], rules: Rules, stripCaptive = false): Signal[] {
  return evaluateSignals(r, rows, rules, stripCaptive).triggered;
}

function evaluateSignals(r: Row, rows: Row[], rules: Rules, stripCaptive: boolean) {
  const out: Signal[] = [];
  const evaluated = new Set<string>();
  const lastYear = earlierQuarter(r, rows, 4);
  const curLiq = effectiveLiquidity(r, stripCaptive);
  const prevLiq = lastYear ? effectiveLiquidity(lastYear, stripCaptive) : null;
  if (
    rules.cashEnabled !== false &&
    lastYear && comparableMetric(r, lastYear, "cash_usd_m", stripCaptive) &&
    curLiq.cash != null &&
    prevLiq?.cash != null &&
    prevLiq.cash > 0
  ) {
    evaluated.add("cash");
    const delta = (curLiq.cash / prevLiq.cash - 1) * 100;
    if (delta <= -rules.cashDecline + 1e-9)
      out.push({
        kind: "cash",
        title: "Cash balance declined",
        detail: `Cash fell from ${money(prevLiq.cash)} to ${money(curLiq.cash)} versus the same quarter last year, a ${Math.abs(delta).toFixed(1)}% drop. The rule triggers at ${rules.cashDecline}% or more.`,
      });
  }
  if (rules.coverageEnabled !== false && curLiq.coverage != null && dashboardMetricBasis(r, "cash_to_current_debt", stripCaptive)) {
    evaluated.add("coverage");
    if (curLiq.coverage < rules.coverage) out.push({
      kind: "coverage",
      title: "Low cash coverage of current debt",
      detail: `Cash / current debt is ${curLiq.coverage.toFixed(
        2
      )}× against your ${rules.coverage.toFixed(2)}× review threshold.`,
    });
  }
  if (rules.ocfEnabled !== false && r.ocf_basis && r.ocf_quarter_usd_m != null) {
    const count = rules.ocfQuarters ?? 2;
    const streak = [r];
    if (r.ocf_quarter_usd_m >= 0) evaluated.add("cashflow");
    for (let offset = 1; offset < count && !evaluated.has("cashflow"); offset++) {
      const previous = earlierQuarter(r, rows, offset);
      if (!previous || previous.ocf_quarter_usd_m == null || !comparableMetric(r, previous, "ocf_quarter_usd_m", stripCaptive)) break;
      if (previous.ocf_quarter_usd_m >= 0) {
        evaluated.add("cashflow");
        break;
      }
      streak.push(previous);
    }
    if (!evaluated.has("cashflow") && streak.length === count) {
      evaluated.add("cashflow");
      out.push({
      kind: "cashflow",
      title: count === 2 ? "Two quarters of negative operating cash flow" : `${count} consecutive quarters of negative operating cash flow`,
      detail: streak.map((p) => `FY ${p.fiscal_year} Q${p.fiscal_quarter}: ${money(p.ocf_quarter_usd_m)}`).join(" · "),
      });
    }
  }
  const comparisons = {
    lt: (value: number, limit: number) => value < limit,
    lte: (value: number, limit: number) => value <= limit,
    gt: (value: number, limit: number) => value > limit,
    gte: (value: number, limit: number) => value >= limit,
  };
  for (const rule of rules.custom ?? []) {
    const builtIn = screeningMetrics[rule.metric as keyof typeof screeningMetrics];
    const manual = rules.metrics?.find((metric) => metric.id === rule.metric);
    const metric = builtIn ?? manual;
    const dashboardMetric = ruleDashboardMetrics[rule.metric];
    const value = builtIn && dashboardMetricBasis(r, dashboardMetric, stripCaptive)
      ? dashboardMetricValue(r, dashboardMetric, stripCaptive)
      : manual?.values[screeningPeriodKey(r)];
    if (!metric || value == null || !Number.isFinite(value) || !comparisons[rule.operator]) continue;
    evaluated.add(`custom-${rule.id}`);
    if (!comparisons[rule.operator](value, rule.threshold)) continue;
    out.push({
      kind: `custom-${rule.id}`,
      title: `${metric.label} ${screeningOperators[rule.operator]} ${rule.threshold} ${metric.unit}`,
      detail: `${metric.label} was ${value} ${metric.unit} in FY ${r.fiscal_year} Q${r.fiscal_quarter}.${manual ? " Source: user-entered value." : ""}`,
    });
  }
  return { triggered: out, evaluated };
}

export function quarterReviewChanges(row: Row, rows: Row[], rules: Rules, stripCaptive = false) {
  const current = signals(row, rows, rules, stripCaptive);
  const previous = earlierQuarter(row, rows, 1);
  const prior = previous ? evaluateSignals(previous, rows, rules, stripCaptive) : null;
  const metrics: Record<string, DashboardMetric> = { cash: "cash_usd_m", coverage: "cash_to_current_debt", cashflow: "ocf_quarter_usd_m" };
  for (const rule of rules.custom ?? []) {
    const metric = ruleDashboardMetrics[rule.metric];
    if (metric) metrics[`custom-${rule.id}`] = metric;
  }
  return {
    mappingNew: row.data_status === "review" && previous?.data_status === "complete",
    signals: current.map((signal) => ({ ...signal, isNew: !!(previous && prior?.evaluated.has(signal.kind) &&
      !prior.triggered.some((item) => item.kind === signal.kind) &&
      (!metrics[signal.kind] || comparableMetric(row, previous, metrics[signal.kind], stripCaptive))) })),
  };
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
  auditItems: AuditItem[] = [],
  stripCaptive = false
): string {
  const activeSignals = signals(r, rows, rules, stripCaptive);
  const changes = liquidityChanges(r, rows, stripCaptive);
  const fmtPct = (x: { pct: number | null; basisMismatch: boolean }) =>
    x.basisMismatch
      ? "Incompatible metric basis"
      : x.pct == null
      ? "Unavailable"
      : `${x.pct >= 0 ? "+" : ""}${x.pct.toFixed(1)}%`;
  const lines = [
    `# FilingSignal Analyst Review Record — ${r.company}`,
    ``,
    `- **CIK:** \`${r.cik}\` | **SIC:** \`${r.sic}\` (${industryName(r.sic, r.industry)})`,
    `- **Period:** FY ${r.fiscal_year} Q${r.fiscal_quarter} (Period End: \`${r.period_end}\`)`,
    `- **Filed:** \`${r.filing_date}\`${r.filing_lag_days != null ? ` (${r.filing_lag_days} days lag)` : ""}`,
    `- **Accession:** \`${r.accession}\``,
    `- **SEC Filing URL:** ${r.filing_url}`,
    r.revenue_source_url ? `- **Annual Revenue Filing URL:** ${r.revenue_source_url}` : "",
    r.capex_source_accession && r.capex_source_accession !== r.accession
      ? `- **CapEx Comparative Source:** \`${r.capex_source_accession}\` (filed \`${
          r.capex_source_filing_date || "N/A"
        }\`${r.capex_source_url ? ` — ${r.capex_source_url}` : ""})`
      : "",
    ``,
    `## Financial Position`,
    `| Metric | Value | Source Tag | Metric Basis |`,
    `| --- | ---: | --- | --- |`,
    `| Cash & equivalents | ${money(r.cash_usd_m)} | \`${r.cash_source_tag || "N/A"}\` | \`${r.cash_basis || "N/A"}\` |`,
    ...(r.industrial_cash_usd_m == null ? [] : [`| Industrial cash & equivalents | ${money(r.industrial_cash_usd_m)} | ${r.industrial_cash_source || "See original filing"} | Industrial |`]),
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

function escapeHtml(value: unknown): string {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function buildDashboardReportHtml(params: {
  rows: Row[];
  allRows: Row[];
  latest: Row[];
  rules: Rules;
  stripCaptive: boolean;
  start: number;
  end: number;
  source: string;
  sectorMap?: Record<string, string>;
}): string {
  const { rows, allRows, latest, rules, stripCaptive, start, end, source, sectorMap } = params;
  const reviewCount = rows.filter((r) => r.data_status === "review").length;
  const cleanPct = rows.length ? Math.round(((rows.length - reviewCount) / rows.length) * 100) : 0;
  const alerts = latest.flatMap((row) =>
    signals(row, allRows, rules, stripCaptive).map((sig) => ({ ...sig, row }))
  );

  const companyRowsHtml = latest
    .map((r) => {
      const liq = effectiveLiquidity(r, stripCaptive);
      const count = signals(r, allRows, rules, stripCaptive).length;
      const safeUrl = /^https?:\/\//i.test(r.filing_url) ? r.filing_url : "#";
      return `<tr>
        <td><strong>${escapeHtml(shortName(r.company))}</strong><br><small>${escapeHtml(
          industryName(r.sic, r.industry, sectorMap)
        )}${liq.stripped ? " · Industrial" : ""}</small></td>
        <td>${escapeHtml(r.period_end)}<br><small>FY ${r.fiscal_year} Q${r.fiscal_quarter}</small></td>
        <td class="num">${escapeHtml(money(liq.cash))}</td>
        <td class="num">${escapeHtml(money(liq.debt))}</td>
        <td class="num">${escapeHtml(ratio(liq.coverage))}</td>
        <td class="num">${escapeHtml(money(r.free_cash_flow_usd_m))}</td>
        <td>${escapeHtml(r.data_status)}${count ? ` (${count} alert${count > 1 ? "s" : ""})` : ""}</td>
        <td><a href="${escapeHtml(safeUrl)}" target="_blank" rel="noreferrer">SEC Filing</a></td>
      </tr>`;
    })
    .join("\n");

  const alertsHtml = alerts.length
    ? alerts
        .map(
          (a) =>
            `<li><strong>${escapeHtml(shortName(a.row.company))}</strong> (FY ${
              a.row.fiscal_year
            } Q${a.row.fiscal_quarter}) — <em>${escapeHtml(a.title)}</em>: ${escapeHtml(
              a.detail
            )}</li>`
        )
        .join("\n")
    : "<li>No screening alerts triggered under current thresholds.</li>";

  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>FilingSignal Financial Monitor Report (FY ${start}–${end})</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #202943; background: #f2f4fa; margin: 0; padding: 28px; }
    .wrap { max-width: 1120px; margin: 0 auto; background: #fff; border: 1px solid #d5dceb; border-radius: 10px; padding: 28px; }
    .top { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; border-bottom: 1px solid #d5dceb; padding-bottom: 16px; margin-bottom: 20px; }
    h1 { margin: 0 0 4px; font-size: 26px; }
    .meta { color: #505d78; font-size: 13px; }
    .print-btn { background: #334db4; color: #fff; border: 0; border-radius: 6px; padding: 8px 14px; font-size: 13px; cursor: pointer; }
    .kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 22px; }
    .kpi { border: 1px solid #d5dceb; border-radius: 8px; padding: 12px 14px; background: #fcfcff; }
    .kpi span { display: block; font-size: 11px; color: #505d78; text-transform: uppercase; letter-spacing: .04em; }
    .kpi strong { font-size: 22px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
    th, td { border-bottom: 1px solid #e1e6f2; padding: 9px 8px; text-align: left; vertical-align: top; }
    th { font-size: 11px; text-transform: uppercase; color: #505d78; letter-spacing: .04em; background: #eef1f8; }
    .num { text-align: right; font-variant-numeric: tabular-nums; }
    small { color: #505d78; font-size: 11px; }
    h2 { font-size: 16px; margin: 22px 0 8px; }
    ul { margin: 6px 0 0; padding-left: 18px; font-size: 13px; }
    li { margin-bottom: 4px; }
    @media print { body { background: #fff; padding: 0; } .wrap { border: 0; padding: 0; } .print-btn { display: none; } }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <div>
        <h1>FilingSignal Financial Monitor Report</h1>
        <div class="meta">FY ${start}–${end} · ${latest.length} companies · ${rows.length} company-quarters · Source: ${escapeHtml(
          source
        )}${stripCaptive ? " · Industrial-only liquidity active" : ""} · Generated ${new Date().toISOString().slice(0, 10)}</div>
      </div>
      <button class="print-btn" onclick="window.print()">Print / Save PDF</button>
    </div>
    <div class="kpis">
      <div class="kpi"><span>Companies in view</span><strong>${latest.length}</strong></div>
      <div class="kpi"><span>Company-quarters</span><strong>${rows.length}</strong></div>
      <div class="kpi"><span>Screening signals</span><strong>${alerts.length}</strong></div>
      <div class="kpi"><span>Cleared review</span><strong>${cleanPct}%</strong></div>
    </div>
    <h2>Latest Company Position</h2>
    <table>
      <thead>
        <tr>
          <th>Company</th>
          <th>Period</th>
          <th class="num">Cash</th>
          <th class="num">Current Debt</th>
          <th class="num">Cash / Debt</th>
          <th class="num">Quarterly FCF</th>
          <th>Status</th>
          <th>Source</th>
        </tr>
      </thead>
      <tbody>
        ${companyRowsHtml}
      </tbody>
    </table>
    <h2>Screening Signals</h2>
    <p>${screeningRuleLabels(rules).map(escapeHtml).join(" · ") || "No active rules"}</p>
    <ul>
      ${alertsHtml}
    </ul>
  </div>
</body>
</html>`;
}
