import type { Row } from "./financials.ts";

export type StressAssumptions = {
  ocfShockPct: number;
  capexFloorPct: number;
  rateShockBps: number;
  rolloverPct: number;
};

export function projectCashShortfall(latest: Row, history: Row[], assumptions: StressAssumptions) {
  const issues: { reason: string; evidence?: Row }[] = [];
  const end = latest.fiscal_year * 4 + latest.fiscal_quarter;
  const quarters = history.filter((row) => {
    const period = row.fiscal_year * 4 + row.fiscal_quarter;
    return row.cik === latest.cik && period >= end - 3 && period <= end;
  });
  for (let period = end - 3; period <= end; period++) {
    const matches = quarters.filter((row) => row.fiscal_year * 4 + row.fiscal_quarter === period);
    const fiscalPeriod = `FY${Math.floor((period - 1) / 4)} Q${(period - 1) % 4 + 1}`;
    if (matches.length !== 1) {
      issues.push({ reason: `Four consecutive fiscal quarters are required. ${fiscalPeriod} has ${matches.length ? "multiple observations" : "no observation"}.` });
    }
  }
  const { cash_usd_m: cash, current_debt_usd_m: debt } = latest;
  if (cash == null || cash < 0 || !["cash_and_equivalents", "segment_sum_cash"].includes(latest.cash_basis)) {
    issues.push({ reason: "Consolidated cash and cash equivalents are missing, invalid, or have an unverified reporting basis.", evidence: latest });
  }
  if (debt == null || debt < 0 || !["consolidated_current_debt", "segment_partition_debt", "balance_sheet_reconciled_debt",
    "additive_current_debt", "zero_debt_reconciled"].includes(latest.debt_basis)) {
    issues.push({ reason: "Consolidated current debt is missing, invalid, or has an unverified reporting basis.", evidence: latest });
  }
  let ttmOcf = 0;
  let ttmCapex = 0;
  for (const row of quarters) {
    if (row.ocf_quarter_usd_m == null || row.ocf_basis !== "ocf_total") {
      issues.push({ reason: row.ocf_quarter_usd_m == null
        ? "Quarterly operating cash flow is missing."
        : "Reported operating cash flow is not verified as consolidated total operating cash flow.", evidence: row });
    }
    if (
      row.capex_quarter_usd_m == null ||
      row.capex_quarter_usd_m < 0 ||
      !["capex_ppe", "ppe_machinery_equipment_conditional"].includes(row.capex_basis)
    ) {
      issues.push({ reason: row.capex_quarter_usd_m == null
        ? "Compatible quarterly property, plant and equipment CapEx is missing."
        : row.capex_quarter_usd_m < 0 ? "Quarterly CapEx is negative and requires review."
        : "Compatible property, plant and equipment CapEx is required. Reported capital spending uses a different or unverified asset category.", evidence: row });
    }
    if (row.data_status !== "complete") {
      issues.push({ reason: row.review ? `Filing review required. ${row.review}` : "Filing review required.", evidence: row });
    }
    ttmOcf += row.ocf_quarter_usd_m ?? 0;
    ttmCapex += row.capex_quarter_usd_m ?? 0;
  }
  if (issues.length) return { reason: issues[0].reason, evidence: issues[0].evidence, issues };
  // Coverage checks above reject missing balances before any scenario is calculated.
  if (cash == null || debt == null) throw new Error("Scenario balances are unavailable.");
  const { ocfShockPct, capexFloorPct, rateShockBps, rolloverPct } = assumptions;
  const stressedOcf = ttmOcf + Math.abs(ttmOcf) * ocfShockPct / 100;
  const projectedCapex = ttmCapex * capexFloorPct / 100;
  const rolledDebt = debt * rolloverPct / 100;
  const repaidDebt = debt - rolledDebt;
  const extraInterest = rolledDebt * rateShockBps / 10_000;
  const closingCash = cash + stressedOcf - projectedCapex - repaidDebt - extraInterest;
  const baselineCash = cash + ttmOcf - ttmCapex - repaidDebt;
  return { shortfall: Math.max(0, -closingCash), closingCash, ttmFcf: ttmOcf - ttmCapex,
    baselineCash, cash, ttmOcf, ttmCapex, stressedOcf, projectedCapex, repaidDebt, extraInterest,
    quarters: quarters.sort((a, b) => a.fiscal_year - b.fiscal_year || a.fiscal_quarter - b.fiscal_quarter) };
}
