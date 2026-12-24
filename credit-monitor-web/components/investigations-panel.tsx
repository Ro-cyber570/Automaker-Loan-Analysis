"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowUpDown,
  Check,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Filter,
  MessageSquareWarning,
  RefreshCw,
  Search,
  ShieldCheck,
  X,
} from "lucide-react";
import { money } from "../lib/financials";
import {
  readSessionJson,
  readUrlParams,
  restoreScrollPosition,
  saveScrollPosition,
  writeSessionJson,
  writeUrlParams,
} from "../lib/ui-state";

type CompanySummary = {
  cik: string;
  company: string;
  sic: string | null;
  industry: string | null;
  affected_metrics: string[];
  periods?: string[];
  total_issues: number;
  resolved_count: number;
  verified_count?: number;
  recovered_count?: number;
  confirmed_count?: number;
  partial_count: number;
  insufficient_evidence_count?: number;
  rejected_count?: number;
  queued_count?: number;
  processing_count?: number;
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
  job_next_attempt_at?: string | null;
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

type GranularStatusKey =
  | "verified"
  | "confirmed"
  | "partial"
  | "insufficient_evidence"
  | "verification_rejected"
  | "waiting_for_ai_capacity"
  | "processing"
  | "queued";

type SortKey =
  | "company"
  | "total_issues"
  | "verified"
  | "confirmed"
  | "partial"
  | "insufficient"
  | "rejected"
  | "pending";

const METRIC_LABELS: Record<string, string> = {
  current_debt_usd_m: "Current debt",
  capex_ytd_usd_m: "Capital spending (YTD)",
};

const GRANULAR_STATUS_META: Record<
  GranularStatusKey,
  { label: string; bg: string; fg: string; border: string }
> = {
  verified: {
    label: "Verified",
    bg: "#ecfdf5",
    fg: "#065f46",
    border: "#a7f3d0",
  },
  confirmed: {
    label: "Confirmed",
    bg: "#eff6ff",
    fg: "#1e40af",
    border: "#bfdbfe",
  },
  partial: {
    label: "Partial finding",
    bg: "#fffbeb",
    fg: "#92400e",
    border: "#fde68a",
  },
  insufficient_evidence: {
    label: "Insufficient evidence",
    bg: "#f1f5f9",
    fg: "#334155",
    border: "#cbd5e1",
  },
  verification_rejected: {
    label: "Verification rejected",
    bg: "#fef2f2",
    fg: "#991b1b",
    border: "#fecaca",
  },
  waiting_for_ai_capacity: {
    label: "Waiting for AI capacity",
    bg: "#fff7ed",
    fg: "#9a3412",
    border: "#fed7aa",
  },
  processing: {
    label: "Processing",
    bg: "#eef2ff",
    fg: "#3730a3",
    border: "#c7d2fe",
  },
  queued: {
    label: "Queued",
    bg: "#f8fafc",
    fg: "#475569",
    border: "#cbd5e1",
  },
};

const PAGE_SIZE = 15;

const VALID_SORT_KEYS = new Set<SortKey>([
  "company",
  "total_issues",
  "verified",
  "confirmed",
  "partial",
  "insufficient",
  "rejected",
  "pending",
]);
const VALID_STATUS_FILTERS = new Set<string>([
  "verified",
  "confirmed",
  "partial",
  "insufficient_evidence",
  "verification_rejected",
  "queued",
  "processing",
  "waiting_for_ai_capacity",
]);
const VALID_METRIC_FILTERS = new Set<string>(["current_debt_usd_m", "capex_ytd_usd_m"]);
const SS_ADV_FILTERS = "fs:inv:advanced-filters";
const SS_TECH_DETAILS = "fs:inv:tech-details";
const SS_DISPUTE_OPEN = "fs:inv:dispute-open";
const SS_LIST_SCROLL = "fs:inv:scroll";
const ssDetailScroll = (cik: string) => `fs:inv:detail-scroll:${cik}`;

const toNum = (v: number | string | null | undefined): number | null => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};

function resolveGranularStatus(ex: CompanyExceptionItem): GranularStatusKey {
  const orig = toNum(ex.original_value_usd_m);
  const ver = toNum(ex.verified_value_usd_m);
  if (ex.investigation_status === "approved") {
    return orig !== null && ver !== null && orig === ver ? "confirmed" : "verified";
  }
  if (ex.investigation_status === "partial_resolution") return "partial";
  if (ex.investigation_status === "abstained") return "insufficient_evidence";
  if (ex.investigation_status === "waiting_for_ai_capacity") return "waiting_for_ai_capacity";
  if (ex.investigation_status === "in_progress" || ex.job_status === "claimed") return "processing";
  if (ex.investigation_status === "open" && ex.approval_status === "rejected") {
    return "verification_rejected";
  }
  return "queued";
}

function formatReadableExplanation(ex: CompanyExceptionItem): string {
  const corrected = toNum(ex.verified_value_usd_m);
  const metricLabel = METRIC_LABELS[ex.metric] || ex.metric;
  const trace = (ex.calculation_trace || {}) as Record<string, unknown>;
  const basis = ex.reconciliation_basis || "";

  if (corrected !== null) {
    const valTxt = money(corrected);
    if (basis === "segment_partition_debt") {
      return `${metricLabel} is ${valTxt} (USD millions), summed from industrial and captive-finance current debt segments and reconciled to the SEC balance sheet.`;
    }
    if (basis === "consolidated_current_debt") {
      return `${metricLabel} is ${valTxt} (USD millions), confirmed directly from the consolidated SEC balance sheet.`;
    }
    if (
      basis === "additive_current_debt" ||
      basis === "balance_sheet_reconciled_debt" ||
      basis === "balance_sheet_cal_reconciled_debt"
    ) {
      return `${metricLabel} is ${valTxt} (USD millions), summed from non-overlapping current debt components and reconciled to total current liabilities on the SEC balance sheet.`;
    }
    if (basis === "zero_debt_reconciled" || basis === "balance_sheet_cal_zero_debt_reconciled") {
      return `${metricLabel} is $0M (USD millions), confirmed as zero current debt through exact current-liability balance-sheet reconciliation.`;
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

function buildSecEvidenceUrl(filingUrl: string, sourceRef: string): string {
  const m = /sec_edgar(?:_live)?#[0-9-]+:([^:\s]+)/i.exec(sourceRef);
  if (m && filingUrl.includes("-index.htm")) {
    const baseDir = filingUrl.replace(/[^/]+$/, "");
    return `${baseDir}${m[1]}`;
  }
  return filingUrl;
}

export function InvestigationsPanel() {
  const [companyFilter, setCompanyFilter] = useState("");
  const [sectorFilter, setSectorFilter] = useState("");
  const [metricFilter, setMetricFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [periodFilter, setPeriodFilter] = useState("");
  const [showAdvancedFilters, setShowAdvancedFilters] = useState(false);

  const [companies, setCompanies] = useState<CompanySummary[]>([]);
  const [sectors, setSectors] = useState<SectorOption[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [sortKey, setSortKey] = useState<SortKey>("pending");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(1);

  const [selectedCik, setSelectedCik] = useState<string | null>(null);
  const [selectedExceptionId, setSelectedExceptionId] = useState<number | null>(null);
  const [detail, setDetail] = useState<CompanyDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [actionMsg, setActionMsg] = useState("");
  const [urlHydrated, setUrlHydrated] = useState(false);
  const [expandedTechIds, setExpandedTechIds] = useState<Record<number, boolean>>({});

  const [isAdmin, setIsAdmin] = useState(false);

  // Dispute state per exception
  const [disputeOpenFor, setDisputeOpenFor] = useState<number | null>(null);
  const [disputeReason, setDisputeReason] = useState("");
  const [disputeEvidence, setDisputeEvidence] = useState("");
  const [replyText, setReplyText] = useState<Record<number, string>>({});

  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const lastTriggerRef = useRef<HTMLButtonElement | null>(null);
  const detailPanelRef = useRef<HTMLElement | null>(null);
  const listScrollRestoredRef = useRef(false);
  const detailScrollRestoredForRef = useRef<string | null>(null);

  const loadCompanies = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams();
      if (companyFilter.trim()) params.set("company", companyFilter.trim());
      if (sectorFilter) params.set("sector", sectorFilter);
      if (metricFilter) params.set("metric", metricFilter);
      if (statusFilter) params.set("status", statusFilter);
      if (periodFilter) params.set("period", periodFilter);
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
  }, [companyFilter, sectorFilter, metricFilter, statusFilter, periodFilter]);

  const loadCompanyDetail = useCallback(async (cik: string) => {
    setDetailLoading(true);
    setActionMsg("");
    try {
      const res = await fetch(`/api/investigations/companies/${encodeURIComponent(cik)}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok || !data?.company) {
        throw new Error(data?.error || "Company investigation not found.");
      }
      setDetail(data);
    } catch (e) {
      setDetail(null);
      setSelectedCik(null);
      setSelectedExceptionId(null);
      setDisputeOpenFor(null);
      writeUrlParams({ cik: null, inv: null }, { replace: true });
      setActionMsg(
        e instanceof Error && /not found/i.test(e.message)
          ? `Company selection (${cik}) is no longer available and was cleared.`
          : e instanceof Error
            ? e.message
            : "Failed to load company details."
      );
    } finally {
      setDetailLoading(false);
    }
  }, []);

  const applyUrlState = useCallback(
    (loadDetailIfChanged: boolean) => {
      const params = readUrlParams();
      const nextCompany = params.get("company") || "";
      const nextSector = params.get("sector") || "";
      const rawMetric = params.get("metric") || "";
      const nextMetric = VALID_METRIC_FILTERS.has(rawMetric) ? rawMetric : "";
      const rawStatus = params.get("status") || "";
      const nextStatus = VALID_STATUS_FILTERS.has(rawStatus) ? rawStatus : "";
      const rawPeriod = params.get("period") || "";
      const nextPeriod = /^\d{4}$/.test(rawPeriod) ? rawPeriod : "";

      const rawSort = (params.get("sort") || "") as SortKey;
      const nextSort: SortKey = VALID_SORT_KEYS.has(rawSort) ? rawSort : "pending";
      const rawDir = params.get("dir");
      const nextDir: "asc" | "desc" = rawDir === "asc" || rawDir === "desc" ? rawDir : nextSort === "company" ? "asc" : "desc";
      const rawPage = Number(params.get("page") || "1");
      const nextPage = Number.isInteger(rawPage) && rawPage >= 1 ? rawPage : 1;

      const rawCik = (params.get("cik") || "").trim();
      const nextCik = /^\d{4,12}$/.test(rawCik) ? rawCik : null;
      const rawInv = params.get("inv");
      const parsedInv = rawInv ? Number(rawInv) : NaN;
      const nextInv = Number.isInteger(parsedInv) && parsedInv > 0 ? parsedInv : null;

      setCompanyFilter(nextCompany);
      setSectorFilter(nextSector);
      setMetricFilter(nextMetric);
      setStatusFilter(nextStatus);
      setPeriodFilter(nextPeriod);
      setSortKey(nextSort);
      setSortDir(nextDir);
      setPage(nextPage);
      setSelectedCik(nextCik);
      setSelectedExceptionId(nextInv);

      // Clean any invalid query params in place
      writeUrlParams(
        {
          company: nextCompany || null,
          sector: nextSector || null,
          metric: nextMetric || null,
          status: nextStatus || null,
          period: nextPeriod || null,
          sort: nextSort === "pending" ? null : nextSort,
          dir: nextSort === "pending" && nextDir === "desc" ? null : nextDir,
          page: nextPage > 1 ? nextPage : null,
          cik: nextCik,
          inv: nextCik ? nextInv : null,
        },
        { replace: true }
      );

      if (loadDetailIfChanged) {
        if (nextCik) {
          void loadCompanyDetail(nextCik);
        } else {
          setDetail(null);
        }
      }
    },
    [loadCompanyDetail]
  );

  // Hydrate URL & sessionStorage once on mount
  useEffect(() => {
    setShowAdvancedFilters(readSessionJson<boolean>(SS_ADV_FILTERS, false));
    setExpandedTechIds(readSessionJson<Record<number, boolean>>(SS_TECH_DETAILS, {}));
    setDisputeOpenFor(readSessionJson<number | null>(SS_DISPUTE_OPEN, null));
    applyUrlState(true);
    setUrlHydrated(true);
  }, [applyUrlState]);

  // Support browser back/forward navigation
  useEffect(() => {
    const onPopState = () => {
      applyUrlState(true);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, [applyUrlState]);

  useEffect(() => {
    if (!urlHydrated) return;
    void loadCompanies();
  }, [urlHydrated, loadCompanies]);

  const closeDetail = useCallback(() => {
    const closingCik = selectedCik;
    setSelectedCik(null);
    setSelectedExceptionId(null);
    setDetail(null);
    setDisputeOpenFor(null);
    writeSessionJson(SS_DISPUTE_OPEN, null);
    if (closingCik) writeSessionJson(ssDetailScroll(closingCik), null);
    writeUrlParams({ cik: null, inv: null });
    lastTriggerRef.current?.focus();
  }, [selectedCik]);

  useEffect(() => {
    if (!selectedCik) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeDetail();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedCik, closeDetail]);

  useEffect(() => {
    if (selectedCik && closeBtnRef.current) {
      closeBtnRef.current.focus();
    }
  }, [selectedCik]);

  const openCompany = (cik: string, triggerBtn?: HTMLButtonElement | null) => {
    if (selectedCik === cik) {
      closeDetail();
      return;
    }
    if (triggerBtn) lastTriggerRef.current = triggerBtn;
    detailScrollRestoredForRef.current = null;
    setSelectedCik(cik);
    setSelectedExceptionId(null);
    setDisputeOpenFor(null);
    writeSessionJson(SS_DISPUTE_OPEN, null);
    writeUrlParams({ cik, inv: null });
    void loadCompanyDetail(cik);
  };

  const selectInvestigation = (exId: number) => {
    const next = selectedExceptionId === exId ? null : exId;
    setSelectedExceptionId(next);
    writeUrlParams({ inv: next });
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
      if (selectedCik) await Promise.all([loadCompanies(), loadCompanyDetail(selectedCik)]);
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
        setActionMsg("Dispute recorded and queued for review.");
      }
      if (selectedCik) await Promise.all([loadCompanies(), loadCompanyDetail(selectedCik)]);
    } catch (e) {
      setActionMsg(e instanceof Error ? e.message : "Dispute failed.");
    }
  };

  const clearAllFilters = () => {
    setCompanyFilter("");
    setSectorFilter("");
    setMetricFilter("");
    setStatusFilter("");
    setPeriodFilter("");
    setPage(1);
    writeUrlParams({
      company: null,
      sector: null,
      metric: null,
      status: null,
      period: null,
      page: null,
    });
  };

  const hasActiveFilters = Boolean(
    companyFilter.trim() || sectorFilter || metricFilter || statusFilter || periodFilter
  );

  // Aggregate status summary counts across returned companies
  const summaryTotals = useMemo(() => {
    return companies.reduce(
      (acc, c) => {
        const verified = c.verified_count ?? c.recovered_count ?? c.resolved_count;
        const confirmed = c.confirmed_count ?? 0;
        const insuff = c.insufficient_evidence_count ?? 0;
        const rej = c.rejected_count ?? 0;
        const queuedProc = (c.queued_count ?? 0) + (c.processing_count ?? 0);
        acc.verified += verified;
        acc.confirmed += confirmed;
        acc.partial += c.partial_count;
        acc.insufficient_evidence += insuff;
        acc.verification_rejected += rej;
        acc.waiting += c.waiting_count ?? 0;
        acc.queued_processing += queuedProc;
        return acc;
      },
      {
        verified: 0,
        confirmed: 0,
        partial: 0,
        insufficient_evidence: 0,
        verification_rejected: 0,
        waiting: 0,
        queued_processing: 0,
      }
    );
  }, [companies]);

  const availablePeriods = useMemo(() => {
    const years = new Set<string>();
    for (const c of companies) {
      for (const p of c.periods || []) {
        if (p && p.length >= 4) years.add(p.slice(0, 4));
      }
    }
    return Array.from(years).sort((a, b) => b.localeCompare(a));
  }, [companies]);

  const toggleSort = (key: SortKey) => {
    let nextKey = sortKey;
    let nextDir = sortDir;
    if (sortKey === key) {
      nextDir = sortDir === "asc" ? "desc" : "asc";
    } else {
      nextKey = key;
      nextDir = key === "company" ? "asc" : "desc";
    }
    setSortKey(nextKey);
    setSortDir(nextDir);
    setPage(1);
    writeUrlParams({
      sort: nextKey === "pending" ? null : nextKey,
      dir: nextKey === "pending" && nextDir === "desc" ? null : nextDir,
      page: null,
    });
  };

  const sortedCompanies = useMemo(() => {
    const list = [...companies];
    list.sort((a, b) => {
      const mul = sortDir === "asc" ? 1 : -1;
      if (sortKey === "company") {
        return a.company.localeCompare(b.company) * mul;
      }
      const getVal = (c: CompanySummary) => {
        if (sortKey === "total_issues") return c.total_issues;
        if (sortKey === "verified") return c.verified_count ?? c.recovered_count ?? c.resolved_count;
        if (sortKey === "confirmed") return c.confirmed_count ?? 0;
        if (sortKey === "partial") return c.partial_count;
        if (sortKey === "insufficient") return c.insufficient_evidence_count ?? 0;
        if (sortKey === "rejected") return c.rejected_count ?? 0;
        return c.pending_count;
      };
      return (getVal(a) - getVal(b)) * mul;
    });
    return list;
  }, [companies, sortKey, sortDir]);

  const totalPages = Math.max(1, Math.ceil(sortedCompanies.length / PAGE_SIZE));
  const clampedPage = Math.min(page, totalPages);
  const pagedCompanies = sortedCompanies.slice((clampedPage - 1) * PAGE_SIZE, clampedPage * PAGE_SIZE);

  // Clamp stale/out-of-range page after companies finish loading
  useEffect(() => {
    if (!urlHydrated || loading) return;
    if (page > totalPages) {
      setPage(totalPages);
      writeUrlParams({ page: totalPages > 1 ? totalPages : null }, { replace: true });
    }
  }, [urlHydrated, loading, page, totalPages]);

  // Save window scroll position & restore after companies finish loading
  useEffect(() => {
    if (!urlHydrated) return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const onScroll = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => saveScrollPosition(SS_LIST_SCROLL), 120);
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      if (timer) clearTimeout(timer);
    };
  }, [urlHydrated]);

  useEffect(() => {
    if (!urlHydrated || loading || companies.length === 0 || listScrollRestoredRef.current) return;
    listScrollRestoredRef.current = true;
    return restoreScrollPosition(SS_LIST_SCROLL);
  }, [urlHydrated, loading, companies.length]);

  // Validate selectedCik, selectedExceptionId & restore detail scroll / focused investigation after detail loads
  useEffect(() => {
    if (!urlHydrated || detailLoading || !selectedCik || !detail) return;
    const exceptions = detail.exceptions || [];
    const recovery = detail.recovery_items || [];
    if (
      !loading &&
      exceptions.length === 0 &&
      recovery.length === 0 &&
      !companies.some((c) => c.cik === selectedCik)
    ) {
      const staleCik = selectedCik;
      setDetail(null);
      setSelectedCik(null);
      setSelectedExceptionId(null);
      setDisputeOpenFor(null);
      writeSessionJson(SS_DISPUTE_OPEN, null);
      writeUrlParams({ cik: null, inv: null }, { replace: true });
      setActionMsg(`Company selection (${staleCik}) is no longer available and was cleared.`);
      return;
    }
    if (selectedExceptionId !== null && !exceptions.some((ex) => Number(ex.id) === selectedExceptionId)) {
      setSelectedExceptionId(null);
      writeUrlParams({ inv: null }, { replace: true });
    }
    if (disputeOpenFor !== null && !exceptions.some((ex) => Number(ex.id) === disputeOpenFor)) {
      setDisputeOpenFor(null);
      writeSessionJson(SS_DISPUTE_OPEN, null);
    }
    if (detailScrollRestoredForRef.current === selectedCik) return;
    detailScrollRestoredForRef.current = selectedCik;

    if (selectedExceptionId !== null && exceptions.some((ex) => Number(ex.id) === selectedExceptionId)) {
      const raf = window.requestAnimationFrame(() => {
        document.getElementById(`inv-ex-${selectedExceptionId}`)?.scrollIntoView({
          block: "nearest",
          behavior: "auto",
        });
      });
      return () => window.cancelAnimationFrame(raf);
    }
    return restoreScrollPosition(ssDetailScroll(selectedCik), detailPanelRef.current);
  }, [urlHydrated, detailLoading, selectedCik, detail, selectedExceptionId, disputeOpenFor]);

  // Persist sessionStorage for advanced filters, expanded tech details, and open dispute form
  useEffect(() => {
    if (!urlHydrated) return;
    writeSessionJson(SS_ADV_FILTERS, showAdvancedFilters);
  }, [urlHydrated, showAdvancedFilters]);

  useEffect(() => {
    if (!urlHydrated) return;
    writeSessionJson(SS_TECH_DETAILS, expandedTechIds);
  }, [urlHydrated, expandedTechIds]);

  useEffect(() => {
    if (!urlHydrated) return;
    writeSessionJson(SS_DISPUTE_OPEN, disputeOpenFor);
  }, [urlHydrated, disputeOpenFor]);

  const groupedByMetric = useMemo(() => {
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
  }, [detail]);

  const summaryChips: Array<{ key: string; label: string; count: number; statusKey: GranularStatusKey }> = [
    { key: "verified", label: "Verified", count: summaryTotals.verified, statusKey: "verified" },
    { key: "confirmed", label: "Confirmed", count: summaryTotals.confirmed, statusKey: "confirmed" },
    { key: "partial", label: "Partial", count: summaryTotals.partial, statusKey: "partial" },
    {
      key: "insufficient_evidence",
      label: "Insufficient evidence",
      count: summaryTotals.insufficient_evidence,
      statusKey: "insufficient_evidence",
    },
    {
      key: "verification_rejected",
      label: "Verification rejected",
      count: summaryTotals.verification_rejected,
      statusKey: "verification_rejected",
    },
    {
      key: "waiting_for_ai_capacity",
      label: "Waiting AI",
      count: summaryTotals.waiting,
      statusKey: "waiting_for_ai_capacity",
    },
    {
      key: "queued",
      label: "Queued / Processing",
      count: summaryTotals.queued_processing,
      statusKey: "queued",
    },
  ];

  return (
    <section className="panel inv-workspace" aria-label="Investigation workspace">
      {/* Clickable Status Summary Chips */}
      <div className="inv-status-bar" role="group" aria-label="Investigation status summary">
        {summaryChips.map((chip) => {
          const active = statusFilter === chip.key;
          const tone = GRANULAR_STATUS_META[chip.statusKey];
          return (
            <button
              key={chip.key}
              type="button"
              className={`inv-status-chip ${active ? "is-active" : ""}`}
              aria-pressed={active}
              onClick={() => {
                const next = active ? "" : chip.key;
                setStatusFilter(next);
                setPage(1);
                writeUrlParams({ status: next || null, page: null });
              }}
              style={
                active
                  ? { background: tone.fg, color: "#ffffff", borderColor: tone.fg }
                  : { background: tone.bg, color: tone.fg, borderColor: tone.border }
              }
            >
              <span>{chip.label}</span>
              <strong>{chip.count}</strong>
            </button>
          );
        })}
      </div>

      {/* Focused Investigation Filter Toolbar */}
      <div className="inv-toolbar">
        <div className="inv-toolbar-filters">
          <label className="inv-search-field">
            <Search size={14} aria-hidden="true" />
            <input
              type="text"
              placeholder="Search company or CIK..."
              value={companyFilter}
              onChange={(e) => {
                const next = e.target.value;
                setCompanyFilter(next);
                setPage(1);
                writeUrlParams({ company: next.trim() || null, page: null }, { replace: true });
              }}
              aria-label="Search company or CIK"
            />
          </label>

          <select
            value={sectorFilter}
            onChange={(e) => {
              const next = e.target.value;
              setSectorFilter(next);
              setPage(1);
              writeUrlParams({ sector: next || null, page: null });
            }}
            aria-label="Filter by sector"
          >
            <option value="">All sectors</option>
            {sectors.map((s) => (
              <option key={s.sic} value={s.sic}>
                {s.industry || s.sic} ({s.sic})
              </option>
            ))}
          </select>

          <select
            value={metricFilter}
            onChange={(e) => {
              const next = e.target.value;
              setMetricFilter(next);
              setPage(1);
              writeUrlParams({ metric: next || null, page: null });
            }}
            aria-label="Filter by metric"
          >
            <option value="">All metrics</option>
            <option value="current_debt_usd_m">Current debt</option>
            <option value="capex_ytd_usd_m">Capital spending (YTD)</option>
          </select>

          <select
            value={statusFilter}
            onChange={(e) => {
              const next = e.target.value;
              setStatusFilter(next);
              setPage(1);
              writeUrlParams({ status: next || null, page: null });
            }}
            aria-label="Filter by investigation status"
          >
            <option value="">All statuses</option>
            <option value="verified">Verified</option>
            <option value="confirmed">Confirmed</option>
            <option value="partial">Partial finding</option>
            <option value="insufficient_evidence">Insufficient evidence</option>
            <option value="verification_rejected">Verification rejected</option>
            <option value="queued">Queued</option>
            <option value="processing">Processing</option>
            <option value="waiting_for_ai_capacity">Waiting for AI capacity</option>
          </select>

          <button
            type="button"
            className={`ghost-btn ${showAdvancedFilters ? "is-active" : ""}`}
            aria-expanded={showAdvancedFilters}
            onClick={() => setShowAdvancedFilters((v) => !v)}
          >
            <Filter size={14} /> Advanced
          </button>

          {hasActiveFilters && (
            <button type="button" className="ghost-btn" onClick={clearAllFilters}>
              Clear all filters
            </button>
          )}
        </div>

        <div className="inv-toolbar-actions">
          <button type="button" className="ghost-btn" onClick={() => void loadCompanies()} disabled={loading}>
            <RefreshCw size={14} className={loading ? "spin" : ""} /> {loading ? "Loading..." : "Refresh"}
          </button>
          {isAdmin && (
            <span className="inv-admin-badge">
              <ShieldCheck size={14} /> Admin
            </span>
          )}
        </div>
      </div>

      {showAdvancedFilters && (
        <div className="inv-advanced-bar">
          <label className="inv-period-label">
            <span>Reporting year</span>
            <select
              value={periodFilter}
              onChange={(e) => {
                const next = e.target.value;
                setPeriodFilter(next);
                setPage(1);
                writeUrlParams({ period: next || null, page: null });
              }}
              aria-label="Filter by reporting year"
            >
              <option value="">All reporting periods</option>
              {availablePeriods.map((yr) => (
                <option key={yr} value={yr}>
                  FY {yr}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}

      {error && (
        <div className="inv-alert inv-alert-error" role="alert">
          <AlertCircle size={15} /> {error}
        </div>
      )}
      {actionMsg && (
        <div className="inv-alert inv-alert-info" role="status">
          {actionMsg}
        </div>
      )}

      {/* Master-Detail Layout */}
      <div className={`inv-master-detail ${selectedCik ? "has-detail" : ""}`}>
        <div className="inv-master-pane">
          <div style={{ overflowX: "auto" }}>
            <table className="data-table inv-table">
              <thead>
                <tr>
                  <th align="left" aria-sort={sortKey === "company" ? (sortDir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" className="inv-sort-btn" onClick={() => toggleSort("company")}>
                      Company <ArrowUpDown size={12} />
                    </button>
                  </th>
                  <th align="left">Affected metrics</th>
                  <th align="right" aria-sort={sortKey === "total_issues" ? (sortDir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" className="inv-sort-btn" onClick={() => toggleSort("total_issues")}>
                      Total <ArrowUpDown size={12} />
                    </button>
                  </th>
                  <th align="right" aria-sort={sortKey === "verified" ? (sortDir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" className="inv-sort-btn" onClick={() => toggleSort("verified")}>
                      Verified <ArrowUpDown size={12} />
                    </button>
                  </th>
                  <th align="right" aria-sort={sortKey === "confirmed" ? (sortDir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" className="inv-sort-btn" onClick={() => toggleSort("confirmed")}>
                      Confirmed <ArrowUpDown size={12} />
                    </button>
                  </th>
                  <th align="right" aria-sort={sortKey === "partial" ? (sortDir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" className="inv-sort-btn" onClick={() => toggleSort("partial")}>
                      Partial <ArrowUpDown size={12} />
                    </button>
                  </th>
                  <th align="right" aria-sort={sortKey === "insufficient" ? (sortDir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" className="inv-sort-btn" onClick={() => toggleSort("insufficient")}>
                      Insufficient <ArrowUpDown size={12} />
                    </button>
                  </th>
                  <th align="right" aria-sort={sortKey === "rejected" ? (sortDir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" className="inv-sort-btn" onClick={() => toggleSort("rejected")}>
                      Rejected <ArrowUpDown size={12} />
                    </button>
                  </th>
                  <th align="right" aria-sort={sortKey === "pending" ? (sortDir === "asc" ? "ascending" : "descending") : "none"}>
                    <button type="button" className="inv-sort-btn" onClick={() => toggleSort("pending")}>
                      Pending <ArrowUpDown size={12} />
                    </button>
                  </th>
                </tr>
              </thead>
              <tbody>
                {loading && companies.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="muted" style={{ padding: "1.25rem 0.5rem" }}>
                      Loading company investigations...
                    </td>
                  </tr>
                ) : pagedCompanies.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="muted" style={{ padding: "1.25rem 0.5rem" }}>
                      No companies match the selected filters.
                    </td>
                  </tr>
                ) : (
                  pagedCompanies.map((c) => {
                    const isSelected = selectedCik === c.cik;
                    const verified = c.verified_count ?? c.recovered_count ?? c.resolved_count;
                    const confirmed = c.confirmed_count ?? 0;
                    const insuff = c.insufficient_evidence_count ?? 0;
                    const rejected = c.rejected_count ?? 0;
                    return (
                      <tr
                        key={c.cik}
                        className={isSelected ? "is-selected" : undefined}
                        aria-selected={isSelected}
                      >
                        <td>
                          <button
                            type="button"
                            className="inv-row-trigger"
                            onClick={(e) => openCompany(c.cik, e.currentTarget)}
                            aria-expanded={isSelected}
                          >
                            <strong>{c.company}</strong>
                            <span className="muted" style={{ fontSize: "0.8rem" }}>
                              {c.industry || "Sector"} {c.sic ? `(${c.sic})` : ""}
                            </span>
                          </button>
                        </td>
                        <td>
                          {(c.affected_metrics || [])
                            .map((m) => METRIC_LABELS[m] || m)
                            .join(", ")}
                        </td>
                        <td align="right">{c.total_issues}</td>
                        <td align="right">{verified}</td>
                        <td align="right">{confirmed}</td>
                        <td align="right">{c.partial_count}</td>
                        <td align="right">{insuff}</td>
                        <td align="right">{rejected}</td>
                        <td align="right">{c.pending_count}</td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          {totalPages > 1 && (
            <div className="inv-pagination" role="navigation" aria-label="Company table pagination">
              <span className="muted" style={{ fontSize: "0.82rem" }}>
                Page {clampedPage} of {totalPages} ({sortedCompanies.length} companies)
              </span>
              <div style={{ display: "flex", gap: "0.4rem" }}>
                <button
                  type="button"
                  className="ghost-btn"
                  disabled={clampedPage <= 1}
                  onClick={() => {
                    const next = Math.max(1, clampedPage - 1);
                    setPage(next);
                    writeUrlParams({ page: next > 1 ? next : null });
                  }}
                >
                  <ChevronLeft size={14} /> Prev
                </button>
                <button
                  type="button"
                  className="ghost-btn"
                  disabled={clampedPage >= totalPages}
                  onClick={() => {
                    const next = Math.min(totalPages, clampedPage + 1);
                    setPage(next);
                    writeUrlParams({ page: next > 1 ? next : null });
                  }}
                >
                  Next <ChevronRight size={14} />
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Closable Master-Detail Side Panel */}
        {selectedCik && (
          <aside
            ref={detailPanelRef}
            onScroll={() => saveScrollPosition(ssDetailScroll(selectedCik), detailPanelRef.current)}
            className="inv-detail-panel"
            role="region"
            aria-label="Company investigation details"
          >
            <div className="inv-detail-header">
              <div>
                <h3 style={{ margin: 0 }}>{detail?.company.company || selectedCik}</h3>
                <span className="muted" style={{ fontSize: "0.82rem" }}>
                  CIK {selectedCik} · {detail?.company.industry || "Sector"}{" "}
                  {detail?.company.sic ? `(SIC ${detail.company.sic})` : ""}
                </span>
              </div>
              <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
                {isAdmin && (
                  <button
                    type="button"
                    className="primary-btn"
                    onClick={() => void triggerCompanyInvestigation(selectedCik)}
                  >
                    Investigate company
                  </button>
                )}
                <button
                  ref={closeBtnRef}
                  type="button"
                  className="ghost-btn"
                  onClick={closeDetail}
                  aria-label="Close company details"
                >
                  <X size={15} /> Close
                </button>
              </div>
            </div>

            <div className="inv-detail-body">
              {detailLoading ? (
                <p className="muted">Loading company metrics and SEC evidence...</p>
              ) : groupedByMetric.length === 0 ? (
                <p className="muted">No exception details found for this company.</p>
              ) : (
                groupedByMetric.map(([metricKey, group]) => (
                  <div key={metricKey} className="inv-metric-group">
                    <h4 className="inv-metric-heading">{METRIC_LABELS[metricKey] || metricKey}</h4>

                    {group.exceptions.map((ex) => {
                      const corrected = toNum(ex.verified_value_usd_m);
                      const original = toNum(ex.original_value_usd_m);
                      const statusKey = resolveGranularStatus(ex);
                      const badge = GRANULAR_STATUS_META[statusKey];
                      const trace = (ex.calculation_trace || {}) as Record<string, unknown>;
                      const arithmetic =
                        typeof trace.calculation_breakdown === "string"
                          ? trace.calculation_breakdown
                          : typeof trace.formula === "string"
                            ? trace.formula
                            : null;

                      return (
                        <article
                          key={ex.id}
                          id={`inv-ex-${ex.id}`}
                          className={`inv-finding-card ${selectedExceptionId === Number(ex.id) ? "is-selected" : ""}`}
                          style={
                            selectedExceptionId === Number(ex.id)
                              ? { borderColor: "var(--accent, #2563eb)", boxShadow: "0 0 0 2px rgba(37,99,235,0.16)" }
                              : undefined
                          }
                        >
                          <div className="inv-finding-top">
                            <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", flexWrap: "wrap" }}>
                              <button
                                type="button"
                                className="ghost-btn"
                                style={{ padding: "0.15rem 0.45rem", fontWeight: 700 }}
                                aria-pressed={selectedExceptionId === Number(ex.id)}
                                onClick={() => selectInvestigation(Number(ex.id))}
                                title="Select / link this investigation"
                              >
                                FY{ex.fiscal_year ?? ex.period_end.slice(0, 4)} Q{ex.fiscal_quarter ?? "?"}
                              </button>
                              <span className="muted" style={{ fontSize: "0.82rem" }}>
                                {ex.period_end}
                              </span>
                              <span
                                className="inv-badge"
                                style={{
                                  background: badge.bg,
                                  color: badge.fg,
                                  borderColor: badge.border,
                                }}
                              >
                                {badge.label}
                              </span>
                            </div>
                            <a
                              href={ex.filing_url}
                              target="_blank"
                              rel="noreferrer"
                              className="ghost-btn"
                            >
                              SEC Filing <ExternalLink size={13} />
                            </a>
                          </div>

                          <div className="inv-values-grid">
                            <div>
                              <span className="muted">Original</span>
                              <strong>{money(original)}</strong>
                            </div>
                            <div>
                              <span className="muted">Verified</span>
                              <strong>{money(corrected)}</strong>
                            </div>
                          </div>

                          <p className="inv-reasoning">{formatReadableExplanation(ex)}</p>
                          {arithmetic && (
                            <div className="inv-arithmetic">
                              <span className="muted">Arithmetic:</span> <code>{arithmetic}</code>
                            </div>
                          )}

                          {ex.partial_resolution && (
                            <div className="inv-partial-box">
                              <div style={{ fontWeight: 600 }}>
                                Partial finding (excluded from official metrics):{" "}
                                {money(toNum(ex.partial_resolution.alternative_value_usd_m))}
                              </div>
                              <div style={{ fontSize: "0.86rem", marginTop: "0.25rem" }}>
                                {ex.partial_resolution.calculation}
                              </div>
                              <div className="muted" style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>
                                Limitations: {ex.partial_resolution.uncertainty}
                              </div>
                            </div>
                          )}

                          {/* Clickable SEC Evidence Links */}
                          {(ex.evidence.length > 0 || (ex.partial_resolution?.source_refs?.length ?? 0) > 0) && (
                            <div className="inv-evidence-links">
                              <span className="muted" style={{ fontSize: "0.8rem" }}>
                                SEC evidence:
                              </span>
                              {ex.evidence.slice(0, 4).map((ev) => (
                                <a
                                  key={ev.id}
                                  href={buildSecEvidenceUrl(ex.filing_url, ev.source_ref)}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="inv-evidence-chip"
                                  title={ev.source_ref}
                                >
                                  {ev.concept} <ExternalLink size={11} />
                                </a>
                              ))}
                              {(ex.partial_resolution?.source_refs || []).slice(0, 3).map((ref, idx) => (
                                <a
                                  key={`${ex.id}-ref-${idx}`}
                                  href={buildSecEvidenceUrl(ex.filing_url, ref)}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="inv-evidence-chip"
                                >
                                  {ref.split(":").slice(-1)[0] || "SEC source"} <ExternalLink size={11} />
                                </a>
                              ))}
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

                          {/* Anonymous AI-Assisted Discussion */}
                          <div className="inv-dispute-section">
                            <button
                              type="button"
                              className="ghost-btn inv-dispute-btn"
                              onClick={() => {
                                const exId = Number(ex.id);
                                const next = disputeOpenFor === exId ? null : exId;
                                setDisputeOpenFor(next);
                                if (next !== null) {
                                  setSelectedExceptionId(exId);
                                  writeUrlParams({ inv: exId });
                                }
                              }}
                            >
                              <MessageSquareWarning size={14} />
                              {disputeOpenFor === Number(ex.id) ? "Cancel" : "Discuss / challenge"}
                            </button>

                            <p className="muted" style={{ fontSize: "0.78rem", margin: "0.35rem 0 0" }}>
                              Visitor comments and AI verification responses are processed once daily.
                            </p>

                            {disputeOpenFor === Number(ex.id) && (
                              <div className="inv-dispute-form">
                                <textarea
                                  rows={2}
                                  placeholder="Ask a question or challenge this finding against SEC disclosures..."
                                  value={disputeReason}
                                  onChange={(e) => setDisputeReason(e.target.value)}
                                  aria-label="Financial discussion comment"
                                />
                                <input
                                  type="text"
                                  placeholder="Optional SEC evidence references (comma-separated)..."
                                  value={disputeEvidence}
                                  onChange={(e) => setDisputeEvidence(e.target.value)}
                                  aria-label="Optional supporting SEC evidence references"
                                />
                                <button
                                  type="button"
                                  className="primary-btn"
                                  onClick={() => void submitDispute(Number(ex.id), ex.resolution_id ? Number(ex.resolution_id) : null, null)}
                                >
                                  Post comment
                                </button>
                              </div>
                            )}

                            {ex.disputes.length > 0 && (
                              <div className="inv-dispute-thread">
                                {ex.disputes.map((d) => {
                                  const isAi = d.author_email === "ai-verifier@filingsignal";
                                  return (
                                    <div key={d.id} style={{ marginBottom: "0.45rem", fontSize: "0.86rem" }}>
                                      <strong>{isAi ? "AI Verification Assistant" : "Visitor"}</strong>{" "}
                                      <span className="muted">({d.status})</span>: {d.reason}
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
                                            onClick={() => void submitDispute(Number(ex.id), ex.resolution_id ? Number(ex.resolution_id) : null, Number(d.id))}
                                          >
                                            Reply
                                          </button>
                                        </div>
                                      )}
                                    </div>
                                  );
                                })}
                              </div>
                            )}
                          </div>

                          <details
                            className="inv-tech-details"
                            open={Boolean(expandedTechIds[ex.id])}
                            onToggle={(e) => {
                              const isOpen = (e.currentTarget as HTMLDetailsElement).open;
                              setExpandedTechIds((prev) => {
                                if (Boolean(prev[ex.id]) === isOpen) return prev;
                                return { ...prev, [ex.id]: isOpen };
                              });
                            }}
                          >
                            <summary className="muted">
                              Advanced technical details (IDs, rule version, job logs &amp; audit history)
                            </summary>
                            <div className="muted inv-tech-body">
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
                                <pre>{JSON.stringify(ex.calculation_trace, null, 2)}</pre>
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
                        </article>
                      );
                    })}

                    {group.recovery.map((rec) => (
                      <div key={`${rec.accession}-${rec.metric}`} className="inv-recovery-card">
                        <div className="inv-finding-top">
                          <div>
                            <strong>
                              FY{rec.fiscal_year ?? rec.period_end.slice(0, 4)} Q{rec.fiscal_quarter ?? "?"}
                            </strong>{" "}
                            <span className="muted">({rec.period_end}) · Queued for review</span>
                          </div>
                          <a href={rec.filing_url} target="_blank" rel="noreferrer" className="ghost-btn">
                            SEC Filing <ExternalLink size={13} />
                          </a>
                        </div>
                        <p className="muted" style={{ marginTop: "0.35rem", marginBottom: 0, fontSize: "0.86rem" }}>
                          {rec.review}
                        </p>
                      </div>
                    ))}
                  </div>
                ))
              )}
            </div>
          </aside>
        )}
      </div>
    </section>
  );
}
