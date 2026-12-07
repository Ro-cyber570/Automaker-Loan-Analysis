import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import {
  companies,
  screeningMetrics,
  screeningPeriodKey,
  type CustomRule,
  type Row,
  type Rules,
} from "../lib/financials";

export function ScreeningRulesEditor({
  rules, rows, onSave,
}: { rules: Rules; rows: Row[]; onSave: (rules: Rules) => void }) {
  const [draft, setDraft] = useState(rules);
  const [label, setLabel] = useState("");
  const [unit, setUnit] = useState("");
  const [metricId, setMetricId] = useState("");
  const [companyId, setCompanyId] = useState("");
  const [periodId, setPeriodId] = useState("");
  const [valueText, setValueText] = useState("");
  const [notice, setNotice] = useState("");
  const metrics = draft.metrics ?? [];
  const customRules = draft.custom ?? [];
  const manualMetric = metrics.find((metric) => metric.id === metricId);
  const companyList = companies(rows);
  const periods = [...new Map(rows.filter((row) => row.cik === companyId)
    .map((row) => [screeningPeriodKey(row), row])).entries()]
    .sort(([, a], [, b]) => b.period_end.localeCompare(a.period_end));
  const metricOptions = [...Object.entries(screeningMetrics), ...metrics.map((metric) => [metric.id, metric] as const)];

  function addMetric() {
    const id = crypto.randomUUID();
    setDraft({ ...draft, metrics: [...metrics, { id, label: label.trim(), unit: unit.trim(), values: {} }] });
    setMetricId(id);
    setLabel("");
    setUnit("");
    setValueText("");
    setNotice("");
  }

  function updateRule(id: string, change: Partial<CustomRule>) {
    setDraft({ ...draft, custom: customRules.map((rule) => rule.id === id ? { ...rule, ...change } : rule) });
  }

  function saveMetricValue() {
    if (!manualMetric || !periodId) return;
    const values = { ...manualMetric.values };
    if (valueText.trim() === "") delete values[periodId];
    else values[periodId] = Number(valueText);
    setDraft({ ...draft, metrics: metrics.map((metric) => metric.id === metricId ? { ...metric, values } : metric) });
    setNotice(valueText.trim() === "" ? "Value cleared. Apply rules to save." : "Value recorded. Apply rules to save.");
  }

  function saveRules(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    onSave({
      ...draft,
      cashDecline: Number(fields.get("cashDecline")),
      coverage: Number(fields.get("coverage")),
      ocfQuarters: Number(fields.get("ocfQuarters")),
      custom: customRules.map((rule) => ({ ...rule, threshold: Number(fields.get(rule.id)) })),
    });
  }

  return (
    <form onSubmit={saveRules} className="screening-editor">
      <p>Rules flag observations for review when the required values are available. Your settings and manual values are saved in this browser.</p>
      <h3>Built-in rules</h3>
      <div className="screening-builtins">
        <label className="screening-enabled">
          <input type="checkbox" checked={draft.cashEnabled !== false} onChange={(event) => setDraft({ ...draft, cashEnabled: event.target.checked })} />
          Flag a year-over-year decline in cash
        </label>
        <label className="ingest-field">Decline of at least (%)
          <input name="cashDecline" type="number" required min="1" max="100" step="any" defaultValue={rules.cashDecline} />
        </label>
        <label className="screening-enabled">
          <input type="checkbox" checked={draft.coverageEnabled !== false} onChange={(event) => setDraft({ ...draft, coverageEnabled: event.target.checked })} />
          Flag low cash coverage of current debt
        </label>
        <label className="ingest-field">Cash / debt below (×)
          <input name="coverage" type="number" required min="0" step="any" defaultValue={rules.coverage} />
        </label>
        <label className="screening-enabled">
          <input type="checkbox" checked={draft.ocfEnabled !== false} onChange={(event) => setDraft({ ...draft, ocfEnabled: event.target.checked })} />
          Flag negative operating cash flow
        </label>
        <label className="ingest-field">Consecutive quarters
          <input name="ocfQuarters" type="number" required min="1" max="12" defaultValue={rules.ocfQuarters ?? 2} />
        </label>
      </div>
      <h3>Custom rules</h3>
      {customRules.map((rule) => (
        <div className="screening-rule-fields" key={rule.id}>
          <label className="ingest-field">Metric
            <select value={rule.metric} onChange={(event) => updateRule(rule.id, { metric: event.target.value })}>
              {metricOptions.map(([id, metric]) => <option key={id} value={id}>{metric.label} ({metric.unit})</option>)}
            </select>
          </label>
          <label className="ingest-field">Comparison
            <select value={rule.operator} onChange={(event) => updateRule(rule.id, { operator: event.target.value as CustomRule["operator"] })}>
              <option value="lt">Below</option>
              <option value="lte">At or below</option>
              <option value="gt">Above</option>
              <option value="gte">At or above</option>
            </select>
          </label>
          <label className="ingest-field">Threshold
            <input name={rule.id} type="number" required step="any" defaultValue={rule.threshold} />
          </label>
          <button type="button" className="icon-button" aria-label={`Remove rule for ${metricOptions.find(([id]) => id === rule.metric)?.[1].label}`} onClick={() => setDraft({ ...draft, custom: customRules.filter((item) => item.id !== rule.id) })}>
            <Trash2 size={16} />
          </button>
        </div>
      ))}
      <button type="button" className="button button-white" onClick={() => setDraft({ ...draft, custom: [...customRules, { id: crypto.randomUUID(), metric: manualMetric?.id ?? "fcf", operator: "lt", threshold: 0 }] })}>
        <Plus size={16} /> Add rule
      </button>
      <h3>User-entered metrics</h3>
      <p>Define a metric such as interest coverage (×), then record a value for a specific company and quarter.</p>
      <div className="screening-metric-fields">
        <label className="ingest-field">Metric name<input value={label} maxLength={80} onChange={(event) => setLabel(event.target.value)} /></label>
        <label className="ingest-field">Unit<input value={unit} maxLength={24} placeholder="e.g. ×, %, USD millions" onChange={(event) => setUnit(event.target.value)} /></label>
        <button type="button" className="button button-white" disabled={!label.trim() || !unit.trim() || metrics.some((metric) => metric.label.toLowerCase() === label.trim().toLowerCase())} onClick={addMetric}>
          <Plus size={16} /> Add metric
        </button>
      </div>
      {metrics.length > 0 && (
        <div className="screening-values">
          <label className="ingest-field">User-entered metric
            <select value={metricId} onChange={(event) => {
              const id = event.target.value;
              setMetricId(id);
              setValueText(String(metrics.find((metric) => metric.id === id)?.values[periodId] ?? ""));
              setNotice("");
            }}>
              <option value="">Select metric</option>
              {metrics.map((metric) => <option value={metric.id} key={metric.id}>{metric.label} ({metric.unit})</option>)}
            </select>
          </label>
          <label className="ingest-field">Company
            <select value={companyId} onChange={(event) => {
              setCompanyId(event.target.value);
              setPeriodId("");
              setValueText("");
              setNotice("");
            }}>
              <option value="">Select company</option>
              {companyList.map((company) => <option value={company.cik} key={company.cik}>{company.company}</option>)}
            </select>
          </label>
          <label className="ingest-field">Fiscal quarter
            <select value={periodId} disabled={!companyId} onChange={(event) => {
              setPeriodId(event.target.value);
              setValueText(String(manualMetric?.values[event.target.value] ?? ""));
              setNotice("");
            }}>
              <option value="">Select quarter</option>
              {periods.map(([id, row]) => <option value={id} key={id}>FY {row.fiscal_year} Q{row.fiscal_quarter} · {row.period_end}</option>)}
            </select>
          </label>
          <label className="ingest-field">Value {manualMetric ? `(${manualMetric.unit})` : ""}
            <input inputMode="decimal" value={valueText} disabled={!manualMetric || !periodId} onChange={(event) => { setValueText(event.target.value); setNotice(""); }} />
          </label>
          <button type="button" className="button button-white" disabled={!manualMetric || !periodId || !Number.isFinite(Number(valueText)) || (valueText.trim() === "" && manualMetric.values[periodId] == null)} onClick={saveMetricValue}>
            {valueText.trim() === "" ? "Clear value" : "Record value"}
          </button>
          {notice && <p role="status">{notice}</p>}
        </div>
      )}
      <div className="screening-apply">
        <button type="submit" className="button button-green">Apply rules</button>
      </div>
    </form>
  );
}
