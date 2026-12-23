"use client";

import { useCallback, useEffect, useState } from "react";
import { Check, ExternalLink, RefreshCw, Search, ShieldCheck, X } from "lucide-react";
import { money } from "../lib/financials";

type InvestigationRow = {
  id: number;
  cik: string;
  company: string;
  accession: string;
  fiscal_year: number | null;
  fiscal_quarter: number | null;
  period_end: string;
  metric: string;
  scope: string;
  filing_version_id: number | null;
  source_run_id: number | null;
  investigation_status: string;
  original_value_usd_m: number | string | null;
  resolution_id: number | null;
  resolution_path: string | null;
  proposal_status: string | null;
  proposed_value_usd_m: number | string | null;
  verified_value_usd_m: number | string | null;
  verification_decision: string | null;
  reconciliation_basis: string | null;
  approval_status: string | null;
  job_id: number | null;
  job_status: string | null;
  job_attempt_count: number | null;
  job_max_attempts: number | null;
  job_next_attempt_at?: string | null;
  ai_cooldown_until?: string | null;
  job_dagster_run_id: string | null;
  evidence_count: number;
  audit_count: number;
  filing_url: string;
};

type InvestigationDetail = {
  exception: InvestigationRow & { source_mode: string };
  latest_job: {
    id: number;
    status: string;
    worker_id: string | null;
    attempt_count: number;
    max_attempts: number;
    next_attempt_at?: string | null;
    dagster_run_id: string | null;
    failure_reason: string;
    lease_expires_at: string | null;
  } | null;
  ai_rate_limit?: {
    provider: string;
    cooldown_until: string;
    reason: string;
  } | null;
  evidence: Array<{
    id: number;
    evidence_id: string;
    concept: string;
    taxonomy_version: string;
    dimensions: string;
    quarters: number;
    value: number | string | null;
    conflict: boolean;
    candidate_values?: Array<number | string>;
    unit: string;
    statement_label: string;
    source_ref: string;
    extraction_method?: string | null;
    table_headers?: string[] | null;
    row_label?: string | null;
    period_label?: string | null;
    measurement_basis?: string | null;
    is_explicit_zero?: boolean | null;
    is_missing?: boolean | null;
    ambiguous_header?: boolean | null;
    conflict_sources?: Array<{
      value: string;
      unit?: string;
      source_ref: string;
      extraction_method?: string;
      row_label?: string;
      period?: string;
    }> | null;
  }>;
  resolutions: Array<{
    id: number;
    resolution_path: string;
    proposal_status: string;
    proposed_value_usd_m: number | string | null;
    verified_value_usd_m: number | string | null;
    verification_decision: string;
    reconciliation_basis: string;
    explanation: string;
    rule_id?: string;
    rule_version?: string;
    calculation_trace?: Record<string, unknown>;
    partial_resolution?: {
      alternative_value_usd_m: number | string;
      measurement_basis: string;
      calculation: string;
      assumptions: string[];
      source_refs: string[];
      uncertainty: string;
    } | null;
    approval_status: string;
    reviewed_by: string | null;
    reviewed_at: string | null;
  }>;
  audit_history: Array<{
    id: number;
    event_type: string;
    actor: string;
    payload: Record<string, unknown>;
    created_at: string;
  }>;
  disputes?: Array<{
    id: number;
    exception_id: number;
    resolution_id: number | null;
    parent_id: number | null;
    author_email: string;
    reason: string;
    supporting_evidence_refs: string[];
    status: string;
    created_at: string;
  }>;
};

const toNum = (v: number | string | null | undefined): number | null => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};

export function InvestigationsPanel() {
  const [company, setCompany] = useState("");
  const [metric, setMetric] = useState("");
  const [quarter, setQuarter] = useState("");
  const [status, setStatus] = useState("");
  const [items, setItems] = useState<InvestigationRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<InvestigationDetail | null>(null);
  const [adminToken, setAdminToken] = useState("");
  const [actionMsg, setActionMsg] = useState("");
  const [disputeOpenFor, setDisputeOpenFor] = useState<number | null>(null);
  const [disputeReason, setDisputeReason] = useState("");
  const [disputeEvidence, setDisputeEvidence] = useState("");
  const [replyText, setReplyText] = useState<Record<number, string>>({});

  const loadList = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams();
      if (company.trim()) params.set("company", company.trim());
      if (metric) params.set("metric", metric);
      if (quarter) params.set("quarter", quarter);
      if (status) params.set("status", status);
      const res = await fetch(`/api/investigations?${params.toString()}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to load investigations.");
      setItems(data.items || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load investigations.");
    } finally {
      setLoading(false);
    }
  }, [company, metric, quarter, status]);

  const loadDetail = useCallback(async (id: number) => {
    setSelectedId(id);
    setActionMsg("");
    try {
      const res = await fetch(`/api/investigations/${id}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to load detail.");
      setDetail(data);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Failed to load detail.");
    }
  }, []);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  const submitDecision = async (resolutionId: number, approved: boolean) => {
    if (!selectedId) return;
    setActionMsg("");
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (adminToken.trim()) headers["x-admin-token"] = adminToken.trim();
      const res = await fetch(`/api/investigations/${selectedId}/decision`, {
        method: "POST",
        headers,
        body: JSON.stringify({ resolution_id: resolutionId, approved }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Action rejected.");
      setActionMsg(approved ? "Approved overlay recorded." : "Resolution rejected.");
      await Promise.all([loadList(), loadDetail(selectedId)]);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Action failed.");
    }
  };

  const triggerInvestigation = async () => {
    if (!detail) return;
    setActionMsg("");
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (adminToken.trim()) headers["x-admin-token"] = adminToken.trim();
      const res = await fetch("/api/investigations/trigger", {
        method: "POST",
        headers,
        body: JSON.stringify({
          cik: detail.exception.cik,
          accession: detail.exception.accession,
          period_end: detail.exception.period_end,
          metric: detail.exception.metric,
          quarter: detail.exception.fiscal_quarter ?? 4,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Trigger rejected.");
      setActionMsg(
        data.deduplicated
          ? `Active job #${data.job_id} already ${data.status}.`
          : `Enqueued job #${data.job_id} (${data.status}).`
      );
      await Promise.all([loadList(), loadDetail(detail.exception.id)]);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Trigger failed.");
    }
  };

  const submitDispute = async (resolutionId: number | null, parentId: number | null = null) => {
    if (!detail) return;
    setActionMsg("");
    const text = parentId ? (replyText[parentId] || "").trim() : disputeReason.trim();
    const refs = parentId ? [] : disputeEvidence.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean);
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (adminToken.trim()) headers["x-admin-token"] = adminToken.trim();
      const res = await fetch(`/api/investigations/${detail.exception.id}/dispute`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          resolution_id: resolutionId,
          parent_id: parentId,
          reason: text,
          supporting_evidence_refs: refs,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Dispute failed.");
      if (parentId) {
        setReplyText((prev) => ({ ...prev, [parentId]: "" }));
        setActionMsg("Discussion reply posted.");
      } else {
        setDisputeOpenFor(null);
        setDisputeReason("");
        setDisputeEvidence("");
        setActionMsg(
          data.reinvestigation_job
            ? `Dispute recorded; reinvestigation job #${data.reinvestigation_job.job_id} queued.`
            : "Dispute recorded."
        );
      }
      await Promise.all([loadList(), loadDetail(detail.exception.id)]);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Dispute failed.");
    }
  };

  return (
    <section className="panel">
      <div className="panel-heading">
        <div>
          <h2>Investigation Center</h2>
          <p className="muted">
            Persistent exception workflow, SEC evidence provenance, and human approval queue.
          </p>
        </div>
        <button className="ghost-btn" onClick={() => void loadList()} disabled={loading}>
          <RefreshCw size={15} /> {loading ? "Refreshing..." : "Refresh"}
        </button>
      </div>

      <div className="filter-row" style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", marginBottom: "1rem" }}>
        <label style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
          <Search size={14} />
          <input
            type="text"
            placeholder="Company or CIK..."
            value={company}
            onChange={(e) => setCompany(e.target.value)}
            aria-label="Filter by company"
          />
        </label>
        <select value={metric} onChange={(e) => setMetric(e.target.value)} aria-label="Filter by metric">
          <option value="">All metrics</option>
          <option value="current_debt_usd_m">Current debt</option>
          <option value="capex_ytd_usd_m">Capital spending (YTD)</option>
        </select>
        <select value={quarter} onChange={(e) => setQuarter(e.target.value)} aria-label="Filter by quarter">
          <option value="">All quarters</option>
          <option value="1">Q1</option>
          <option value="2">Q2</option>
          <option value="3">Q3</option>
          <option value="4">Q4</option>
        </select>
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Filter by status">
          <option value="">All statuses</option>
          <option value="open">open</option>
          <option value="waiting_for_ai_capacity">waiting_for_ai_capacity</option>
          <option value="partial_resolution">partial_resolution</option>
          <option value="awaiting_approval">awaiting_approval</option>
          <option value="approved">approved</option>
          <option value="suspended">suspended</option>
          <option value="rejected">rejected</option>
          <option value="abstained">abstained</option>
          <option value="superseded">superseded</option>
        </select>
      </div>

      {error && <p className="muted" style={{ color: "var(--danger, #b42318)" }}>{error}</p>}

      <div style={{ overflowX: "auto" }}>
        <table className="data-table">
          <thead>
            <tr>
              <th>Company</th>
              <th>Period</th>
              <th>Metric</th>
              <th>Original</th>
              <th>Proposed / Verified</th>
              <th>Verification</th>
              <th>Status</th>
              <th>Job</th>
              <th>Evidence</th>
            </tr>
          </thead>
          <tbody>
            {items.length === 0 ? (
              <tr>
                <td colSpan={9} className="muted">No exception records match the current filters.</td>
              </tr>
            ) : (
              items.map((row) => (
                <tr
                  key={row.id}
                  onClick={() => void loadDetail(row.id)}
                  style={{ cursor: "pointer", background: selectedId === row.id ? "var(--surface-alt, rgba(0,0,0,0.03))" : undefined }}
                >
                  <td><strong>{row.company}</strong></td>
                  <td>{row.fiscal_year ? `${row.fiscal_year} Q${row.fiscal_quarter ?? "?"}` : row.period_end}</td>
                  <td>{row.metric}</td>
                  <td>{money(toNum(row.original_value_usd_m))}</td>
                  <td>{money(toNum(row.verified_value_usd_m ?? row.proposed_value_usd_m))}</td>
                  <td>{row.verification_decision || "—"}</td>
                  <td>
                    <span className="badge">{row.investigation_status}</span>
                    {row.investigation_status === "waiting_for_ai_capacity" && (row.job_next_attempt_at || row.ai_cooldown_until) && (
                      <div className="muted" style={{ fontSize: "0.75rem", marginTop: "0.2rem" }}>
                        Est. resume: {new Date((row.job_next_attempt_at || row.ai_cooldown_until)!).toLocaleTimeString()}
                      </div>
                    )}
                  </td>
                  <td>
                    {row.job_status ? (
                      <span className="badge">{row.job_status} ({row.job_attempt_count}/{row.job_max_attempts})</span>
                    ) : "—"}
                  </td>
                  <td>
                    <a href={row.filing_url} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>
                      SEC <ExternalLink size={12} />
                    </a>{" "}
                    ({row.evidence_count})
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {detail && (
        <div className="panel" style={{ marginTop: "1.25rem", borderTop: "1px solid var(--border)" }}>
          <div className="panel-heading">
            <div>
              <h3>
                <ShieldCheck size={16} /> {detail.exception.company} · {detail.exception.accession}
              </h3>
              <p className="muted">
                {detail.exception.metric} ({detail.exception.period_end}) · Original:{" "}
                <strong>{money(toNum(detail.exception.original_value_usd_m))}</strong> ·{" "}
                <a href={detail.exception.filing_url} target="_blank" rel="noreferrer">
                  View SEC EDGAR Filing <ExternalLink size={12} />
                </a>
              </p>
            </div>
            <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
              <input
                type="password"
                placeholder="Admin token (optional)"
                value={adminToken}
                onChange={(e) => setAdminToken(e.target.value)}
                aria-label="Administrator token"
              />
              <button className="ghost-btn" onClick={() => void triggerInvestigation()}>
                <RefreshCw size={14} /> Queue Investigation
              </button>
            </div>
          </div>

          {detail.latest_job && (
            <p className="muted" style={{ marginBottom: "0.5rem" }}>
              Latest Job #{detail.latest_job.id}: <span className="badge">{detail.latest_job.status}</span> ·
              Attempt {detail.latest_job.attempt_count}/{detail.latest_job.max_attempts}
              {detail.latest_job.worker_id ? ` · Worker ${detail.latest_job.worker_id}` : ""}
              {(detail.latest_job.next_attempt_at || detail.ai_rate_limit?.cooldown_until) ? ` · Est. resume ${new Date((detail.latest_job.next_attempt_at || detail.ai_rate_limit?.cooldown_until)!).toLocaleString()}` : ""}
              {detail.latest_job.dagster_run_id ? ` · Dagster ${detail.latest_job.dagster_run_id}` : ""}
              {detail.latest_job.failure_reason ? ` · Error: ${detail.latest_job.failure_reason}` : ""}
            </p>
          )}

          {actionMsg && <p className="muted" style={{ marginBottom: "0.75rem" }}>{actionMsg}</p>}

          <h4>Resolutions</h4>
          {detail.resolutions.map((r) => (
            <div key={r.id} style={{ padding: "0.6rem 0", borderBottom: "1px solid var(--border)" }}>
              <div>
                <strong>{r.resolution_path}</strong> · {r.proposal_status}
                {r.rule_id ? ` · Rule ${r.rule_id}@${r.rule_version || "1.0.0"}` : ""} · Proposed:{" "}
                {money(toNum(r.proposed_value_usd_m))} · Verified: {money(toNum(r.verified_value_usd_m))} ·{" "}
                <span className="badge">{r.approval_status}</span>
              </div>
              {r.partial_resolution && (
                <div style={{ margin: "0.4rem 0", padding: "0.5rem 0.75rem", borderLeft: "3px solid var(--warning, #b54708)", background: "var(--surface-alt, rgba(0,0,0,0.03))" }}>
                  <div>
                    <strong>Partial / Alternative Estimate:</strong>{" "}
                    {money(toNum(r.partial_resolution.alternative_value_usd_m))}{" "}
                    <span className="badge">Excluded from official metrics &amp; stress simulations</span>
                  </div>
                  <div className="muted" style={{ fontSize: "0.85rem" }}>
                    Basis: {r.partial_resolution.measurement_basis} · Calculation: <code>{r.partial_resolution.calculation}</code>
                  </div>
                  <div className="muted" style={{ fontSize: "0.85rem" }}>
                    Uncertainty: {r.partial_resolution.uncertainty}
                  </div>
                  <div className="muted" style={{ fontSize: "0.8rem" }}>
                    Assumptions: {r.partial_resolution.assumptions.join("; ")} · Sources: {r.partial_resolution.source_refs.join(", ")}
                  </div>
                </div>
              )}
              {r.explanation && <p className="muted" style={{ margin: "0.25rem 0" }}>{r.explanation}</p>}
              {r.calculation_trace && Object.keys(r.calculation_trace).length > 0 && (
                <div className="muted" style={{ fontSize: "0.82rem", margin: "0.3rem 0", paddingLeft: "0.6rem", borderLeft: "2px solid var(--border)" }}>
                  {Boolean(r.calculation_trace.measurement_basis) && (
                    <div>Measurement basis: <strong>{String(r.calculation_trace.measurement_basis)}</strong></div>
                  )}
                  {Boolean(r.calculation_trace.calculation_breakdown) && (
                    <div>Calculation: <code>{String(r.calculation_trace.calculation_breakdown)}</code></div>
                  )}
                  {Array.isArray(r.calculation_trace.inputs) && r.calculation_trace.inputs.length > 0 && (
                    <div>
                      Cited inputs:{" "}
                      {(r.calculation_trace.inputs as Array<Record<string, unknown>>)
                        .map((inp) => `${String(inp.concept || inp.evidence_id)} (${String(inp.relevance || "")})`)
                        .join("; ")}
                    </div>
                  )}
                  {Array.isArray(r.calculation_trace.limitations) && r.calculation_trace.limitations.length > 0 && (
                    <div>Limitations: {(r.calculation_trace.limitations as string[]).join("; ")}</div>
                  )}
                </div>
              )}
              <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.4rem", flexWrap: "wrap" }}>
                {r.approval_status === "pending_human_approval" && (
                  <>
                    <button className="ghost-btn" onClick={() => void submitDecision(r.id, true)}>
                      <Check size={14} /> Approve
                    </button>
                    <button className="ghost-btn" onClick={() => void submitDecision(r.id, false)}>
                      <X size={14} /> Reject
                    </button>
                  </>
                )}
                <button
                  className="ghost-btn"
                  onClick={() => setDisputeOpenFor(disputeOpenFor === r.id ? null : r.id)}
                >
                  Dispute this value
                </button>
              </div>
              {disputeOpenFor === r.id && (
                <div style={{ marginTop: "0.5rem", padding: "0.5rem", border: "1px solid var(--border)" }}>
                  <input
                    type="text"
                    placeholder="Reason for dispute..."
                    value={disputeReason}
                    onChange={(e) => setDisputeReason(e.target.value)}
                    style={{ width: "100%", marginBottom: "0.4rem" }}
                  />
                  <input
                    type="text"
                    placeholder="Supporting evidence ref (e.g. sec_edgar#...:R70.htm or URL)..."
                    value={disputeEvidence}
                    onChange={(e) => setDisputeEvidence(e.target.value)}
                    style={{ width: "100%", marginBottom: "0.4rem" }}
                  />
                  <button className="ghost-btn" onClick={() => void submitDispute(r.id, null)}>
                    Submit Dispute &amp; Queue Reinvestigation
                  </button>
                </div>
              )}
            </div>
          ))}

          <h4 style={{ marginTop: "1rem" }}>Disputes &amp; Discussion ({(detail.disputes || []).length})</h4>
          {(detail.disputes || []).filter((d) => !d.parent_id).map((d) => (
            <div key={d.id} style={{ padding: "0.5rem 0", borderBottom: "1px solid var(--border)" }}>
              <div>
                <strong>{d.author_email}</strong> <span className="badge">{d.status}</span> ·{" "}
                <span className="muted">{new Date(d.created_at).toLocaleString()}</span>
              </div>
              <div>{d.reason}</div>
              {d.supporting_evidence_refs?.length > 0 && (
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  Supporting evidence: {d.supporting_evidence_refs.join(", ")}
                </div>
              )}
              {(detail.disputes || []).filter((c) => c.parent_id === d.id).map((c) => (
                <div key={c.id} className="muted" style={{ marginLeft: "1rem", marginTop: "0.25rem", fontSize: "0.85rem" }}>
                  <strong>{c.author_email}</strong>: {c.reason}
                </div>
              ))}
              <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.3rem" }}>
                <input
                  type="text"
                  placeholder="Add comment to thread..."
                  value={replyText[d.id] || ""}
                  onChange={(e) => setReplyText((prev) => ({ ...prev, [d.id]: e.target.value }))}
                />
                <button className="ghost-btn" onClick={() => void submitDispute(d.resolution_id, d.id)}>
                  Reply
                </button>
              </div>
            </div>
          ))}

          <h4 style={{ marginTop: "1rem" }}>Trusted SEC Evidence ({detail.evidence.length})</h4>
          <table className="data-table">
            <thead>
              <tr>
                <th>Concept &amp; Version</th>
                <th>Dimensions</th>
                <th>Value</th>
                <th>Source Ref</th>
              </tr>
            </thead>
            <tbody>
              {detail.evidence.map((ev) => (
                <tr key={ev.id}>
                  <td>
                    {ev.concept} <span className="muted">({ev.taxonomy_version || "n/a"})</span>
                    {ev.extraction_method && (
                      <div className="muted" style={{ fontSize: "0.75rem" }}>
                        {ev.extraction_method}
                        {ev.measurement_basis ? ` · ${ev.measurement_basis}` : ""}
                        {ev.ambiguous_header ? " · Ambiguous header" : ""}
                      </div>
                    )}
                  </td>
                  <td>{ev.dimensions || "undimensioned"}</td>
                  <td>
                    {ev.conflict ? (
                      <div>
                        <span className="badge" style={{ color: "var(--danger, #b42318)" }}>
                          Conflict warning
                        </span>
                        <div style={{ fontSize: "0.8rem", marginTop: "0.2rem" }}>
                          {ev.conflict_sources && ev.conflict_sources.length > 0
                            ? ev.conflict_sources.map((cs, i) => (
                                <div key={i}>
                                  {cs.value} {cs.unit || ev.unit} <span className="muted">({cs.source_ref})</span>
                                </div>
                              ))
                            : (ev.candidate_values || []).map((v) => `${v} ${ev.unit}`).join(" vs ")}
                        </div>
                      </div>
                    ) : ev.is_missing || ev.value === null ? (
                      <span className="muted">Missing</span>
                    ) : ev.is_explicit_zero || Number(ev.value) === 0 ? (
                      <span>{ev.value} {ev.unit} <span className="muted">(explicit zero)</span></span>
                    ) : (
                      `${ev.value} ${ev.unit}`
                    )}
                  </td>
                  <td>{ev.source_ref}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <h4 style={{ marginTop: "1rem" }}>Immutable Audit Timeline ({detail.audit_history.length})</h4>
          <ul>
            {detail.audit_history.map((a) => (
              <li key={a.id} className="muted">
                <strong>{a.event_type}</strong> by {a.actor} at {new Date(a.created_at).toLocaleString()} —{" "}
                <code>{JSON.stringify(a.payload)}</code>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
