"use client";

import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { companies, money, normalizeRows, shortName, type Row } from "../lib/financials";
import { projectCashShortfall, type StressAssumptions } from "../lib/stress";
import {
  readSessionJson,
  readUrlParams,
  writeSessionJson,
  writeUrlParams,
} from "../lib/ui-state";

const controls = [
  { key: "ocfShockPct", label: "Operating cash flow shock", min: -50, max: 0, step: 1, unit: "%" },
  { key: "capexFloorPct", label: "CapEx floor as a share of TTM CapEx", min: 0, max: 100, step: 1, unit: "%" },
  { key: "rateShockBps", label: "Refinancing rate shock", min: 0, max: 500, step: 25, unit: " bps" },
  { key: "rolloverPct", label: "Current debt principal rolled over", min: 0, max: 100, step: 1, unit: "%" },
] as const;

export function StressPanel({ latest, history, selectHistorical, canReplay, focus }: {
  latest: Row[];
  history: Row[];
  selectHistorical: (rows: Row[]) => Row[];
  canReplay: boolean;
  focus: (row: Row) => void;
}) {
  const [assumptions, setAssumptions] = useState<StressAssumptions>({
    ocfShockPct: -20, capexFloorPct: 100, rateShockBps: 200, rolloverPct: 75,
  });
  const [date, setDate] = useState("");
  const [selectedCik, setSelectedCik] = useState("");
  const [stressHydrated, setStressHydrated] = useState(false);
  const [stressDetails, setStressDetails] = useState<{ how: boolean; sources: boolean; limited: boolean }>({
    how: false,
    sources: false,
    limited: true,
  });
  useEffect(() => {
    const today = new Date();
    setDate(`${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`);
    const savedAssumptions = readSessionJson<StressAssumptions | null>("fs:stress:assumptions", null);
    if (savedAssumptions && Number.isFinite(savedAssumptions.ocfShockPct)) {
      setAssumptions(savedAssumptions);
    }
    const savedDetails = readSessionJson<{ how?: boolean; sources?: boolean; limited?: boolean } | null>("fs:stress:details", null);
    if (savedDetails) {
      setStressDetails({
        how: Boolean(savedDetails.how),
        sources: Boolean(savedDetails.sources),
        limited: savedDetails.limited ?? true,
      });
    }
    const cikFromUrl = readUrlParams().get("s_cik") || "";
    if (cikFromUrl) setSelectedCik(cikFromUrl);
    setStressHydrated(true);
    const onPopState = () => {
      setSelectedCik(readUrlParams().get("s_cik") || "");
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);
  useEffect(() => {
    if (!stressHydrated) return;
    writeSessionJson("fs:stress:assumptions", assumptions);
  }, [stressHydrated, assumptions]);
  useEffect(() => {
    if (!stressHydrated) return;
    writeSessionJson("fs:stress:details", stressDetails);
  }, [stressHydrated, stressDetails]);
  const [historyResult, setHistoryResult] = useState<{ date: string; rows: Row[] } | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const historical = historyResult?.date === date ? historyResult : null;
  const observations = historical ? companies(selectHistorical(historical.rows)) : latest;
  const covered = [];
  const limited = [];
  for (const row of observations) {
    const result = projectCashShortfall(row, historical?.rows ?? history, assumptions);
    if (result.reason !== undefined) limited.push({ row, issues: result.issues });
    else covered.push({ row, ...result });
  }
  covered.sort((a, b) => b.shortfall - a.shortfall || a.closingCash - b.closingCash || a.row.company.localeCompare(b.row.company));
  const chart = covered.slice(0, 12).map(({ row, closingCash }) => ({
    cik: row.cik, company: shortName(row.company), closingCash,
  }));
  const selected = covered.find(({ row }) => row.cik === selectedCik) ?? covered[0];
  const companyEvidence = (row: Row) => historical
    ? <a href={row.filing_url} target="_blank" rel="noreferrer">{shortName(row.company)}</a>
    : <button type="button" className="filter-reset" onClick={() => focus(row)}>{shortName(row.company)}</button>;

  async function replay() {
    if (!date) return;
    setPending(true);
    setError("");
    try {
      const response = await fetch(`/api/financials?as_of=${encodeURIComponent(date)}`);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error);
      setHistoryResult({ date, rows: normalizeRows(payload.rows) });
    } catch (error) {
      setError(error instanceof Error ? error.message : "Unable to load historical filings.");
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="panel stress-panel" aria-labelledby="stress-title">
      <h2 id="stress-title">Projected 12-Month Cash Shortfall</h2>
      <p>Estimates whether cash on hand and the past year’s operating cash flow can cover capital spending and debt due over the next 12 months. Adjust the sliders to test lower cash flow, higher refinancing costs, or less debt rollover. Any projected cash deficit is the shortfall.</p>
      <details
        open={stressDetails.how}
        onToggle={(e) => {
          const open = (e.currentTarget as HTMLDetailsElement).open;
          setStressDetails((d) => (d.how === open ? d : { ...d, how: open }));
        }}
      >
        <summary>How the simulation works</summary>
        <p>We start with cash from the latest balance sheet and operating cash flow from the last four fiscal quarters. The cash flow shock reduces positive cash flow or increases cash burn. The CapEx slider sets spending as a share of the past year’s CapEx.</p>
        <p>Debt that rolls over stays outstanding and incurs one year of additional interest at the rate shock you enter. The remaining current debt is repaid in cash. We subtract spending, repayments, and additional interest from starting cash plus stressed operating cash flow. A negative balance is the projected shortfall. The model assumes no other funding or cash movements.</p>
      </details>
      <div className="stress-controls">
        {controls.map(({ key, label, min, max, step, unit }) => (
          <label key={key}>
            {label} <output>{assumptions[key]}{unit}</output>
            <input type="range" min={min} max={max} step={step} value={assumptions[key]}
              onChange={(event) => setAssumptions({ ...assumptions, [key]: Number(event.target.value) })} />
          </label>
        ))}
      </div>
      {canReplay && (
        <form className="stress-replay" onSubmit={(event) => { event.preventDefault(); void replay(); }}>
          <label>As-of date <input type="date" min="2009-01-01" value={date} disabled={pending}
            onChange={(event) => { setDate(event.target.value); setHistoryResult(null); setError(""); }} /></label>
          <button type="submit" className="button button-white" disabled={!date || pending}>{pending ? "Loading filings…" : "Replay filings"}</button>
          {date && <button type="button" className="button button-white" disabled={pending}
            onClick={() => { setDate(""); setHistoryResult(null); setError(""); }}>Use latest filings</button>}
        </form>
      )}
      {error && <p role="alert">{error}</p>}
      {historical && <p>Filings available through {historical.date}.</p>}
      {date && !historical && !error && <p>Showing latest loaded filings. Replay the selected date to use filings available by that date.</p>}
      {(
        <>
          {covered.length ? (
            <>
              <figure className="stress-chart">
                <figcaption><strong>Projected cash after 12 months</strong> · Negative balances show a shortfall.{covered.length > chart.length && " The chart shows the 12 lowest balances. The table includes every company."}</figcaption>
                <ResponsiveContainer width="100%" height={Math.max(190, chart.length * 34 + 42)}>
                  <BarChart layout="vertical" data={chart} margin={{ top: 8, right: 24, left: 8 }}>
                    <CartesianGrid horizontal={false} stroke="var(--chart-grid)" />
                    <XAxis type="number" tickFormatter={money} minTickGap={24} tick={{ fontSize: 11 }} stroke="var(--chart-axis)" />
                    <YAxis type="category" dataKey="company" width={125} tick={{ fontSize: 11, fill: "var(--chart-axis)" }} />
                    <ReferenceLine x={0} stroke="var(--chart-zero)" />
                    <Tooltip formatter={(value) => [money(Number(value)), "Projected ending cash"]} />
                    <Bar dataKey="closingCash" name="Projected ending cash" isAnimationActive={false}>
                      {chart.map((item) => <Cell key={item.cik} cursor="pointer" onClick={() => { setSelectedCik(item.cik); writeUrlParams({ s_cik: item.cik }); }}
                        fill={item.closingCash < 0 ? "var(--text-red, #b44339)" : "var(--chart-primary)"} />)}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </figure>
              {selected && (
                <section aria-labelledby="scenario-detail">
                  <h3 id="scenario-detail">What drives the result?</h3>
                  <label>Company{" "}
                    <select value={selected.row.cik} onChange={(event) => { const next = event.target.value; setSelectedCik(next); writeUrlParams({ s_cik: next || null }); }}>
                      {covered.map(({ row }) => <option key={row.cik} value={row.cik}>{shortName(row.company)}</option>)}
                    </select>
                  </label>
                  <p>The baseline keeps your rollover setting, uses the past year’s operating cash flow and capital spending, and applies zero additional interest.</p>
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead><tr><th>Cash movement</th><th>Baseline</th><th>Stressed</th></tr></thead>
                      <tbody>
                        {([
                          ["Starting cash", selected.cash, selected.cash],
                          ["Operating cash flow", selected.ttmOcf, selected.stressedOcf],
                          ["Capital spending", -selected.ttmCapex, -selected.projectedCapex],
                          ["Debt principal repaid", -selected.repaidDebt, -selected.repaidDebt],
                          ["Additional refinancing interest", 0, -selected.extraInterest],
                          ["Ending cash", selected.baselineCash, selected.closingCash],
                          ["Cash shortfall", Math.max(0, -selected.baselineCash), selected.shortfall],
                        ] as const).map(([label, baseline, stressed]) => (
                          <tr key={label}><th scope="row">{label}</th><td>{money(baseline)}</td><td>{money(stressed)}</td></tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <details
                    open={stressDetails.sources}
                    onToggle={(e) => {
                      const open = (e.currentTarget as HTMLDetailsElement).open;
                      setStressDetails((d) => (d.sources === open ? d : { ...d, sources: open }));
                    }}
                  >
                    <summary>Source filings</summary>
                    <p>Starting cash and current debt come from the <a href={selected.row.filing_url} target="_blank" rel="noreferrer">latest quarter in the scenario</a>.
                      {" "}{selected.row.cash_source_tag} / {selected.row.debt_source_tags}</p>
                    <ul>{selected.quarters.map((row) => (
                      <li key={row.accession}>
                        <a href={row.filing_url} target="_blank" rel="noreferrer">FY{row.fiscal_year} Q{row.fiscal_quarter}</a>
                        {" · "}{row.ocf_source_tag} / {row.capex_source_tag}
                        {row.capex_source_url && row.capex_source_url !== row.filing_url &&
                          <> · <a href={row.capex_source_url} target="_blank" rel="noreferrer">CapEx source filing</a></>}
                      </li>
                    ))}</ul>
                  </details>
                </section>
              )}
              <div className="table-wrap">
              <table className="data-table">
                <thead><tr><th>Company</th><th>Fiscal quarter</th><th>TTM free cash flow</th><th>Projected ending cash</th><th>Projected shortfall</th></tr></thead>
                <tbody>{covered.map(({ row, ttmFcf, closingCash, shortfall }) => (
                  <tr key={row.cik}>
                    <td>{companyEvidence(row)}</td>
                    <td>FY{row.fiscal_year} Q{row.fiscal_quarter}</td>
                    <td>{money(ttmFcf)}</td><td>{money(closingCash)}</td><td>{money(shortfall)}</td>
                  </tr>
                ))}</tbody>
              </table>
              </div>
            </>
          ) : <p>{limited.length ? "No companies have enough verified inputs for this scenario." : "No filings match this selection."}</p>}
          {limited.length > 0 && (
            <details
              open={stressDetails.limited}
              onToggle={(e) => {
                const open = (e.currentTarget as HTMLDetailsElement).open;
                setStressDetails((d) => (d.limited === open ? d : { ...d, limited: open }));
              }}
            >
              <summary>Coverage-Limited ({limited.length})</summary>
              <ul>{limited.map(({ row, issues }) => (
                <li key={row.cik}>{companyEvidence(row)}
                  <ul>{issues.map(({ reason, evidence }, index) => (
                    <li key={index}>
                      {evidence && <strong>FY{evidence.fiscal_year} Q{evidence.fiscal_quarter}: </strong>}
                      {reason}
                      {evidence && <> <a href={evidence.filing_url} target="_blank" rel="noreferrer">View filing</a></>}
                    </li>
                  ))}</ul>
                </li>
              ))}</ul>
            </details>
          )}
        </>
      )}
    </section>
  );
}
