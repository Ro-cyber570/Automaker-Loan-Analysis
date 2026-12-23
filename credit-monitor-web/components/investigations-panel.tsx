"use client";

import { useCallback, useEffect, useState } from "react";
import { Check, ChevronDown, ChevronRight, ExternalLink, RefreshCw, Search, ShieldCheck, X } from "lucide-react";
import { money } from "../lib/financials";

type CompanySummary = {
  cik: string;
  company: string;
  sic: string | null;
  industry: string | null;
  affected_metrics: string[];
  total_issues: number;
  resolved_count: number;
  recovered_count?: number;
  confirmed_count?: number;
  partial_count: number;
  pending_count: number;
  waiting_count: number;
  recovery_queue_count: number;
  latest_period_end: string | null;
};

type SectorOption = {
  sic: string;
  industry: string;
};

type CompanyExceptionItem = {
  id: number;
  cik: string;
  accession: string;
  fiscal_year: number | null;
  fiscal_quarter: number | null;
  period_end: string;
  metric: string;
  source_run_id: number | null;
  investigation_status: string;
  original_value_usd_m: number | string | null;
  resolution_id: number | null;
  resolution_path: string | null;
  proposed_value_usd_m: number | string | null;
  verified_value_usd_m: number | string | null;
  reconciliation_basis: string | null;
  explanation: string | null;
  rule_id?: string | null;
  rule_version?: string | null;
  calculation_trace?: Record<string, unknown> | null;
  partial_resolution?: {
    alternative_value_usd_m: number | string;
    measurement_basis: string;
    calculation: string;
    assumptions: string[];
    source_refs: string[];
    uncertainty: string;
  } | null;
  approval_status: string | null;
  reviewed_by: string | null;
  job_id: number | null;
  job_status: string | null;
  job_dagster_run_id: string | null;
  job_failure_reason: string | null;
  filing_url: string;
  evidence: Array<{
    id: number;
    evidence_id: string;
    concept: string;
    value: number | string | null;
    unit: string;
    conflict: boolean;
    source_ref: string;
  }>;
  audit_history: Array<{
    id: number;
    event_type: string;
    actor: string;
    created_at: string;
  }>;
  disputes: Array<{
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

type RecoveryItem = {
  cik: string;
  accession: string;
  period_end: string;
  metric: string;
  filing_url: string;
  review: string;
  fiscal_year: number | null;
  fiscal_quarter: number | null;
};

type CompanyDetail = {
  company: { cik: string; company: string; sic: string; industry: string };
  exceptions: CompanyExceptionItem[];
  recovery_items: RecoveryItem[];
};

const METRIC_LABELS: Record<string, string> = {
  current_debt_usd_m: "Current debt",
  capex_ytd_usd_m: "Capital spending (YTD)",
};

const STATUS_LABELS: Record<string, string> = {
  approved: "Resolved",
  partial_resolution: "Partial finding",
  awaiting_approval: "Awaiting approval",
  waiting_for_ai_capacity: "Waiting for AI capacity",
  open: "Open",
  abstained: "Unresolved",
  rejected: "Rejected",
  suspended: "Suspended",
};

const toNum = (v: number | string | null | undefined): number | null => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};

function formatReadableExplanation(ex: CompanyExceptionItem): string {
  const corrected = toNum(ex.verified_value_usd_m);
  const metricLabel = METRIC_LABELS[ex.metric] || ex.metric;
  const trace = (ex.calculation_trace || {}) as Record<string, unknown>;
  const basis = ex.reconciliation_basis || "";

  if (corrected !== null) {
    const valTxt = money(corrected);
    if (basis === "segment_partition_debt") {
      return `${metricLabel} is ${valTxt} (USD millions), calculated as the sum of reported industrial and captive-finance current debt segments and reconciled to the SEC balance sheet.`;
    }
    if (basis === "consolidated_current_debt") {
      return `${metricLabel} is ${valTxt} (USD millions), confirmed directly from the consolidated SEC balance sheet.`;
    }
    if (basis === "additive_current_debt" || basis === "balance_sheet_reconciled_debt") {
      return `${metricLabel} is ${valTxt} (USD millions), summed from non-overlapping current debt components and reconciled to total current liabilities on the SEC balance sheet.`;
    }
    if (basis === "zero_debt_reconciled") {
      return `${metricLabel} is $0M (USD millions), confirmed as explicit zero current debt on the SEC balance sheet.`;
    }
    if (basis === "capex_ppe" || basis === "ppe_machinery_equipment_conditional") {
      return `${metricLabel} is ${valTxt} (USD millions), verified from consolidated property, plant, and equipment cash outflows on the SEC statement of cash flows.`;
    }
  }
  const raw = (ex.explanation || "").trim();
  if (raw && !raw.includes("[") && !raw.includes("us-gaap")) return raw;
  if (trace && typeof trace.basis === "string") {
    return `${metricLabel} evaluated under SEC ${trace.basis.replace(/_/g, " ")} disclosure.`;
  }
  return raw || "Pending SEC disclosure review.";
}

export function InvestigationsPanel() {
  const [companyFilter, setCompanyFilter] = useState("");
  const [sectorFilter, setSectorFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [companies, setCompanies] = useState<CompanySummary[]>([]);
  const [sectors, setSectors] = useState<SectorOption[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [expandedCik, setExpandedCik] = useState<string | null>(null);
  const [detail, setDetail] = useState<CompanyDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [actionMsg, setActionMsg] = useState("");

  // Administrative controls are visible only when the server confirms an authenticated admin.
  const [isAdmin, setIsAdmin] = useState(false);

  // Dispute state per exception
  const [disputeOpenFor, setDisputeOpenFor] = useState<number | null>(null);
  const [disputeReason, setDisputeReason] = useState("");
  const [disputeEvidence, setDisputeEvidence] = useState("");
  const [replyText, setReplyText] = useState<Record<number, string>>({});

  const loadCompanies = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams();
      if (companyFilter.trim()) params.set("company", companyFilter.trim());
      if (sectorFilter) params.set("sector", sectorFilter);
      if (statusFilter) params.set("status", statusFilter);
      const res = await fetch(`/api/investigations/companies?${params.toString()}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to load company investigations.");
      setCompanies(data.companies || []);
      setIsAdmin(Boolean(data.is_admin));
      if (Array.isArray(data.sectors)) setSectors(data.sectors);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load company investigations.");
    } finally {
      setLoading(false);
    }
  }, [companyFilter, sectorFilter, statusFilter]);

  const loadCompanyDetail = useCallback(async (cik: string) => {
    setDetailLoading(true);
    setActionMsg("");
    try {
      const res = await fetch(`/api/investigations/companies/${cik}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to load company details.");
      setDetail(data);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Failed to load company details.");
    } finally {
      setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadCompanies();
  }, [loadCompanies]);

  const toggleCompany = (cik: string) => {
    if (expandedCik === cik) {
      setExpandedCik(null);
      setDetail(null);
      return;
    }
    setExpandedCik(cik);
    void loadCompanyDetail(cik);
  };

  const triggerCompanyInvestigation = async (cik: string) => {
    setActionMsg("");
    try {
      const res = await fetch(`/api/investigations/companies/${cik}/trigger`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ max_jobs: 5 }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Company investigation rejected.");
      setActionMsg(
        `Imported ${data.tickets_imported ?? 0} recovery ticket(s); queued ${data.jobs_enqueued ?? 0} job(s).`
      );
      await Promise.all([loadCompanies(), loadCompanyDetail(cik)]);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Company investigation trigger failed.");
    }
  };

  const submitDecision = async (exceptionId: number, resolutionId: number, approved: boolean) => {
    setActionMsg("");
    try {
      const res = await fetch(`/api/investigations/${exceptionId}/decision`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resolution_id: resolutionId, approved }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Decision rejected.");
      setActionMsg(approved ? "Approved overlay recorded." : "Resolution rejected.");
      if (expandedCik) await Promise.all([loadCompanies(), loadCompanyDetail(expandedCik)]);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Decision failed.");
    }
  };

  const submitDispute = async (
    exceptionId: number,
    resolutionId: number | null,
    parentId: number | null = null
  ) => {
    setActionMsg("");
    const text = parentId ? (replyText[parentId] || "").trim() : disputeReason.trim();
    const refs = parentId
      ? []
      : disputeEvidence
          .split(/[\n,]+/)
          .map((s) => s.trim())
          .filter(Boolean);
    try {
      const res = await fetch(`/api/investigations/${exceptionId}/dispute`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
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
        setActionMsg("Dispute recorded.");
      }
      if (expandedCik) await Promise.all([loadCompanies(), loadCompanyDetail(expandedCik)]);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Dispute failed.");
    }
  };

  // Group expanded company exceptions & recovery items by metric
  const groupedByMetric = (() => {
    if (!detail) return [];
    const map = new Map<string, { exceptions: CompanyExceptionItem[]; recovery: RecoveryItem[] }>();
    for (const ex of detail.exceptions) {
      const bucket = map.get(ex.metric) || { exceptions: [], recovery: [] };
      bucket.exceptions.push(ex);
      map.set(ex.metric, bucket);
    }
    for (const rec of detail.recovery_items) {
      const bucket = map.get(rec.metric) || { exceptions: [], recovery: [] };
      bucket.recovery.push(rec);
      map.set(rec.metric, bucket);
    }
    return Array.from(map.entries());
  })();

  return (
    <section className="panel">
      <div
        className="filter-row"
        style={{
          display: "flex",
          gap: "0.75rem",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: "1rem",
        }}
      >
        <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", alignItems: "center" }}>
          <label style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
            <Search size={14} />
            <input
              type="text"
              placeholder="Company or CIK..."
              value={companyFilter}
              onChange={(e) => setCompanyFilter(e.target.value)}
              aria-label="Filter by company"
            />
          </label>
          <select value={sectorFilter} onChange={(e) => setSectorFilter(e.target.value)} aria-label="Filter by sector">
            <option value="">All sectors</option>
            {sectors.map((s) => (
              <option key={s.sic} value={s.sic}>
                {s.industry || s.sic} ({s.sic})
              </option>
            ))}
          </select>
          <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} aria-label="Filter by status">
            <option value="">All statuses</option>
            <option value="pending">Pending / Open</option>
            <option value="resolved">Resolved</option>
            <option value="partial">Partial findings</option>
            <option value="waiting_for_ai_capacity">Waiting for AI capacity</option>
          </select>
        </div>

        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
          <button className="ghost-btn" onClick={() => void loadCompanies()} disabled={loading}>
            <RefreshCw size={15} /> {loading ? "Refreshing..." : "Refresh"}
          </button>
          {isAdmin && (
            <span className="muted" style={{ display: "inline-flex", alignItems: "center", gap: "0.25rem", fontSize: "0.82rem" }}>
              <ShieldCheck size={14} /> Admin
            </span>
          )}
        </div>
      </div>

      {error && <p className="error-text">{error}</p>}
      {actionMsg && <p style={{ marginBottom: "0.75rem", fontWeight: 500 }}>{actionMsg}</p>}

      <div style={{ overflowX: "auto" }}>
        <table className="data-table" style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead>
            <tr>
              <th align="left">Company</th>
              <th align="left">Affected Metrics</th>
              <th align="right">Total Issues</th>
              <th align="right">Resolved</th>
              <th align="right">Partial Findings</th>
              <th align="right">Pending</th>
            </tr>
          </thead>
          <tbody>
            {companies.length === 0 ? (
              <tr>
                <td colSpan={6} className="muted" style={{ padding: "1rem 0" }}>
                  No companies match the selected filters.
                </td>
              </tr>
            ) : (
              companies.map((c) => {
                const isExpanded = expandedCik === c.cik;
                return (
                  <tr
                    key={c.cik}
                    onClick={() => toggleCompany(c.cik)}
                    style={{
                      cursor: "pointer",
                      background: isExpanded ? "rgba(59, 130, 246, 0.06)" : undefined,
                    }}
                  >
                    <td>
                      <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
                        {isExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                        <div>
                          <strong>{c.company}</strong>
                          <div className="muted" style={{ fontSize: "0.82rem" }}>
                            {c.industry || "Sector"} {c.sic ? `(${c.sic})` : ""}
                          </div>
                        </div>
                      </div>
                    </td>
                    <td>
                      {(c.affected_metrics || [])
                        .map((m) => METRIC_LABELS[m] || m)
                        .join(", ")}
                    </td>
                    <td align="right">{c.total_issues}</td>
                    <td align="right">
                      {c.resolved_count}
                      {(c.confirmed_count ?? 0) > 0 && (
                        <div className="muted" style={{ fontSize: "0.75rem" }}>
                          {c.recovered_count ?? 0} new · {c.confirmed_count} confirmed
                        </div>
                      )}
                    </td>
                    <td align="right">{c.partial_count}</td>
                    <td align="right">{c.pending_count}</td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {expandedCik && (
        <div
          style={{
            marginTop: "1.25rem",
            padding: "1rem",
            border: "1px solid var(--border, #d8dee4)",
            borderRadius: "10px",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "0.75rem",
              marginBottom: "0.9rem",
            }}
          >
            <div>
              <h3 style={{ margin: 0 }}>
                {detail?.company.company || expandedCik}
              </h3>
              <span className="muted" style={{ fontSize: "0.85rem" }}>
                {detail?.company.industry} {detail?.company.sic ? `(SIC ${detail.company.sic})` : ""}
              </span>
            </div>
            <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
              {isAdmin && (
                <button
                  type="button"
                  className="primary-btn"
                  onClick={() => void triggerCompanyInvestigation(expandedCik)}
                >
                  Investigate company
                </button>
              )}
              <button
                type="button"
                className="ghost-btn"
                onClick={() => {
                  setExpandedCik(null);
                  setDetail(null);
                }}
              >
                <X size={14} /> Close
              </button>
            </div>
          </div>

          {detailLoading ? (
            <p className="muted">Loading company quarters and metrics...</p>
          ) : groupedByMetric.length === 0 ? (
            <p className="muted">No exception details found for this company.</p>
          ) : (
            groupedByMetric.map(([metricKey, group]) => (
              <div key={metricKey} style={{ marginBottom: "1.25rem" }}>
                <h4 style={{ marginBottom: "0.6rem" }}>
                  {METRIC_LABELS[metricKey] || metricKey}
                </h4>

                {group.exceptions.map((ex) => {
                  const corrected = toNum(ex.verified_value_usd_m);
                  const original = toNum(ex.original_value_usd_m);
                  const statusLabel = STATUS_LABELS[ex.investigation_status] || ex.investigation_status;
                  return (
                    <div
                      key={ex.id}
                      style={{
                        padding: "0.85rem",
                        marginBottom: "0.75rem",
                        border: "1px solid var(--border, #e5e7eb)",
                        borderRadius: "8px",
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          flexWrap: "wrap",
                          gap: "0.5rem",
                        }}
                      >
                        <div>
                          <strong>
                            FY{ex.fiscal_year ?? ex.period_end.slice(0, 4)} Q{ex.fiscal_quarter ?? "?"}
                          </strong>{" "}
                          <span className="muted">({ex.period_end})</span>{" "}
                          <span
                            style={{
                              padding: "0.15rem 0.5rem",
                              borderRadius: "999px",
                              fontSize: "0.78rem",
                              background: "rgba(100,116,139,0.14)",
                            }}
                          >
                            {statusLabel}
                          </span>
                        </div>
                        <a href={ex.filing_url} target="_blank" rel="noreferrer" className="ghost-btn">
                          SEC Filing <ExternalLink size={13} />
                        </a>
                      </div>

                      <div style={{ marginTop: "0.55rem", display: "flex", gap: "1.25rem", flexWrap: "wrap" }}>
                        <span>Original: <strong>{money(original)}</strong></span>
                        <span>Corrected: <strong>{money(corrected)}</strong></span>
                        {original !== null && corrected !== null && original === corrected && (
                          <span className="muted">(Confirmed existing value)</span>
                        )}
                      </div>

                      <p style={{ marginTop: "0.5rem", marginBottom: "0.4rem" }}>
                        {formatReadableExplanation(ex)}
                      </p>

                      {ex.partial_resolution && (
                        <div
                          style={{
                            marginTop: "0.5rem",
                            padding: "0.6rem 0.75rem",
                            background: "rgba(245, 158, 11, 0.08)",
                            borderRadius: "6px",
                          }}
                        >
                          <strong>Partial finding (excluded from official metrics):</strong>{" "}
                          {money(toNum(ex.partial_resolution.alternative_value_usd_m))} —{" "}
                          {ex.partial_resolution.calculation}
                          <div className="muted" style={{ fontSize: "0.84rem", marginTop: "0.25rem" }}>
                            Uncertainty: {ex.partial_resolution.uncertainty}
                          </div>
                        </div>
                      )}

                      {isAdmin && ex.resolution_id && ex.approval_status === "pending_human_approval" && (
                        <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.6rem" }}>
                          <button
                            type="button"
                            className="primary-btn"
                            onClick={() => void submitDecision(ex.id, ex.resolution_id!, true)}
                          >
                            <Check size={14} /> Approve
                          </button>
                          <button
                            type="button"
                            className="ghost-btn"
                            onClick={() => void submitDecision(ex.id, ex.resolution_id!, false)}
                          >
                            Reject
                          </button>
                        </div>
                      )}

                      {/* Disputes & Discussion Thread */}
                      <div style={{ marginTop: "0.75rem" }}>
                        <button
                          type="button"
                          className="ghost-btn"
                          onClick={() => setDisputeOpenFor(disputeOpenFor === ex.id ? null : ex.id)}
                        >
                          {disputeOpenFor === ex.id ? "Cancel dispute" : "Dispute this value"}
                        </button>

                        {disputeOpenFor === ex.id && (
                          <div style={{ marginTop: "0.5rem", display: "grid", gap: "0.45rem", maxWidth: "520px" }}>
                            <textarea
                              rows={2}
                              placeholder="Explain why this value or basis should be reviewed..."
                              value={disputeReason}
                              onChange={(e) => setDisputeReason(e.target.value)}
                            />
                            <input
                              type="text"
                              placeholder="Supporting SEC evidence references (comma-separated)..."
                              value={disputeEvidence}
                              onChange={(e) => setDisputeEvidence(e.target.value)}
                            />
                            <button
                              type="button"
                              className="primary-btn"
                              onClick={() => void submitDispute(ex.id, ex.resolution_id, null)}
                            >
                              Submit dispute
                            </button>
                          </div>
                        )}

                        {ex.disputes.length > 0 && (
                          <div style={{ marginTop: "0.6rem", paddingLeft: "0.75rem", borderLeft: "2px solid #cbd5e1" }}>
                            {ex.disputes.map((d) => (
                              <div key={d.id} style={{ marginBottom: "0.5rem", fontSize: "0.88rem" }}>
                                <strong>{d.author_email}</strong> <span className="muted">({d.status})</span>: {d.reason}
                                {!d.parent_id && (
                                  <div style={{ display: "flex", gap: "0.4rem", marginTop: "0.25rem" }}>
                                    <input
                                      type="text"
                                      placeholder="Reply..."
                                      value={replyText[d.id] || ""}
                                      onChange={(e) =>
                                        setReplyText((prev) => ({ ...prev, [d.id]: e.target.value }))
                                      }
                                    />
                                    <button
                                      type="button"
                                      className="ghost-btn"
                                      onClick={() => void submitDispute(ex.id, ex.resolution_id, d.id)}
                                    >
                                      Reply
                                    </button>
                                  </div>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>

                      {/* Advanced Technical Details hidden by default */}
                      <details style={{ marginTop: "0.7rem" }}>
                        <summary style={{ cursor: "pointer", fontSize: "0.85rem" }} className="muted">
                          Advanced technical details (IDs, raw evidence, job logs &amp; audit history)
                        </summary>
                        <div style={{ marginTop: "0.5rem", fontSize: "0.82rem" }} className="muted">
                          <div>
                            Exception #{ex.id} · Accession {ex.accession} · Run {ex.source_run_id ?? "n/a"} · Rule{" "}
                            {ex.rule_id || "n/a"} {ex.rule_version || ""}
                          </div>
                          {ex.job_id && (
                            <div>
                              Job #{ex.job_id} ({ex.job_status}) · Dagster {ex.job_dagster_run_id || "n/a"}
                              {ex.job_failure_reason ? ` · Note: ${ex.job_failure_reason}` : ""}
                            </div>
                          )}
                          <div>Evidence items: {ex.evidence.length}</div>
                          {ex.calculation_trace && Object.keys(ex.calculation_trace).length > 0 && (
                            <pre style={{ whiteSpace: "pre-wrap", fontSize: "0.78rem" }}>
                              {JSON.stringify(ex.calculation_trace, null, 2)}
                            </pre>
                          )}
                          {ex.audit_history.length > 0 && (
                            <ul>
                              {ex.audit_history.map((a) => (
                                <li key={a.id}>
                                  {a.event_type} by {a.actor} ({a.created_at})
                                </li>
                              ))}
                            </ul>
                          )}
                        </div>
                      </details>
                    </div>
                  );
                })}

                {group.recovery.map((rec) => (
                  <div
                    key={`${rec.accession}-${rec.metric}`}
                    style={{
                      padding: "0.75rem",
                      marginBottom: "0.6rem",
                      border: "1px dashed var(--border, #cbd5e1)",
                      borderRadius: "8px",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
                      <div>
                        <strong>
                          FY{rec.fiscal_year ?? rec.period_end.slice(0, 4)} Q{rec.fiscal_quarter ?? "?"}
                        </strong>{" "}
                        <span className="muted">({rec.period_end}) · Recovery queue (not yet investigated)</span>
                      </div>
                      <a href={rec.filing_url} target="_blank" rel="noreferrer" className="ghost-btn">
                        SEC Filing <ExternalLink size={13} />
                      </a>
                    </div>
                    <p className="muted" style={{ marginTop: "0.35rem", marginBottom: 0, fontSize: "0.88rem" }}>
                      {rec.review}
                    </p>
                  </div>
                ))}
              </div>
            ))
          )}
        </div>
      )}
    </section>
  );
}
