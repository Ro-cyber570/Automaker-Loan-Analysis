"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ScreeningRulesEditor } from "../components/screening-rules-editor";
import {
  Bar,
  BarChart,
  Brush,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  Activity,
  ArrowDownToLine,
  ChartColumn,
  Bookmark,
  Building2,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleHelp,
  Clock3,
  ExternalLink,
  FileCheck2,
  FileText,
  Layers3,
  LayoutDashboard,
  ListFilter,
  LoaderCircle,
  Menu,
  Moon,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  SlidersHorizontal,
  Sun,
  TriangleAlert,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  AuditItem,
  buildDashboardReportHtml,
  buildReviewMemoMarkdown,
  companies,
  companyRangeSummary,
  csvText,
  dashboardMetrics,
  dashboardMetricValue,
  dashboardMetricBasis,
  DashboardMetric,
  Dataset,
  effectiveLiquidity,
  endsBeforeLatestQuarter,
  featuredPeers,
  coverageUpperFence,
  reportingCoverage,
  rankedPeerRows,
  industryName,
  largestMetricBasis,
  liquidityChanges,
  money,
  normalizeRows,
  ratio,
  quarterReviewChanges,
  Row,
  Rules,
  screeningRuleLabels,
  shortName,
  signals,
} from "../lib/financials";
import { StressPanel } from "../components/stress-panel";
import { InvestigationsPanel } from "../components/investigations-panel";
import {
  readSessionJson,
  readUrlParams,
  restoreScrollPosition,
  saveScrollPosition,
  writeSessionJson,
  writeUrlParams,
} from "../lib/ui-state";
const colors = [
  "var(--chart-primary)",
  "var(--chart-secondary)",
  "#ad4d5e",
  "#a87126",
  "#54a7a5",
  "#df8791",
  "#83966a",
  "#8077bc",
  "#3b9ab2",
  "#e07a5f",
  "#4f772d",
  "#c97b84",
  "#5c677d",
  "#bc6c25",
  "#2a9d8f",
  "#7b6d8d",
  "#8c5e58",
  "#3d5a80",
  "#6b705c",
  "#9a6d38",
];
const reviewMetricLabels: Record<string, string> = {
  cash_usd_m: "Cash and cash equivalents",
  current_debt_usd_m: "Current debt",
  ocf_ytd_usd_m: "Operating cash flow",
  capex_ytd_usd_m: "Capital spending",
};
const reviewMetricChecks: Record<string, string> = {
  cash_usd_m: "Check the consolidated balance sheet for cash and cash equivalents and verify how restricted cash and time deposits are presented.",
  current_debt_usd_m: "Check the debt note for short-term borrowings and maturities due within one year. Reconcile any components to the consolidated balance sheet.",
  ocf_ytd_usd_m: "Check net cash from operating activities on the consolidated cash flow statement. Match the fiscal year-to-date period and scope.",
  capex_ytd_usd_m: "Check the investing section for purchases of property, plant and equipment. Verify the fiscal year-to-date period and whether the line combines other investments.",
};
type View = "overview" | "companies" | "quality" | "investigations" | "sources";
type CompanyScope = "peers" | "all" | "watchlist";
const emptyRows: Row[] = [];
const localRecheck = process.env.NODE_ENV !== "production";
const titles = {
  overview: "Company financial monitor",
  companies: "Company review",
  quality: "Data quality",
  investigations: "Investigation Center",
  sources: "Filing register",
};
const subtitles = {
  overview:
    "Compare liquidity across issuers and trace quarterly changes to their SEC filings.",
  companies: "Explore companies available in your selected dataset.",
  quality:
    "Inspect missing mappings separately from financial screening signals.",
  investigations:
    "Review exception investigations, SEC evidence provenance, and human approval status.",
  sources: "Open the SEC filing behind each company-quarter.",
};
export default function Home() {
  const [darkTheme, setDarkTheme] = useState(false);
  const currentYear = new Date().getUTCFullYear();
  useEffect(() => {
    const preference = localStorage.getItem("creditscope-theme");
    const dark = preference ? preference === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
    setDarkTheme(dark);
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }, []);

  function toggleTheme() {
    const theme = darkTheme ? "light" : "dark";
    setDarkTheme(!darkTheme);
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("creditscope-theme", theme);
  }

  const [data, setData] = useState<Dataset | null>(null),
    [directoryItems, setDirectoryItems] = useState<Array<{
      cik: string;
      ticker: string;
      company: string;
      sic: string;
      industry: string;
      gics_sector?: string;
      sector_profile?: string;
      latest_period_end: string;
      latest_fiscal_year: number;
      latest_fiscal_quarter: number;
      quarter_count: number;
      review_count: number;
      is_ranked_peer: boolean;
      min_year?: number;
      max_year?: number;
    }>>([]),
    [directorySummary, setDirectorySummary] = useState<{
      total_companies: number;
      total_rows: number;
      total_review_rows: number;
      min_year: number | null;
      max_year: number | null;
      industries: Array<{ sic: string; industry: string; count: number }>;
    } | null>(null),
    [directoryLoaded, setDirectoryLoaded] = useState(false),
    [error, setError] = useState(""),
    [loading, setLoading] = useState(true),
    [view, setView] = useState<View>("overview"),
    [pageHydrated, setPageHydrated] = useState(false);
  const pendingFocusRef = useRef<string | null>(null);
  const skipYearResetRef = useRef(true);
  const prevScopeSigRef = useRef<string>("");
  const pageScrollRestoredForRef = useRef<string | null>(null);
  const [selected, setSelected] = useState<string[]>([]),
    [startYear, setStart] = useState<number | null>(null),
    [endYear, setEnd] = useState<number | null>(null),
    [industrySics, setIndustrySics] = useState<string[] | null>(null),
    [industryPicker, setIndustryPicker] = useState(false),
    [search, setSearch] = useState("");
  const [picker, setPicker] = useState(false),
    [showMoreFilters, setShowMoreFilters] = useState(false),
    [companyPage, setCompanyPage] = useState(0),
    [settings, setSettings] = useState(false),
    [info, setInfo] = useState(false),
    [mobile, setMobile] = useState(false),
    [focused, setFocused] = useState<Row | null>(null),
    [stripCaptive, setStripCaptive] = useState(false),
    [ingestOpen, setIngestOpen] = useState(false),
    [ingestTab, setIngestTab] = useState<"company" | "sector">("company"),
    [tickerQuery, setTickerQuery] = useState(""),
    [tickerMatches, setTickerMatches] = useState<
      Array<{ cik: string; ticker: string; title: string; sic?: string }>
    >([]),
    [chosenCik, setChosenCik] = useState(""),
    [chosenLabel, setChosenLabel] = useState(""),
    [cikAvailability, setCikAvailability] = useState<{
      loading: boolean;
      has_periodic_filings?: boolean;
      earliest_report_year?: number | null;
      latest_report_year?: number | null;
      notice?: string;
    } | null>(null),
    [selectedSectors, setSelectedSectors] = useState<string[]>([]),
    [sectorQuery, setSectorQuery] = useState(""),
    [secSectors, setSecSectors] = useState<
      Array<{ sic: string; office: string; title: string }>
    >([]),
    [secSectorsLoading, setSecSectorsLoading] = useState(false),
    [ingestStart, setIngestStart] = useState(Math.max(2009, currentYear - 4)),
    [ingestEnd, setIngestEnd] = useState(currentYear),
    [ingestTopN, setIngestTopN] = useState(5),
    [ingestSubmitting, setIngestSubmitting] = useState(false),
    [ingestRecheck, setIngestRecheck] = useState(false),
    [ingestError, setIngestError] = useState(""),
    [ingestNotice, setIngestNotice] = useState(""),
    [historyOpen, setHistoryOpen] = useState(false),
    [historyLoading, setHistoryLoading] = useState(false),
    [actionsStatus, setActionsStatus] = useState<{
      status: string;
      description: string;
    } | null>(null),
    [workflowHistory, setWorkflowHistory] = useState<
      Array<{
        request_id: string;
        workflow: string;
        kind: "company" | "sector";
        label: string;
        params: Record<string, string | number>;
        dispatched_at: string;
        status?: string;
        conclusion?: string | null;
        failure_reason?: string;
        updated_at?: string;
        source?: "dashboard" | "github";
      }>
    >([]),
    [activeJob, setActiveJob] = useState<{
      request_id: string;
      label: string;
      kind?: "company" | "sector";
      params?: Record<string, string | number>;
      status: string;
      conclusion: string | null;
      failure_reason?: string;
    } | null>(null),
    [auditItems, setAuditItems] = useState<AuditItem[]>([]),
    [auditLoading, setAuditLoading] = useState(false),
    [secPickerMatches, setSecPickerMatches] = useState<
      Array<{ cik: string; ticker: string; title: string }>
    >([]),
    [secSearching, setSecSearching] = useState(false);
  const [metric, setMetric] = useState<DashboardMetric>("cash_usd_m"),
    [selectedScope, setCompanyScope] = useState<CompanyScope | null>(null),
    [showAllPeers, setShowAllPeers] = useState(false),
    [yZoom, setYZoom] = useState<number>(1),
    [yPanRatio, setYPanRatio] = useState<number>(0),
    [isPanning, setIsPanning] = useState(false),
    [xRange, setXRange] = useState<[number, number] | null>(null),
    [showTimeBrush, setShowTimeBrush] = useState(false),
    [focusedSeriesId, setFocusedSeries] = useState<string | null>(null),
    [railTooltip, setRailTooltip] = useState<{ label: string; top: number } | null>(null),
    [rules, setRules] = useState<Rules>({ cashDecline: 20, coverage: 1 }),
    [sort, setSort] = useState("review"),
    [toast, setToast] = useState("");
  useEffect(() => {
    try {
      const stored = JSON.parse(localStorage.getItem("creditscope-screening-rules") ?? "null");
      if (stored && Number.isFinite(stored.cashDecline) && Number.isFinite(stored.coverage)) setRules(stored);
    } catch {
      // Use defaults if browser storage is unavailable or invalid.
    }
  }, []);
  useEffect(() => {
    if (!ingestOpen) {
      setIngestRecheck(false);
    }
  }, [ingestOpen]);
  const pickerRef = useRef<HTMLDivElement>(null);
  const industryPickerRef = useRef<HTMLDivElement>(null);
  const industryTriggerRef = useRef<HTMLButtonElement>(null);
  const panDragRef = useRef<{
    startX: number;
    startY: number;
    startPanRatio: number;
    startXRange: [number, number] | null;
    height: number;
    width: number;
  } | null>(null);
  const fetchParamsRef = useRef<string>("");
  async function loadDirectory() {
    try {
      const response = await fetch("/api/companies", { cache: "no-store" });
      if (!response.ok) return null;
      const payload = await response.json();
      const items = Array.isArray(payload.companies) ? payload.companies : [];
      setDirectoryItems(items);
      if (payload.summary) setDirectorySummary(payload.summary);
      setDirectoryLoaded(true);
      return items;
    } catch {
      return null;
    }
  }
  async function readData(
    requested?: Record<string, string | number>,
    opts?: { ciks?: string[]; sics?: string[]; startYear?: number | null; endYear?: number | null }
  ) {
    setLoading(true);
    setError("");
    try {
      const baseParams = new URLSearchParams();
      baseParams.set("limit", "2000");
      if (opts?.ciks?.length) baseParams.set("ciks", opts.ciks.join(","));
      if (opts?.sics?.length) baseParams.set("sic", opts.sics.join(","));
      if (opts?.startYear) baseParams.set("start_year", String(opts.startYear));
      if (opts?.endYear) baseParams.set("end_year", String(opts.endYear));

      if (opts?.ciks && opts.ciks.length === 0) {
        setData({ source: "live", captured_at: new Date().toISOString(), rows: [] });
        setLoading(false);
        return;
      }

      const allFetchedRows: Row[] = [];
      let offset = 0;
      let lastResult: Dataset & { summary?: unknown; pagination?: { limit: number; has_more: boolean } } = {
        source: "live",
        captured_at: new Date().toISOString(),
        rows: [],
      };
      for (let pageIdx = 0; pageIdx < 20; pageIdx++) {
        const pageParams = new URLSearchParams(baseParams);
        pageParams.set("offset", String(offset));
        const response = await fetch(`/api/financials?${pageParams.toString()}`, { cache: "no-store" });
        const result = await response.json();
        if (!response.ok) throw Error(result.error || "Unable to read data.");
        lastResult = result;
        const pageRows = normalizeRows(result.rows);
        allFetchedRows.push(...pageRows);
        if (!result.pagination?.has_more || pageRows.length === 0) break;
        offset += Number(result.pagination.limit || 2000);
      }

      lastResult.rows = allFetchedRows;
      setData(lastResult);
      if (requested) {
        const loadedYears = lastResult.rows.filter((row: Row) =>
          row.fiscal_year >= Number(requested.start_year) && row.fiscal_year <= Number(requested.end_year)
        ).map((row: Row) => row.fiscal_year);
        if (loadedYears.length) {
          setStart((previous) => previous == null ? null : Math.min(previous, ...loadedYears));
          setEnd((previous) => previous == null ? null : Math.max(previous, ...loadedYears));
          setXRange(null);
        }
      }
      if ((requested?.ciks || requested?.cik) && Number.isInteger(Number(requested.start_year)) && Number.isInteger(Number(requested.end_year))) {
        const summaries = String(requested.ciks || requested.cik).split(",").map((cik) => {
          const company = lastResult.rows.find((row: Row) => row.cik === cik);
          return `${company ? shortName(company.company) : `CIK ${cik}`}: ${companyRangeSummary(lastResult.rows, cik, Number(requested.start_year), Number(requested.end_year))}`;
        });
        setIngestNotice(`Ingestion finished.\n${summaries.join("\n")}\nOnly published filings that the pipeline can extract are loaded; unpublished quarters remain unavailable.`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Unable to read data.");
    } finally {
      setLoading(false);
    }
  }
  async function refreshWorkflowHistory(showSpinner = false) {
    if (showSpinner) setHistoryLoading(true);
    try {
      const res = await fetch("/api/ingest/jobs", { cache: "no-store" });
      if (!res.ok) return;
      const payload = await res.json();
      const runs = Array.isArray(payload.runs) ? payload.runs : [];
      setWorkflowHistory(runs);
      if (payload.actionsStatus) setActionsStatus(payload.actionsStatus);
      if (payload.activeRun) {
        setActiveJob((previous) => previous && !["completed", "unconfirmed", "status_unavailable"].includes(previous.status) ? previous : {
          request_id: payload.activeRun.request_id,
          label: payload.activeRun.label,
          kind: payload.activeRun.kind,
          params: payload.activeRun.params,
          status: payload.activeRun.status || "queued",
          conclusion: payload.activeRun.conclusion ?? null,
          failure_reason: payload.activeRun.failure_reason,
        });
      } else if (
        payload.latestRun &&
        payload.latestRun.status === "completed" &&
        payload.latestRun.conclusion &&
        payload.latestRun.conclusion !== "success"
      ) {
        const ageMs = Date.now() - Date.parse(payload.latestRun.dispatched_at || "");
        let dismissed = "";
        try {
          dismissed = localStorage.getItem("creditscope-dismissed-run") || "";
        } catch {}
        if (
          Number.isFinite(ageMs) &&
          ageMs < 30 * 60 * 1000 &&
          dismissed !== payload.latestRun.request_id
        ) {
          setActiveJob((prev) =>
            prev && prev.status !== "completed"
              ? prev
              : {
                  request_id: payload.latestRun.request_id,
                  label: payload.latestRun.label,
                  kind: payload.latestRun.kind,
                  params: payload.latestRun.params,
                  status: "completed",
                  conclusion: payload.latestRun.conclusion,
                  failure_reason: payload.latestRun.failure_reason,
                }
          );
        }
      }
    } catch {
      // Ignore transient polling errors
    } finally {
      if (showSpinner) setHistoryLoading(false);
    }
  }
  const applyPageUrlState = useCallback((rowsForFocus?: Row[] | null) => {
    const params = readUrlParams();
    const rawView = params.get("view");
    const nextView: View =
      rawView === "overview" ||
      rawView === "companies" ||
      rawView === "quality" ||
      rawView === "investigations" ||
      rawView === "sources"
        ? rawView
        : "overview";
    setView(nextView);

    const rawScope = params.get("d_scope");
    const nextScope: CompanyScope | null =
      rawScope === "peers" || rawScope === "all" || rawScope === "watchlist" ? rawScope : null;
    setCompanyScope(nextScope);

    const rawCiks = params.get("d_ciks");
    if (rawCiks !== null) {
      const parsedCiks = rawCiks.split(",").map((s) => s.trim()).filter(Boolean);
      setSelected(parsedCiks);
    }

    const rawSics = params.get("d_sics");
    setIndustrySics(rawSics !== null ? (rawSics ? rawSics.split(",").map((s) => s.trim()).filter(Boolean) : []) : null);

    const rawStart = params.get("d_start");
    const parsedStart = rawStart && /^\d{4}$/.test(rawStart) ? Number(rawStart) : null;
    const rawEnd = params.get("d_end");
    const parsedEnd = rawEnd && /^\d{4}$/.test(rawEnd) ? Number(rawEnd) : null;
    skipYearResetRef.current = true;
    setStart(parsedStart);
    setEnd(parsedEnd);

    const rawMetric = params.get("d_metric") as DashboardMetric | null;
    const validMetrics = new Set<string>(Object.keys(dashboardMetrics));
    setMetric(rawMetric && validMetrics.has(rawMetric) ? rawMetric : "cash_usd_m");

    setStripCaptive(params.get("d_captive") === "1");

    const rawSort = params.get("d_sort");
    setSort(rawSort === "review" || rawSort === "name" || rawSort === "revenue" ? rawSort : "review");

    setSearch(params.get("d_search") || "");

    const rawFocus = params.get("d_focus");
    pendingFocusRef.current = rawFocus;
    if (!rawFocus) {
      setFocused(null);
    } else if (rowsForFocus && rowsForFocus.length > 0) {
      const match = rowsForFocus.find((r) => `${r.cik}:${r.accession}` === rawFocus) || null;
      setFocused(match);
      if (!match) {
        pendingFocusRef.current = null;
        writeUrlParams({ d_focus: null }, { replace: true });
      }
    }
  }, []);

  useEffect(() => {
    refreshWorkflowHistory();
    let hasSavedWatchlist = false;
    try {
      const saved = JSON.parse(
        localStorage.getItem("creditscope-watchlist") || "null"
      );
      if (Array.isArray(saved) && saved.every((x) => typeof x === "string") && saved.length > 0) {
        setSelected(saved);
        hasSavedWatchlist = true;
      }
    } catch {}
    setShowTimeBrush(readSessionJson<boolean>("fs:page:time-brush", false));
    setShowAllPeers(readSessionJson<boolean>("fs:page:all-peers", false));
    applyPageUrlState();
    const urlParams = readUrlParams();
    const hasUrlCiks = urlParams.get("d_ciks") !== null;
    const hasUrlScope = urlParams.get("d_scope") !== null;
    loadDirectory().then((items) => {
      if (!items) {
        setDirectoryLoaded(true);
        readData();
        return;
      }
      if (!hasUrlCiks && !hasSavedWatchlist && items.length > 0) {
        const preferredTickers = ["AAPL", "MSFT", "XOM", "JPM", "AMZN"];
        const chosen: string[] = [];
        for (const t of preferredTickers) {
          const hit = items.find((item: { ticker?: string; cik: string }) => item.ticker?.toUpperCase() === t);
          if (hit && !chosen.includes(hit.cik)) chosen.push(hit.cik);
        }
        for (const item of items) {
          if (chosen.length >= 5) break;
          if (item.is_ranked_peer && !chosen.includes(item.cik)) chosen.push(item.cik);
        }
        for (const item of items) {
          if (chosen.length >= 5) break;
          if (!chosen.includes(item.cik)) chosen.push(item.cik);
        }
        setSelected(chosen);
        if (!hasUrlScope) setCompanyScope("watchlist");
      } else if (!hasUrlScope && hasSavedWatchlist) {
        setCompanyScope("watchlist");
      }
    });
    setPageHydrated(true);
  }, [applyPageUrlState]);

  useEffect(() => {
    const onPopState = () => {
      pageScrollRestoredForRef.current = null;
      applyPageUrlState(data?.rows);
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, [applyPageUrlState, data]);
  useEffect(() => {
    const close = (e: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node))
        setPicker(false);
      if (industryPickerRef.current && !industryPickerRef.current.contains(e.target as Node))
        setIndustryPicker(false);
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (industryPickerRef.current?.contains(document.activeElement)) industryTriggerRef.current?.focus();
        setIndustryPicker(false);
        setPicker(false);
        setSettings(false);
        setInfo(false);
        setFocused(null);
        setIngestOpen(false);
        setHistoryOpen(false);
        setMobile(false);
      }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", escape);
    };
  }, []);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(""), 3500);
    return () => clearTimeout(timer);
  }, [toast]);
  useEffect(() => {
    if (!focused) {
      setAuditItems([]);
      return;
    }
    let cancelled = false;
    setAuditItems([]);
    setAuditLoading(true);
    fetch(`/api/audit/${encodeURIComponent(focused.accession)}`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : { items: [] }))
      .then((payload) => {
        if (!cancelled) {
          setAuditItems(Array.isArray(payload.items)
            ? payload.items.filter((item: AuditItem) =>
                item.cik === focused.cik && item.period_end === focused.period_end
              )
            : []);
        }
      })
      .catch(() => {
        if (!cancelled) setAuditItems([]);
      })
      .finally(() => {
        if (!cancelled) setAuditLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [focused]);
  useEffect(() => {
    const q = search.trim();
    if (!picker || q.length < 1) {
      setSecPickerMatches([]);
      setSecSearching(false);
      return;
    }
    setSecSearching(true);
    const timer = setTimeout(() => {
      fetch(`/api/tickers/search?q=${encodeURIComponent(q)}`, { cache: "no-store" })
        .then((res) => (res.ok ? res.json() : { items: [] }))
        .then((payload) => setSecPickerMatches(payload.items || []))
        .catch(() => setSecPickerMatches([]))
        .finally(() => setSecSearching(false));
    }, 200);
    return () => clearTimeout(timer);
  }, [search, picker]);
  useEffect(() => {
    if (!ingestOpen || ingestTab !== "sector") return;
    const controller = new AbortController();
    setSecSectorsLoading(true);
    fetch("/api/sectors", { cache: "no-store", signal: controller.signal })
      .then((res) => (res.ok ? res.json() : { items: [] }))
      .then((payload) => setSecSectors(Array.isArray(payload.items) ? payload.items : []))
      .catch(() => { if (!controller.signal.aborted) setSecSectors([]); })
      .finally(() => { if (!controller.signal.aborted) setSecSectorsLoading(false); });
    return () => controller.abort();
  }, [ingestOpen, ingestTab]);
  useEffect(() => {
    const q = tickerQuery.trim();
    if (!ingestOpen || ingestTab !== "company" || q.length < 1) {
      setTickerMatches([]);
      return;
    }
    const timer = setTimeout(() => {
      fetch(`/api/tickers/search?q=${encodeURIComponent(q)}`, { cache: "no-store" })
        .then((res) => (res.ok ? res.json() : { items: [] }))
        .then((payload) => setTickerMatches(payload.items || []))
        .catch(() => setTickerMatches([]));
    }, 220);
    return () => clearTimeout(timer);
  }, [tickerQuery, ingestOpen, ingestTab]);
  useEffect(() => {
    const clean = chosenCik.trim();
    if (!ingestOpen || ingestTab !== "company" || !/^\d{1,10}$/.test(clean)) {
      setCikAvailability(null);
      return;
    }
    let cancelled = false;
    setCikAvailability({ loading: true });
    const timer = setTimeout(() => {
      fetch(`/api/tickers/search?cik=${encodeURIComponent(clean)}`, { cache: "no-store" })
        .then((res) => (res.ok ? res.json() : null))
        .then((payload) => {
          if (cancelled || !payload) return;
          setCikAvailability({
            loading: false,
            has_periodic_filings: payload.has_periodic_filings,
            earliest_report_year: payload.earliest_report_year ?? null,
            latest_report_year: payload.latest_report_year ?? null,
            notice: payload.notice || "",
          });
          if (
            !ingestRecheck &&
            typeof payload.earliest_report_year === "number" &&
            payload.earliest_report_year > ingestStart
          ) {
            const clampedEnd =
              typeof payload.latest_report_year === "number"
                ? Math.max(payload.earliest_report_year, Math.min(currentYear, payload.latest_report_year))
                : Math.max(payload.earliest_report_year, ingestEnd);
            setIngestStart(payload.earliest_report_year);
            if (clampedEnd > ingestEnd) setIngestEnd(clampedEnd);
          }
        })
        .catch(() => {
          if (!cancelled) setCikAvailability(null);
        });
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [chosenCik, ingestOpen, ingestTab]);
  useEffect(() => {
    if (!activeJob || ["completed", "unconfirmed", "status_unavailable"].includes(activeJob.status)) return;
    const timer = setInterval(async () => {
      try {
        if (activeJob.request_id.startsWith("github-")) {
          const res = await fetch("/api/ingest/jobs", { cache: "no-store" });
          if (!res.ok) return;
          const payload = await res.json();
          const runs = Array.isArray(payload.runs) ? payload.runs : [];
          setWorkflowHistory(runs);
          const match = runs.find(
            (r: { request_id: string }) => r.request_id === activeJob.request_id
          );
          if (match) {
            setActiveJob((prev) =>
              prev
                ? {
                    ...prev,
                    status: match.status || prev.status,
                    conclusion: match.conclusion ?? null,
                    failure_reason: match.failure_reason,
                  }
                : null
            );
            if (match.status === "completed") {
              if (match.conclusion === "success") {
                setToast(`${activeJob.label} completed. Refreshing dataset.`);
                readData(activeJob.params);
              } else {
                setToast(
                  `${activeJob.label} failed (${(match.conclusion || "error").replace("_", " ")}).`
                );
              }
            }
          }
          return;
        }
        const res = await fetch(
          `/api/ingest/jobs/${encodeURIComponent(activeJob.request_id)}`,
          { cache: "no-store" }
        );
        if (!res.ok) return;
        const job = await res.json();
        setActiveJob((prev) => (prev ? { ...prev, ...job } : null));
        if (job.status === "completed") {
          refreshWorkflowHistory();
          if (job.conclusion === "success") {
            setToast(`${activeJob.label} completed. Refreshing dataset.`);
            readData(activeJob.params);
          } else {
            setToast(
              `${activeJob.label} failed (${(job.conclusion || "error").replace("_", " ")}).`
            );
          }
        }
      } catch {}
    }, 6000);
    return () => clearInterval(timer);
  }, [activeJob]);
  const all = data?.rows ?? emptyRows;
  const directory = useMemo(() => {
    if (directoryItems.length > 0) return directoryItems;
    return companies(all).map((r) => ({
      cik: r.cik,
      ticker: "",
      company: r.company,
      sic: r.sic,
      industry: r.industry || "",
      latest_period_end: r.period_end,
      latest_fiscal_year: r.fiscal_year,
      latest_fiscal_quarter: r.fiscal_quarter,
      quarter_count: 1,
      review_count: r.data_status === "review" ? 1 : 0,
      is_ranked_peer: Boolean(r.is_selected),
    }));
  }, [directoryItems, all]);
  const hasRankedPeers = useMemo(
    () => (directoryItems.length > 0 ? directoryItems.some((d) => d.is_ranked_peer) : rankedPeerRows(all).length > 0),
    [directoryItems, all]
  );
  const peerRows = useMemo(() => new Set(rankedPeerRows(all)), [all]);
  const companyScope = selectedScope ?? (selected.length > 0 ? "watchlist" : hasRankedPeers ? "peers" : "all");
  const secSectorMap = useMemo(
    () => Object.fromEntries(secSectors.map((s) => [s.sic, s.title])),
    [secSectors]
  );
  const filteredSecSectors = useMemo(() => {
    const q = sectorQuery.trim().toLowerCase();
    if (!q) return secSectors.slice(0, 40);
    return secSectors
      .filter(
        (s) =>
          s.title.toLowerCase().includes(q) ||
          s.office.toLowerCase().includes(q) ||
          s.sic.includes(q)
      )
      .slice(0, 40);
  }, [secSectors, sectorQuery]);
  const secMatchedCiks = useMemo(() => new Set(secPickerMatches.map((m) => m.cik)), [secPickerMatches]);
  const filteredDirectory = useMemo(() => {
    const q = search.trim().toLowerCase();
    return directory
      .filter((r) => {
        if (industrySics !== null && !industrySics.includes(r.sic)) return false;
        if (!q) return true;
        return (
          `${r.ticker} ${r.company} ${r.cik} ${industryName(r.sic, r.industry, secSectorMap)}`
            .toLowerCase()
            .includes(q) || secMatchedCiks.has(r.cik)
        );
      })
      .sort((a, b) => {
        const aSel = selected.includes(a.cik) ? 0 : 1;
        const bSel = selected.includes(b.cik) ? 0 : 1;
        if (aSel !== bSel) return aSel - bSel;
        return a.company.localeCompare(b.company);
      });
  }, [directory, industrySics, search, secSectorMap, secMatchedCiks, selected]);
  const explorerDirectory = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = directory.filter((r) => {
      if (industrySics !== null && !industrySics.includes(r.sic)) return false;
      if (companyScope === "watchlist" && !selected.includes(r.cik)) return false;
      if (companyScope === "peers" && !r.is_ranked_peer) return false;
      if (!q) return true;
      return `${r.ticker} ${r.company} ${r.cik} ${industryName(r.sic, r.industry, secSectorMap)}`
        .toLowerCase()
        .includes(q);
    });
    if (sort === "name") return [...list].sort((a, b) => a.company.localeCompare(b.company));
    if (sort === "review") return [...list].sort((a, b) => b.review_count - a.review_count || a.company.localeCompare(b.company));
    return list;
  }, [directory, industrySics, companyScope, selected, search, secSectorMap, sort]);
  const explorerPageSize = 50;
  const explorerTotalPages = Math.max(1, Math.ceil(explorerDirectory.length / explorerPageSize));
  const safeCompanyPage = Math.min(companyPage, explorerTotalPages - 1);
  const explorerPageCiks = useMemo(
    () => explorerDirectory.slice(safeCompanyPage * explorerPageSize, (safeCompanyPage + 1) * explorerPageSize).map((d) => d.cik),
    [explorerDirectory, safeCompanyPage]
  );
  useEffect(() => {
    if (!pageHydrated || !directoryLoaded || directoryItems.length === 0) return;
    let spec: { ciks?: string[]; sics?: string[]; startYear?: number | null; endYear?: number | null };
    if (view === "companies") {
      spec = { ciks: explorerPageCiks };
    } else if (companyScope === "watchlist") {
      spec = { ciks: selected, startYear, endYear };
    } else if (companyScope === "peers") {
      const peerCiks = directoryItems
        .filter((d) => d.is_ranked_peer && (industrySics === null || industrySics.includes(d.sic)))
        .map((d) => d.cik);
      spec = { ciks: peerCiks, startYear, endYear };
    } else {
      spec = { sics: industrySics ?? undefined, startYear, endYear };
    }
    const key = JSON.stringify(spec);
    if (fetchParamsRef.current === key) return;
    fetchParamsRef.current = key;
    void readData(undefined, spec);
  }, [pageHydrated, directoryLoaded, directoryItems, view, explorerPageCiks, companyScope, selected, industrySics, startYear, endYear]);
  const selectCompanyRows = useCallback((observations: Row[]) => observations.filter(
    (r) =>
      (companyScope !== "watchlist" || selected.includes(r.cik)) &&
      (companyScope !== "peers" || peerRows.has(r)) &&
      (industrySics === null || industrySics.includes(r.sic))
  ), [companyScope, selected, industrySics, peerRows]);
  const years = useMemo(
    () => [...new Set(selectCompanyRows(all).map((r) => r.fiscal_year))].sort((a, b) => a - b),
    [all, selectCompanyRows]
  );
  useEffect(() => {
    if (!pageHydrated) return;
    const sig = `${companyScope}|${selected.join(",")}|${industrySics === null ? "all" : industrySics.join(",")}`;
    if (skipYearResetRef.current) {
      skipYearResetRef.current = false;
      prevScopeSigRef.current = sig;
      return;
    }
    if (prevScopeSigRef.current !== sig) {
      prevScopeSigRef.current = sig;
      setStart(null);
      setEnd(null);
    }
  }, [pageHydrated, companyScope, selected, industrySics]);

  // Restore focused row & scroll position after data finishes loading
  useEffect(() => {
    if (!pageHydrated || loading || !data) return;
    if (pendingFocusRef.current) {
      const target = pendingFocusRef.current;
      pendingFocusRef.current = null;
      const match = data.rows.find((r) => `${r.cik}:${r.accession}` === target) || null;
      if (match) {
        setFocused(match);
      } else {
        writeUrlParams({ d_focus: null }, { replace: true });
      }
    }
    if (view !== "investigations" && pageScrollRestoredForRef.current !== view) {
      pageScrollRestoredForRef.current = view;
      return restoreScrollPosition(`fs:page:scroll:${view}`);
    }
  }, [pageHydrated, loading, data, view]);

  // Save window scroll per non-investigation view
  useEffect(() => {
    if (!pageHydrated || view === "investigations") return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const onScroll = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => saveScrollPosition(`fs:page:scroll:${view}`), 120);
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      if (timer) clearTimeout(timer);
    };
  }, [pageHydrated, view]);

  // Persist sessionStorage toggles
  useEffect(() => {
    if (!pageHydrated) return;
    writeSessionJson("fs:page:time-brush", showTimeBrush);
  }, [pageHydrated, showTimeBrush]);

  useEffect(() => {
    if (!pageHydrated) return;
    writeSessionJson("fs:page:all-peers", showAllPeers);
  }, [pageHydrated, showAllPeers]);

  // Sync dashboard filter/sort/focus state to URL query parameters
  useEffect(() => {
    if (!pageHydrated) return;
    writeUrlParams(
      {
        d_scope: selectedScope,
        d_ciks: selectedScope === "watchlist" && selected.length ? selected.join(",") : null,
        d_sics: industrySics !== null ? industrySics.join(",") : null,
        d_start: startYear,
        d_end: endYear,
        d_metric: metric !== "cash_usd_m" ? metric : null,
        d_captive: stripCaptive ? "1" : null,
        d_sort: sort !== "review" ? sort : null,
        d_search: search.trim() ? search.trim() : null,
        d_focus: focused ? `${focused.cik}:${focused.accession}` : null,
      },
      { replace: true }
    );
  }, [
    pageHydrated,
    selectedScope,
    selected,
    industrySics,
    startYear,
    endYear,
    metric,
    stripCaptive,
    sort,
    search,
    focused,
  ]);
  const rangeCompanies = useMemo(() => companies(selectCompanyRows(all)), [all, selectCompanyRows]);
  const start = startYear ?? years[0] ?? 0;
  const end = endYear ?? years.at(-1) ?? 0;
  useEffect(() => { setXRange(null); }, [start, end]);
  const coverage = useMemo(() => reportingCoverage(all), [all]);
  const datasetEnd = coverage.last?.period_end;
  const ratioFence = useMemo(() => coverageUpperFence(all, stripCaptive), [all, stripCaptive]);
  const industries = useMemo(() => {
    if (directorySummary?.industries?.length) {
      return directorySummary.industries.map((item) => item.sic);
    }
    return [...new Set(all.map((r) => r.sic))].sort();
  }, [directorySummary, all]);
  const checkedIndustries = industries.filter((sic) => industrySics === null || industrySics.includes(sic));
  const selectRows = useCallback((observations: Row[]) => selectCompanyRows(observations).filter(
    (r) => r.fiscal_year >= start && r.fiscal_year <= end
  ), [selectCompanyRows, start, end]);
  const rows = useMemo(() => selectRows(all), [all, selectRows]);
  const latest = useMemo(() => companies(rows), [rows]);
  const captiveCompanies = companies(rows.filter((row) => effectiveLiquidity(row, true).stripped))
    .map((row) => shortName(row.company));
  const captiveHelp = "Uses verified industrial-only cash and current debt, excluding the financing division, and recalculates cash/current debt. "
    + (captiveCompanies.length ? `Split fields available in this selection: ${captiveCompanies.join(", ")}. ` : "No verified split fields are available in this selection. ")
    + "Availability varies by quarter. Missing industrial fields show as unavailable; companies without split data keep consolidated values. The 12-month simulation uses consolidated inputs.";
  const alerts = latest.flatMap((row) =>
    quarterReviewChanges(row, all, rules, stripCaptive).signals.map((signal) => ({ ...signal, row }))
  ).sort((a, b) => Number(b.isNew) - Number(a.isNew));
  const reviewRows = rows.filter((r) => r.data_status === "review");
  const percent = rows.length
    ? Math.round(((rows.length - reviewRows.length) / rows.length) * 100)
    : 0;
  const scopedCoverage = useMemo(() => reportingCoverage(rows), [rows]);
  const latestDate = scopedCoverage.last?.period_end;
  const chartData = useMemo(() => {
    const periods = new Map<string, Record<string, unknown>>();
    const latestBasis = new Map(latest.map((row) => [row.cik, dashboardMetricBasis(row, metric, stripCaptive)]));
    for (let y = start; y <= end; y++) {
      for (let q = 1; q <= 4; q++) {
        const period = y + " Q" + q;
        periods.set(period, { period });
      }
    }
    for (const r of rows) {
      const key = `${r.fiscal_year} Q${r.fiscal_quarter}`,
        point = periods.get(key) || { period: key };
      const basis = dashboardMetricBasis(r, metric, stripCaptive);
      point[r.cik] = basis && basis === latestBasis.get(r.cik) ? dashboardMetricValue(r, metric, stripCaptive) : null;
      periods.set(key, point);
    }
    return [...periods.values()].sort((a, b) =>
      String(a.period).localeCompare(String(b.period))
    );
  }, [rows, latest, start, end, metric, stripCaptive]);
  const availableChartCompanies = latest.filter((company) =>
    chartData.some((point) => typeof point[company.cik] === "number")
  );
  const featured = useMemo(() => {
    const periods = new Map(chartData.map((point) => [point.period, point]));
    const chartRows = rows.filter((row) =>
      typeof periods.get(`${row.fiscal_year} Q${row.fiscal_quarter}`)?.[row.cik] === "number"
    );
    return featuredPeers(chartRows, metric, stripCaptive);
  }, [rows, chartData, metric, stripCaptive]);
  const focusPeers = companyScope === "peers" && !showAllPeers;
  const chartCompanies = focusPeers ? featured : availableChartCompanies;
  const refreshCompanies = view === "overview" && chartCompanies.length ? chartCompanies : rangeCompanies;
  const missingChartCompanies = latest.length - availableChartCompanies.length;
  const focusedSeries = chartCompanies.some((company) => company.cik === focusedSeriesId) ? focusedSeriesId : null;
  const { yDomain, yTickMax } = useMemo(() => {
    const ciks = focusedSeries
      ? chartCompanies.filter((c) => c.cik === focusedSeries).map((c) => c.cik)
      : chartCompanies.map((c) => c.cik);
    const activeCiks = ciks.length ? ciks : chartCompanies.map((c) => c.cik);
    let maxV = 0;
    let minV = 0;
    let found = false;
    for (const point of chartData) {
      for (const cik of activeCiks) {
        const v = point[cik];
        if (typeof v === "number" && Number.isFinite(v)) {
          if (!found || v > maxV) maxV = v;
          if (!found || v < minV) minV = v;
          found = true;
        }
      }
    }
    if (!found || yZoom <= 1) {
      return {
        yDomain: ["auto", "auto"] as [string | number, string | number],
        yTickMax: maxV,
        yTickMin: minV,
      };
    }
    const baseMin = minV < 0 ? minV : 0;
    const baseMax = maxV > 0 ? maxV : 100;
    const fullSpan = Math.max(1e-6, baseMax - baseMin);
    const visibleSpan = fullSpan / yZoom;
    const maxPan = Math.max(0, fullSpan - visibleSpan);
    const clampedRatio = Math.max(0, Math.min(1, yPanRatio));
    const floor = baseMin + clampedRatio * maxPan;
    const ceiling = floor + visibleSpan;
    return {
      yDomain: [floor, ceiling] as [number, number],
      yTickMax: ceiling,
      yTickMin: floor,
    };
  }, [chartData, chartCompanies, yZoom, yPanRatio, focusedSeries]);
  const isPannable = yZoom > 1 || (xRange != null && chartData.length > 2);
  const startChartPan = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!isPannable || e.button !== 0) return;
    // Do not hijack Brush slider handles at the bottom when Time zoom is active
    const target = e.target as HTMLElement | null;
    if (target?.closest(".recharts-brush")) return;
    const rect = e.currentTarget.getBoundingClientRect();
    panDragRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      startPanRatio: yPanRatio,
      startXRange: xRange,
      height: Math.max(120, rect.height),
      width: Math.max(200, rect.width),
    };
    setIsPanning(true);
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const moveChartPan = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = panDragRef.current;
    if (!drag) return;
    if (yZoom > 1) {
      const deltaY = e.clientY - drag.startY;
      // Dragging down pulls upper values into view; dragging up moves back toward bottom
      const ratioDelta = deltaY / drag.height;
      setYPanRatio(Math.max(0, Math.min(1, drag.startPanRatio + ratioDelta)));
    }
    if (drag.startXRange && chartData.length > 1) {
      const [s0, e0] = drag.startXRange;
      const win = e0 - s0;
      const maxStart = Math.max(0, chartData.length - 1 - win);
      const deltaIdx = Math.round(((drag.startX - e.clientX) / drag.width) * win);
      const nextStart = Math.max(0, Math.min(maxStart, s0 + deltaIdx));
      setXRange([nextStart, nextStart + win]);
    }
  };
  const endChartPan = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!panDragRef.current) return;
    panDragRef.current = null;
    setIsPanning(false);
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {}
  };
  const flowData = useMemo(() => {
    const ocfBasis = largestMetricBasis(rows, "ocf_quarter_usd_m");
    const capexBasis = largestMetricBasis(rows, "capex_quarter_usd_m");
    const grouped = new Map<string, Row[]>();
    for (const r of rows) {
      const key = `${r.fiscal_year} Q${r.fiscal_quarter}`;
      grouped.set(key, [...(grouped.get(key) || []), r]);
    }
    return [...grouped.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([period, group]) => {
        const ocfRows = group.filter((r) => r.ocf_quarter_usd_m != null && r.ocf_basis === ocfBasis);
        const capexRows = group.filter((r) => r.capex_quarter_usd_m != null && r.capex_basis === capexBasis);
        return {
          period,
          totalCount: group.length,
          ocfCount: ocfRows.length,
          capexCount: capexRows.length,
          ocf: ocfRows.length
            ? ocfRows.reduce((n, r) => n + r.ocf_quarter_usd_m!, 0)
            : null,
          capex: capexRows.length
            ? capexRows.reduce((n, r) => n + r.capex_quarter_usd_m!, 0)
            : null,
        };
      });
  }, [rows]);
  const table = [...latest].sort((a, b) =>
    sort === "name"
      ? a.company.localeCompare(b.company)
      : sort === "revenue"
      ? (b.annual_revenue_usd_m || 0) - (a.annual_revenue_usd_m || 0)
      : signals(b, all, rules, stripCaptive).length +
        (b.data_status === "review" ? 1 : 0) -
        (signals(a, all, rules, stripCaptive).length +
          (a.data_status === "review" ? 1 : 0))
  );
  const loadedCiks = new Set(directory.map((r) => r.cik));
  const unloadedSecMatches = secPickerMatches.filter((m) => !loadedCiks.has(m.cik));
  const toggle = (id: string) => {
    setCompanyScope("watchlist");
    setSelected((previous) => {
      const existing = previous,
        next = existing.includes(id)
          ? existing.filter((x) => x !== id)
          : [...existing, id];
      return next;
    });
  };
  const reset = () => {
    setCompanyScope(null);
    setMetric("cash_usd_m");
    setIndustrySics(null);
    setStart(null);
    setEnd(null);
    setShowAllPeers(false);
    setSearch("");
    setSort("review");
    setStripCaptive(false);
    writeUrlParams({
      d_scope: null,
      d_ciks: null,
      d_sics: null,
      d_start: null,
      d_end: null,
      d_metric: null,
      d_captive: null,
      d_sort: null,
      d_search: null,
    });
  };
  const exportData = () => {
    const url = URL.createObjectURL(
        new Blob([csvText(rows)], { type: "text/csv;charset=utf-8" })
      ),
      a = document.createElement("a");
    a.href = url;
    a.download = `filingsignal-${start}-${end}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    setToast(`Exported ${rows.length} company-quarter rows (CSV).`);
  };
  const exportJsonData = () => {
    const payload = JSON.stringify(
      {
        source: data?.source || "live",
        captured_at: data?.captured_at || null,
        fiscal_years: { start, end },
        row_count: rows.length,
        rows,
      },
      null,
      2
    );
    const url = URL.createObjectURL(
        new Blob([payload], { type: "application/json;charset=utf-8" })
      ),
      a = document.createElement("a");
    a.href = url;
    a.download = `filingsignal-${start}-${end}.json`;
    a.click();
    URL.revokeObjectURL(url);
    setToast(`Exported ${rows.length} company-quarter rows (JSON).`);
  };
  const exportHtmlReport = () => {
    const html = buildDashboardReportHtml({
      rows,
      allRows: all,
      latest,
      rules,
      stripCaptive,
      start,
      end,
      source: data?.source || "live",
      sectorMap: secSectorMap,
    });
    const url = URL.createObjectURL(
        new Blob([html], { type: "text/html;charset=utf-8" })
      ),
      a = document.createElement("a");
    a.href = url;
    a.download = `filingsignal-report-${start}-${end}.html`;
    a.click();
    URL.revokeObjectURL(url);
    setToast("Downloaded standalone dashboard report (.html).");
  };
  const exportMemo = (row: Row, format: "md" | "json" | "csv") => {
    const evidence = auditItems.filter((item) => item.accession === row.accession);
    const reviewRecord = {
      observation: row,
      signals: signals(row, all, rules, stripCaptive),
      changes: liquidityChanges(row, all, stripCaptive),
      audit_queue: evidence,
    };
    const content =
      format === "md"
        ? buildReviewMemoMarkdown(row, all, rules, evidence, stripCaptive)
        : format === "csv"
          ? csvText([{ ...row, signals: JSON.stringify(reviewRecord.signals),
            changes: JSON.stringify(reviewRecord.changes), audit_queue: JSON.stringify(evidence) }])
          : JSON.stringify(reviewRecord, null, 2);
    const mime = { md: "text/markdown", json: "application/json", csv: "text/csv" };
    const url = URL.createObjectURL(
        new Blob([content], {
          type: mime[format] + ";charset=utf-8",
        })
      ),
      a = document.createElement("a");
    a.href = url;
    a.download = `filingsignal-${row.cik}-FY${row.fiscal_year}Q${row.fiscal_quarter}.${format}`;
    a.click();
    URL.revokeObjectURL(url);
    setToast(`Exported ${format.toUpperCase()} analyst review record.`);
  };
  async function refreshSelectedYears() {
    setIngestSubmitting(true);
    setIngestNotice("");
    try {
      const ciks = refreshCompanies.map((company) => company.cik);
      const response = await fetch("/api/ingest/company", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ciks, start_year: start, end_year: end, recheck: true }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "Unable to refresh selected companies.");
      setActiveJob({
        request_id: payload.request_id,
        kind: "company",
        params: { ciks: payload.ciks.join(","), start_year: start, end_year: end },
        label: `Refresh ${ciks.length} ${ciks.length === 1 ? "company" : "companies"} (FY ${start}–${end})`,
        status: "queued",
        conclusion: null,
      });
      refreshWorkflowHistory();
      setToast("Refresh queued for the companies in view. Track progress in Pipeline runs.");
    } catch (error) {
      setIngestNotice(error instanceof Error ? error.message : "Unable to refresh selected companies.");
    } finally {
      setIngestSubmitting(false);
    }
  }
  async function submitIngest(e: React.FormEvent) {
    e.preventDefault();
    setIngestError("");
    setIngestSubmitting(true);
    try {
      const isCompany = ingestTab === "company";
      const sectorSummary = selectedSectors
        .map((sic) => secSectorMap[sic] || `SIC ${sic}`)
        .join(", ");
      const res = await fetch(
        isCompany ? "/api/ingest/company" : "/api/ingest/sector",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(
            isCompany
              ? {
                  cik: chosenCik,
                  label: chosenLabel || chosenCik,
                  start_year: ingestStart,
                  end_year: ingestEnd,
                  recheck: ingestRecheck,
                }
              : {
                  industries: selectedSectors.join(","),
                  industry_names: sectorSummary,
                  start_year: ingestStart,
                  end_year: ingestEnd,
                  top_n: ingestTopN,
                }
          ),
        }
      );
      const payload = await res.json();
      if (!res.ok) throw Error(payload.error || "Unable to dispatch ingestion.");
      if (payload.status === "already_available") {
        setIngestOpen(false);
        setToast(payload.message);
        return;
      }
      setActiveJob({
        request_id: payload.request_id,
        kind: isCompany ? "company" : "sector",
        params: isCompany ? { cik: chosenCik.padStart(10, "0"), start_year: ingestStart, end_year: ingestEnd } : {},
        label: isCompany
          ? `Company ingest (${chosenLabel || chosenCik})`
          : `Sector ingest (${payload.industries.map((sic: string) => secSectorMap[sic] || `SIC ${sic}`).join(", ")})`,
        status: "queued",
        conclusion: null,
      });
      refreshWorkflowHistory();
      setIngestNotice("");
      setIngestOpen(false);
      setToast(payload.skipped_industries?.length
        ? `Request queued for missing data. Skipped ${payload.skipped_industries.length} already loaded industries.`
        : "Request queued. Track progress in Pipeline runs.");
    } catch (err) {
      setIngestError(err instanceof Error ? err.message : "Dispatch failed.");
    } finally {
      setIngestSubmitting(false);
    }
  }
  function rerunWorkflowEntry(entry: {
    kind: "company" | "sector";
    label: string;
    params: Record<string, string | number>;
  }) {
    const params = entry.params;
    setIngestTab(entry.kind);
    setIngestStart(Number(params.start_year || Math.max(2009, currentYear - 4)));
    setIngestEnd(Number(params.end_year || currentYear));
    if (entry.kind === "company") {
      setChosenCik(String(params.cik || ""));
      setChosenLabel(String(params.company || entry.label));
      setTickerQuery("");
      setTickerMatches([]);
    } else {
      setSelectedSectors(String(params.industries || "").split(",").filter(Boolean));
      setIngestTopN(Number(params.top_n || 5));
    }
    setIngestRecheck(false);
    setIngestError("");
    setHistoryOpen(false);
    setIngestOpen(true);
  }
  const navigate = (v: View) => {
    pageScrollRestoredForRef.current = null;
    setView(v);
    setMobile(false);
    if (v === "investigations") {
      writeUrlParams({ view: "investigations" });
    } else {
      writeUrlParams({
        view: v === "overview" ? null : v,
        company: null,
        sector: null,
        metric: null,
        status: null,
        period: null,
        sort: null,
        dir: null,
        page: null,
        cik: null,
        inv: null,
      });
    }
  };
  const showTip = (label: string) => (e: React.MouseEvent<HTMLElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    setRailTooltip({ label, top: rect.top + rect.height / 2 });
  };
  const hideTip = () => setRailTooltip(null);
  return (
    <div className="app-shell">
      <aside
        className={"sidebar " + (mobile ? "is-open" : "")}
        onMouseLeave={hideTip}
      >
        <a
          className="brand"
          href="/"
          onMouseEnter={showTip("FilingSignal — Reset view")}
          onMouseLeave={hideTip}
          aria-label="FilingSignal home"
        >
          <span className="brand-mark">
            <Layers3 size={23} />
          </span>
          <span className="brand-text">
            FilingSignal
          </span>
        </a>
        <div
          className="workspace"
          onMouseEnter={showTip("Research workspace · Company financial monitor")}
          onMouseLeave={hideTip}
        >
          <div className="workspace-avatar"><Building2 size={18} aria-hidden="true" /></div>
          <div className="workspace-text">
            <strong>Research workspace</strong>
            <span>Company financial monitor</span>
          </div>
          <ChevronDown size={15} className="workspace-chevron" />
        </div>
        <div className="nav-label">WORKSPACE</div>
        <nav aria-label="Main navigation">
          <button
            className={view === "overview" ? "active" : ""}
            onClick={() => navigate("overview")}
            onMouseEnter={showTip("Overview — Liquidity charts & alerts")}
            onMouseLeave={hideTip}
            aria-label="Overview"
          >
            <LayoutDashboard size={19} />
            <span className="nav-text">Overview</span>
          </button>
          <button
            className={view === "companies" ? "active" : ""}
            onClick={() => navigate("companies")}
            onMouseEnter={showTip(`Companies (${directory.length || 0} loaded)`)}
            onMouseLeave={hideTip}
            aria-label="Companies"
          >
            <Building2 size={19} />
            <span className="nav-text">Companies</span>
            <span className="nav-count">{directory.length || "—"}</span>
          </button>
          <button
            className={view === "quality" ? "active" : ""}
            onClick={() => navigate("quality")}
            onMouseEnter={showTip(
              reviewRows.length > 0
                ? `Data quality (${reviewRows.length} rows under review)`
                : "Data quality — Mapping review"
            )}
            onMouseLeave={hideTip}
            aria-label="Data quality"
          >
            <ShieldCheck size={19} />
            <span className="nav-text">Data quality</span>
            {reviewRows.length > 0 && (
              <span className="nav-count amber">{reviewRows.length}</span>
            )}
          </button>
          <button
            className={view === "investigations" ? "active" : ""}
            onClick={() => navigate("investigations")}
            onMouseEnter={showTip("Investigation Center — Exceptions, SEC evidence & approvals")}
            onMouseLeave={hideTip}
            aria-label="Investigations"
          >
            <FileCheck2 size={19} />
            <span className="nav-text">Investigations</span>
          </button>
          <button
            className={view === "sources" ? "active" : ""}
            onClick={() => navigate("sources")}
            onMouseEnter={showTip("Filing sources — SEC EDGAR register")}
            onMouseLeave={hideTip}
            aria-label="Filing sources"
          >
            <FileText size={19} />
            <span className="nav-text">Filing sources</span>
          </button>
        </nav>
        <div className="nav-label second-label">DATA & REPORTING</div>
        <nav>
          <button
            onClick={() => {
              setHistoryOpen(true);
              refreshWorkflowHistory(true);
            }}
            onMouseEnter={showTip(
              activeJob && activeJob.status !== "completed"
                ? `Pipeline runs (Live: ${activeJob.status.replace("_", " ")})`
                : `Pipeline runs & trigger history (${workflowHistory.length})`
            )}
            onMouseLeave={hideTip}
            aria-label="Pipeline runs"
          >
            <RefreshCw
              size={19}
              className={activeJob && activeJob.status !== "completed" ? "spin" : ""}
            />
            <span className="nav-text">Pipeline runs</span>
            {activeJob && activeJob.status !== "completed" ? (
              <span className="nav-count amber">Live</span>
            ) : workflowHistory.length > 0 ? (
              <span className="nav-count">{workflowHistory.length}</span>
            ) : null}
          </button>
          <button
            onClick={() => setInfo(true)}
            onMouseEnter={showTip("Reports and exports")}
            onMouseLeave={hideTip}
            aria-label="Reports and exports"
          >
            <ChartColumn size={19} />
            <span className="nav-text">Reports and exports</span>
          </button>
        </nav>
        <div className="sidebar-bottom">
          <button
            className="help-button"
            onClick={() => setInfo(true)}
            onMouseEnter={showTip("About this workspace")}
            onMouseLeave={hideTip}
            aria-label="About this workspace"
          >
            <CircleHelp size={18} />
            <span className="nav-text">About this workspace</span>
          </button>
        </div>
      </aside>
      {railTooltip && (
        <div
          className="rail-tooltip"
          style={{ top: railTooltip.top }}
          role="tooltip"
        >
          {railTooltip.label}
        </div>
      )}
      {mobile && (
        <div className="mobile-scrim" onClick={() => setMobile(false)} />
      )}
      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumb">
            <button
              className="mobile-menu"
              onClick={() => setMobile(!mobile)}
              aria-label="Open navigation"
            >
              <Menu size={20} />
            </button>
            <span>Workspace</span>
            <ChevronRight size={14} />
            <strong>
              {
                {
                  overview: "Overview",
                  companies: "Companies",
                  quality: "Data quality",
                  investigations: "Investigations",
                  sources: "Filing sources",
                }[view]
              }
            </strong>
          </div>
          <div className="top-actions">
            <span className="public-data">
              <ShieldCheck size={15} />
              Public SEC filings
            </span>
            <button
              type="button"
              className="icon-button"
              onClick={toggleTheme}
              aria-label="Dark theme"
              aria-pressed={darkTheme}
              title={darkTheme ? "Switch to light theme" : "Switch to dark theme"}
            >
              {darkTheme ? <Sun size={19} /> : <Moon size={19} />}
            </button>
            <button
              className="icon-button"
              onClick={() => setInfo(true)}
              aria-label="Workspace information"
            >
              <CircleHelp size={19} />
            </button>
          </div>
        </header>
        <main>
          <div className="page-heading">
            <div>
              <div className="eyebrow">COMPANY FINANCIAL MONITOR</div>
              <h1 className={view === "overview" ? "sr-only" : undefined}>{titles[view]}</h1>
              <p>{subtitles[view]}</p>
            </div>
          </div>
          {view !== "investigations" && (
            <>
          <section className="filter-bar" aria-label="Dataset filters">
            <label className="select-wrap">
              <span className="sr-only">Company scope</span>
              <select value={companyScope} onChange={(event) => {
                setCompanyScope(event.target.value as CompanyScope);
                setFocusedSeries(null);
                setYZoom(1);
                setYPanRatio(0);
              }}>
                <option value="peers" disabled={!hasRankedPeers}>Ranked sector peers</option>
                <option value="all">All loaded companies</option>
                <option value="watchlist" disabled={!selected.length}>Watchlist{selected.length ? ` (${selected.length} saved)` : ""}</option>
              </select>
              <ChevronDown size={14} />
            </label>
            {view === "overview" && (
              <label className="select-wrap">
                <span className="sr-only">Financial metric</span>
                <select value={metric} onChange={(event) => {
                  setMetric(event.target.value as DashboardMetric);
                  setFocusedSeries(null);
                  setYZoom(1);
                  setYPanRatio(0);
                }}>
                  {Object.entries(dashboardMetrics).map(([key, label]) => (
                    <option key={key} value={key}>{label}</option>
                  ))}
                </select>
                <ChevronDown size={14} />
              </label>
            )}
            <div className="company-picker" ref={pickerRef}>
              <button
                className="company-trigger"
                aria-expanded={picker}
                title="Search the loaded company directory and SEC EDGAR"
                onClick={() => setPicker(!picker)}
              >
                <Search size={18} />
                <span>
                  {companyScope === "watchlist" && selected.length === 1
                    ? shortName(
                        directory.find((r) => r.cik === selected[0])?.company ||
                          "Selected company"
                      )
                    : companyScope === "watchlist" && selected.length
                    ? `${selected.length} companies selected`
                    : "Search & select companies"}
                </span>
                <span className="selection-count">
                  {companyScope === "watchlist"
                    ? `${selected.length} selected · ${directory.length} loaded`
                    : `${latest.length} in view · ${directory.length} loaded`}
                </span>
                <ChevronDown size={16} />
              </button>
              {picker && (
                <div className="picker-popover">
                  <div className="picker-search">
                    <Search size={17} />
                    <input
                      autoFocus
                      placeholder="Search any SEC ticker, company, or CIK…"
                      aria-label="Search companies"
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                    />
                  </div>
                  <div className="picker-meta">
                    <span>
                      {selected.length} selected · {filteredDirectory.length} of {directory.length} loaded companies
                    </span>
                    <button type="button" onClick={() => { setSelected([]); setCompanyScope("watchlist"); }}>
                      Deselect all
                    </button>
                  </div>
                  <div className="picker-list">
                    <div className="picker-section-label">
                      Loaded companies ({filteredDirectory.length})
                    </div>
                    {filteredDirectory.map((c) => (
                      <button key={c.cik} onClick={() => toggle(c.cik)}>
                        <span
                          className={
                            "checkbox " +
                            (selected.includes(c.cik) ? "checked" : "")
                          }
                        >
                          {selected.includes(c.cik) && <Check size={13} />}
                        </span>
                        <span>
                          <strong>{c.ticker ? `${c.ticker} · ` : ""}{shortName(c.company)}</strong>
                          <small>
                            {industryName(c.sic, c.industry, secSectorMap)} · CIK {c.cik} {"\u00b7"} Latest loaded {c.latest_period_end}
                          </small>
                        </span>
                      </button>
                    ))}
                    {search.trim().length > 0 && (
                      <>
                        <div className="picker-section-label">
                          {secSearching
                            ? "Searching SEC EDGAR universe…"
                            : `SEC EDGAR universe (${unloadedSecMatches.length} not yet loaded)`}
                        </div>
                        {unloadedSecMatches.map((m) => (
                          <button
                            key={"sec-" + m.cik + "-" + m.ticker}
                            onClick={() => {
                              setPicker(false);
                              setIngestTab("company");
                              setChosenCik(m.cik);
                              setChosenLabel(
                                m.ticker ? `${m.ticker} — ${m.title}` : m.title
                              );
                              setTickerQuery(m.ticker || m.title);
                              setIngestError("");
                              setIngestOpen(true);
                            }}
                          >
                            <span className="sec-pill">
                              <Plus size={12} />
                            </span>
                            <span>
                              <strong>
                                {m.ticker ? `${m.ticker} · ` : ""}
                                {m.title}
                              </strong>
                              <small>CIK {m.cik} · Add filing history</small>
                            </span>
                          </button>
                        ))}
                      </>
                    )}
                    {!filteredDirectory.length && !unloadedSecMatches.length && !secSearching && (
                      <p className="empty-inline">
                        No matching company found in loaded data or SEC EDGAR.
                      </p>
                    )}
                  </div>
                  <div className="picker-footer">
                    Select loaded companies to filter, or pick any SEC issuer to ingest.
                  </div>
                </div>
              )}
            </div>
            <div className="industry-picker" ref={industryPickerRef}>
              <button type="button" className="company-trigger" ref={industryTriggerRef}
                aria-expanded={industryPicker} aria-controls={industryPicker ? "industry-options" : undefined}
                disabled={!industries.length} onClick={() => setIndustryPicker(!industryPicker)}>
                {industrySics === null || checkedIndustries.length === industries.length
                  ? "All industries"
                  : `${checkedIndustries.length} of ${industries.length} industries`}
                <ChevronDown size={15} />
              </button>
              {industryPicker && (
                <div className="picker-popover industry-popover" id="industry-options" role="group" aria-label="Industries">
                  <div className="picker-meta">
                    <button type="button" onClick={() => setIndustrySics(null)}>Select all</button>
                    <button type="button" onClick={() => setIndustrySics([])}>Clear all</button>
                  </div>
                  <div className="industry-options">
                    {industries.map((sic) => (
                      <label key={sic}>
                        <input type="checkbox" checked={checkedIndustries.includes(sic)} onChange={(event) => {
                          const checked = event.target.checked;
                          setIndustrySics((previous) => {
                            const next = new Set(previous ?? industries);
                            if (checked) next.add(sic);
                            else next.delete(sic);
                            return industries.every((code) => next.has(code)) ? null : [...next];
                          });
                        }} />
                        {industryName(
                          sic,
                          directorySummary?.industries?.find((item) => item.sic === sic)?.industry ??
                            all.find((row) => row.sic === sic)?.industry,
                          secSectorMap
                        )}
                      </label>
                    ))}
                  </div>
                </div>
              )}
            </div>
            <div className="year-range">
              <label>
                <span className="sr-only">First fiscal year</span>
                <input
                  type="number"
                  min={2009}
                  max={currentYear}
                  key={`start-${start}`}
                  defaultValue={start || ""}
                  disabled={!years.length}
                  onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
                  onBlur={(e) => {
                    const y = e.currentTarget.valueAsNumber;
                    if (!Number.isInteger(y) || y < 2009 || y > currentYear) {
                      e.currentTarget.value = String(start);
                      return;
                    }
                    setStart(y);
                    if (y > end) setEnd(y);
                  }}
                  aria-label="First fiscal year"
                />
              </label>
              <span>to</span>
              <label>
                <span className="sr-only">Last fiscal year</span>
                <input
                  type="number"
                  min={2009}
                  max={currentYear}
                  key={`end-${end}`}
                  defaultValue={end || ""}
                  disabled={!years.length}
                  onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
                  onBlur={(e) => {
                    const y = e.currentTarget.valueAsNumber;
                    if (!Number.isInteger(y) || y < 2009 || y > currentYear) {
                      e.currentTarget.value = String(end);
                      return;
                    }
                    setEnd(y);
                    if (y < start) setStart(y);
                  }}
                  aria-label="Last fiscal year"
                />
              </label>
            </div>
            <button
              type="button"
              className={"toggle-pill " + (showMoreFilters ? "active" : "")}
              aria-expanded={showMoreFilters}
              onClick={() => setShowMoreFilters((v) => !v)}
            >
              <SlidersHorizontal size={14} />
              More filters
            </button>
          </section>
          {showMoreFilters && (
            <div className="more-filters-panel" role="region" aria-label="Additional filters and actions">
              <button className="filter-reset" onClick={reset}>
                Reset
              </button>
              {refreshCompanies.length > 0 && (
                <button type="button" className="button button-white" onClick={refreshSelectedYears}
                  disabled={ingestSubmitting}
                  title={`Refresh FY ${start}–${end} for ${refreshCompanies.map((company) => shortName(company.company)).join(", ")}`}>
                  <RefreshCw size={15} /> {ingestSubmitting ? "Queuing refresh…" : "Refresh selected years"}
                </button>
              )}
              <button
                className={"toggle-pill " + (stripCaptive ? "active" : "")}
                aria-pressed={stripCaptive}
                onClick={() => setStripCaptive((v) => !v)}
                title={captiveHelp}
                aria-describedby="captive-finance-help"
              >
                <SlidersHorizontal size={14} />
                Strip captive finance
              </button>
              <span id="captive-finance-help" className="sr-only">{captiveHelp}</span>
              <button
                className="button button-white"
                onClick={() => {
                  setIngestError("");
                  setIngestOpen(true);
                }}
              >
                <Plus size={15} />
                Add company / sector
              </button>
              <button
                className="button button-green save-button"
                disabled={!data}
                onClick={() => {
                  localStorage.setItem(
                    "creditscope-watchlist",
                    JSON.stringify(selected)
                  );
                  setToast("Company selection saved in this browser.");
                }}
              >
                <Bookmark size={16} />
                Save selection
              </button>
            </div>
          )}
          {ingestNotice && <p className="section-callout" role="status" style={{ whiteSpace: "pre-line" }}>{ingestNotice}</p>}
          <div className="context-line">
            <span>
              {scopedCoverage.first && latestDate && `Periods in view ${scopedCoverage.first.period_end} to ${latestDate} \u00b7 `}
              USD millions unless stated otherwise
            </span>
          </div>
            </>
          )}
          {activeJob && (
            <div
              className={
                "job-banner " +
                (activeJob.status === "completed"
                  ? activeJob.conclusion === "success"
                    ? "is-success"
                    : "is-error"
                  : "")
              }
              role="status"
            >
              <div className="job-banner-left">
                {["unconfirmed", "status_unavailable"].includes(activeJob.status) ? (
                  <TriangleAlert size={16} />
                ) : activeJob.status !== "completed" ? (
                  <LoaderCircle className="spin" size={16} />
                ) : activeJob.conclusion === "success" ? (
                  <CircleCheck size={16} color="var(--text-green, #1c5b4a)" />
                ) : (
                  <TriangleAlert size={16} color="var(--text-red, #9e2a2b)" />
                )}
                <span>
                  <strong>{activeJob.label}</strong> ·{" "}
                  {activeJob.status.replaceAll("_", " ")}
                  {activeJob.conclusion
                    ? ` (${activeJob.conclusion.replace("_", " ")})`
                    : ""}
                  {activeJob.status === "completed" &&
                    activeJob.conclusion &&
                    activeJob.conclusion !== "success" && (
                      <> — {activeJob.failure_reason || "Failure details are unavailable."}</>
                    )}
                </span>
              </div>
              <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
                {activeJob.status === "completed" &&
                  activeJob.conclusion !== "success" &&
                  activeJob.kind &&
                  activeJob.params &&
                  Object.keys(activeJob.params).length > 0 && (
                    <button
                      type="button"
                      className="button button-white"
                      style={{ padding: "4px 10px", fontSize: 12 }}
                      onClick={() =>
                        rerunWorkflowEntry({
                          kind: activeJob.kind!,
                          label: activeJob.label,
                          params: activeJob.params!,
                        })
                      }
                    >
                      <RefreshCw size={12} />
                      Retry
                    </button>
                  )}
                {activeJob.status === "completed" &&
                  activeJob.conclusion !== "success" && (
                    <a
                      className="source-link"
                      href="https://www.githubstatus.com/"
                      target="_blank"
                      rel="noreferrer"
                    >
                      GitHub Status
                      <ExternalLink size={13} />
                    </a>
                  )}
                <button
                  type="button"
                  className="source-link"
                  style={{ background: "transparent", border: 0, cursor: "pointer" }}
                  onClick={() => {
                    setHistoryOpen(true);
                    refreshWorkflowHistory(true);
                  }}
                >
                  Run history
                </button>
                <button
                  className="icon-button"
                  onClick={() => {
                    try {
                      localStorage.setItem(
                        "creditscope-dismissed-run",
                        activeJob.request_id
                      );
                    } catch {}
                    setActiveJob(null);
                  }}
                  aria-label="Dismiss job status"
                >
                  <X size={16} />
                </button>
              </div>
            </div>
          )}
          {loading && (
            <div className="loading-panel">
              <LoaderCircle className="spin" size={23} />
              Reading financial data…
            </div>
          )}
          {error && (
            <div className="error-panel" role="alert">
              <TriangleAlert size={25} />
              <h2>Financial data is unavailable</h2>
              <p>{error}</p>
              <button className="button button-white" onClick={() => readData()}>
                Try again
              </button>
            </div>
          )}
          {!loading && !error && !rows.length && (
            <div className="empty-panel">
              <Building2 size={30} />
              <h2>{industrySics?.length === 0 ? "Select an industry to continue" : "No observations match these filters"}</h2>
              <p>{rangeCompanies.length === 1
                ? `${companyRangeSummary(all, rangeCompanies[0].cik, start, end)} Use Refresh selected years to check for published filings.`
                : "Try another company selection, industry, or fiscal-year range."}</p>
              <button className="button button-green" onClick={reset}>
                Reset filters
              </button>
            </div>
          )}
          {!loading && !error && rows.length > 0 && (
            <>
              {view === "overview" && (
                <>
                  <section className="kpi-strip" aria-label="Key portfolio metrics">
                    <div className="kpi-card">
                      <span className="kpi-label">Available companies</span>
                      <strong className="kpi-value">{directorySummary?.total_companies ?? directory.length}</strong>
                      <span className="kpi-sub">
                        {companyScope === "watchlist"
                          ? `${selected.length} selected · ${industries.length} industries`
                          : `${latest.length} in view · ${industries.length} industries`}
                      </span>
                    </div>
                    <div className="kpi-card">
                      <span className="kpi-label">Review signals</span>
                      <strong className="kpi-value" style={{ color: alerts.length ? "var(--text-amber)" : "var(--text-green)" }}>{alerts.length}</strong>
                      <span className="kpi-sub">{new Set(alerts.map((a) => a.row.cik)).size} issuers flagged</span>
                    </div>
                    <div className="kpi-card">
                      <span className="kpi-label">Mapping clean</span>
                      <strong className="kpi-value">{percent}%</strong>
                      <span className="kpi-sub">{rows.length - reviewRows.length} / {rows.length} rows</span>
                    </div>
                    <div className="kpi-card">
                      <span className="kpi-label">Latest period</span>
                      <strong className="kpi-value">{latestDate || "—"}</strong>
                      <span className="kpi-sub">FY {start}–{end}</span>
                    </div>
                  </section>
                  <div className="dashboard-grid">
                    <section className="panel main-chart">
                      <div className="panel-heading">
                        <div>
                          <h2>Financial position over time</h2>
                          <p>{focusPeers && featured.length
                            ? `Focused comparison \u00b7 ${industryName(featured[0].sic, featured[0].industry, secSectorMap)} \u00b7 ${featured.length} plotted`
                            : `${chartCompanies.length} companies plotted in this scope`}</p>
                        </div>
                        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                          <button
                            type="button"
                            className="icon-button"
                            onClick={exportData}
                            disabled={!rows.length}
                            title="Export filtered data as CSV"
                            aria-label="Export filtered data as CSV"
                          >
                            <ArrowDownToLine size={17} />
                          </button>
                          {companyScope === "peers" && (
                            <button className="toggle-pill" type="button" aria-pressed={showAllPeers}
                              onClick={() => { setShowAllPeers(!showAllPeers); setFocusedSeries(null); setYZoom(1); setYPanRatio(0); }}>
                              {showAllPeers ? "Focused peers" : "Plot all peers"}
                            </button>
                          )}
                          <div className="zoom-controls" role="group" aria-label="Chart Y-axis zoom">
                            <button
                              type="button"
                              onClick={() => setYZoom((z) => Math.min(16, z * 2))}
                              disabled={yZoom >= 16 || chartCompanies.length === 0}
                              title="Zoom in vertically to separate clustered lower values"
                              aria-label="Zoom in vertically"
                            >
                              <ZoomIn size={14} />
                            </button>
                            <button
                              type="button"
                              onClick={() =>
                                setYZoom((z) => {
                                  const next = Math.max(1, z / 2);
                                  if (next <= 1) setYPanRatio(0);
                                  return next;
                                })
                              }
                              disabled={yZoom <= 1}
                              title="Zoom out vertically"
                              aria-label="Zoom out vertically"
                            >
                              <ZoomOut size={14} />
                            </button>
                            {(yZoom > 1 || xRange != null) && (
                              <>
                                <span className="zoom-badge">{yZoom}×</span>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setYZoom(1);
                                    setYPanRatio(0);
                                    setXRange(null);
                                  }}
                                  title="Reset chart zoom and pan"
                                  aria-label="Reset chart zoom"
                                >
                                  <RotateCcw size={13} />
                                </button>
                              </>
                            )}
                          </div>
                          <button
                            type="button"
                            className={"toggle-pill " + (showTimeBrush ? "active" : "")}
                            onClick={() => setShowTimeBrush((v) => !v)}
                            title="Show horizontal timeline range slider"
                          >
                            Time zoom
                          </button>
                        </div>
                      </div>
                      <div className="chart-unit">
                        {metric === "cash_to_current_debt"
                          ? "Cash / current debt (×)"
                          : "USD billions"}
                        {yZoom > 1 && ` · Y-zoom ${yZoom}× (drag chart to pan)`}
                        {focusedSeries && (
                          <>
                            {" · Focused: "}
                            {shortName(
                              chartCompanies.find((c) => c.cik === focusedSeries)?.company || ""
                            )}
                          </>
                        )}
                      </div>
                      <div
                        className={
                          "line-chart-container" +
                          (showTimeBrush ? " with-brush" : "") +
                          (isPannable ? " is-pannable" : "") +
                          (isPanning ? " is-panning" : "")
                        }
                        onPointerDown={startChartPan}
                        onPointerMove={moveChartPan}
                        onPointerUp={endChartPan}
                        onPointerCancel={endChartPan}
                      >
                        {chartCompanies.length === 0 ? (
                          <ChartEmpty title="No reported values for this metric"
                            detail="Choose another metric or company. Filing notes are available in Data quality." />
                        ) : <ResponsiveContainer width="100%" height="100%">
                          <LineChart
                            data={chartData}
                            margin={{
                              top: 10,
                              right: 15,
                              bottom: 3,
                              left: -10,
                            }}
                          >
                            <CartesianGrid
                              vertical={false}
                              stroke="var(--chart-grid)"
                              strokeDasharray="3 4"
                            />
                            <XAxis
                              dataKey="period"
                              tick={{ fontSize: 12, fill: "var(--chart-axis)" }}
                              tickLine={false}
                              axisLine={false}
                              minTickGap={55}
                            />
                            <YAxis
                              domain={yDomain}
                              allowDataOverflow={yZoom > 1}
                              tick={{ fontSize: 12, fill: "var(--chart-axis)" }}
                              tickLine={false}
                              axisLine={false}
                              tickFormatter={(v) => {
                                const n = Number(v);
                                if (metric === "cash_to_current_debt") {
                                  return yTickMax > 0 && yTickMax < 5 ? n.toFixed(1) : String(Math.round(n * 10) / 10);
                                }
                                return money(n);
                              }}
                            />
                            <Tooltip filterNull={false}
                              content={({ active, payload }) => (
                                <TrendTooltip active={active} metric={metric}
                                  point={payload?.[0]?.payload}
                                  companies={chartCompanies} />
                              )} />
                            {chartCompanies.map((c, i) => {
                              const isFocused = focusedSeries === c.cik;
                              const isDimmed = focusedSeries !== null && !isFocused;
                              return (
                                <Line
                                  key={c.cik}
                                  type="linear"
                                  dataKey={c.cik}
                                  name={c.cik}
                                  stroke={colors[i % colors.length]}
                                  strokeWidth={isFocused ? 3.2 : 2.3}
                                  strokeOpacity={isDimmed ? 0.16 : 1}
                                  dot={
                                    isDimmed
                                      ? false
                                      : { r: isFocused ? 3 : 2.4, strokeWidth: 0, fill: colors[i % colors.length] }
                                  }
                                  activeDot={{
                                    r: 5,
                                    strokeWidth: 3,
                                    stroke: "var(--surface, #fff)",
                                  }}
                                  connectNulls={false}
                                />
                              );
                            })}
                            {showTimeBrush && (
                              <Brush
                                dataKey="period"
                                height={24}
                                stroke="var(--chart-primary)"
                                fill="var(--surface-muted, #f4f7f4)"
                                travellerWidth={8}
                                startIndex={xRange?.[0]}
                                endIndex={xRange?.[1]}
                                onChange={(range) => {
                                  if (
                                    typeof range?.startIndex === "number" &&
                                    typeof range?.endIndex === "number"
                                  ) {
                                    setXRange([range.startIndex, range.endIndex]);
                                  }
                                }}
                              />
                            )}
                          </LineChart>
                        </ResponsiveContainer>}
                      </div>
                      <div className="chart-legend">
                        {chartCompanies.map((c, i) => {
                          const isFocused = focusedSeries === c.cik;
                          const isDimmed = focusedSeries !== null && !isFocused;
                          return (
                            <button
                              type="button"
                              key={c.cik}
                              className={
                                "legend-item" +
                                (isFocused ? " is-focused" : "") +
                                (isDimmed ? " is-dimmed" : "")
                              }
                              onClick={() =>
                                setFocusedSeries((prev) => (prev === c.cik ? null : c.cik))
                              }
                              title={
                                isFocused
                                  ? "Click to show all companies"
                                  : "Click to highlight this company"
                              }
                            >
                              <i
                                style={{ background: colors[i % colors.length] }}
                              />
                              {shortName(c.company)}
                            </button>
                          );
                        })}
                      </div>
                      <div className="panel-footnote">
                        {`Showing ${chartCompanies.length} of ${latest.length} companies in the selected range.`}
                        {missingChartCompanies > 0 && (
                          <> {missingChartCompanies} {missingChartCompanies === 1 ? "company has" : "companies have"} no comparable values for this metric.</>
                        )}
                        {" "}Gaps indicate missing data or a different reporting basis.
                      </div>
                    </section>
                    <section className="panel attention-panel">
                      <div className="panel-heading">
                        <div>
                          <div className="heading-with-icon">
                            <span className="attention-icon">
                              <Activity size={16} />
                            </span>
                            <h2>Financial review signals</h2>
                          </div>
                          <p>Financial changes flagged for an analyst to investigate.</p>
                        </div>
                        <button
                          type="button"
                          className="rules-edit-btn"
                          aria-label="Configure screening thresholds"
                          onClick={() => setSettings(true)}
                        >
                          <SlidersHorizontal size={14} />
                          Edit or add rules
                        </button>
                      </div>
                      <div className="rules-strip" aria-label="Active screening rules">
                        {screeningRuleLabels(rules).map((label, index) => (
                          <span className="rule-chip" key={`${label}-${index}`}>{label}</span>
                        ))}
                      </div>
                      <div className="signal-compact-list">
                        {alerts.slice(0, 10).map((a) => (
                          <button
                            className="signal-compact-row"
                            key={a.row.cik + a.kind}
                            onClick={() => setFocused(a.row)}
                            title={`${a.title}: ${a.detail}`}
                          >
                            <strong>{shortName(a.row.company)}</strong>
                            <span>{a.title}</span>
                            <span className="mono">{a.kind === "cash_drop" ? "Cash Δ" : a.kind === "low_coverage" ? "Cov <1×" : "OCF <0"}</span>
                            <span className="mono">FY{a.row.fiscal_year} Q{a.row.fiscal_quarter}</span>
                            <span className="signal-tag">{a.isNew ? "New" : "Review"}</span>
                          </button>
                        ))}
                        {!alerts.length && (
                          <div className="queue-empty">
                            <CircleCheck size={30} />
                            <strong>No triggered screening rules</strong>
                            <p>
                              Review missing data separately. This is not a
                              credit assessment.
                            </p>
                          </div>
                        )}
                      </div>
                      <button
                        className="panel-link"
                        onClick={() => setView("companies")}
                      >
                        View company review table
                        <ChevronRight size={15} />
                      </button>
                    </section>
                  </div>
                  <section className="kpi-grid">
                    <Kpi
                      icon={<Building2 size={18} />}
                      label="Companies in view"
                      value={String(latest.length)}
                      footer={`${
                        new Set(rows.map((r) => r.sic)).size
                      } industries · selected period`}
                    ></Kpi>
                    <Kpi
                      icon={<Activity size={18} />}
                      label="Financial review signals"
                      value={String(alerts.length)}
                      footer={`${
                        new Set(alerts.map((a) => a.row.cik)).size
                      } companies meet your screening rules`}
                      tone="amber"
                    ></Kpi>
                    <Kpi
                      icon={<FileCheck2 size={18} />}
                      label="Rows without review flags"
                      value={`${percent}%`}
                      footer={`${rows.length - reviewRows.length} of ${
                        rows.length
                      } rows cleared mapping review`}
                    >
                      <div className="mini-progress">
                        <div style={{ height: percent + "%" }} />
                      </div>
                    </Kpi>
                    <Kpi
                      icon={<Clock3 size={18} />}
                      label="Latest period in view"
                      value={latestDate || "—"}
                      footer="Reporting dates may differ by company"
                      small
                    >
                      <div className="calendar-icon">
                        <span>FY</span>
                        <strong>{end}</strong>
                      </div>
                    </Kpi>
                  </section>
                  <CompanyTable
                    table={table}
                    rows={all}
                    rules={rules}
                    sort={sort}
                    setSort={setSort}
                    stripCaptive={stripCaptive}
                    secSectorMap={secSectorMap}
                    datasetEnd={datasetEnd}
                    ratioFence={ratioFence}
                    onFocus={setFocused}
                  />
                  <div className="lower-grid">
                    <section className="panel">
                      <div className="panel-heading">
                        <div>
                          <h2>Operating cash flow & capital spending</h2>
                          <p>Selected observations · quarterly USD millions</p>
                        </div>
                      </div>
                      <div className="flow-chart">
                        {!flowData.some((point) => point.ocf != null || point.capex != null) ? (
                          <ChartEmpty title="Cash-flow data is unavailable for this selection"
                            detail="Choose another company or period to compare reported cash flows." />
                        ) : <ResponsiveContainer width="100%" height="100%">
                          <BarChart
                            data={flowData}
                            margin={{ left: -10, right: 14 }}
                          >
                            <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
                            <XAxis
                              dataKey="period"
                              tick={{ fontSize: 11, fill: "var(--chart-axis)" }}
                              axisLine={false}
                              tickLine={false}
                              minTickGap={50}
                            />
                            <YAxis
                              tick={{ fontSize: 11, fill: "var(--chart-axis)" }}
                              axisLine={false}
                              tickLine={false}
                              tickFormatter={(v) =>
                                "$" + (Number(v) / 1000).toFixed(0) + "B"
                              }
                            />
                            <Tooltip filterNull={false}
                              content={({ active, payload }) => (
                                <CashFlowTooltip active={active}
                                  point={payload?.[0]?.payload} />
                              )} />
                            <ReferenceLine y={0} stroke="var(--chart-zero)" />
                            <Bar
                              dataKey="ocf"
                              fill="var(--chart-primary)"
                              radius={[3, 3, 0, 0]}
                            />
                            <Bar
                              dataKey="capex"
                              fill="var(--chart-secondary)"
                              radius={[3, 3, 0, 0]}
                            />
                          </BarChart>
                        </ResponsiveContainer>}
                      </div>
                      <div className="chart-legend flow-legend">
                        <span>
                          <i style={{ background: "var(--chart-primary)" }} />
                          Operating cash flow
                        </span>
                        <span>
                          <i style={{ background: "var(--chart-secondary)" }} />
                          Capital spending
                        </span>
                      </div>
                      <div className="panel-footnote">
                        Each sum uses the most common reporting basis for that metric in this selection. Hover a bar for coverage.
                      </div>
                    </section>
                    <section className="panel quality-card">
                      <div className="panel-heading">
                        <div>
                          <h2>Metric coverage</h2>
                          <p>Quarterly observations flagged by the loader</p>
                        </div>
                        <ShieldCheck size={21} />
                      </div>
                      <div className="quality-number">
                        {reviewRows.length}
                        <span>rows need metric review</span>
                      </div>
                      <p>
                        Unresolved concepts stay unavailable. Screening rules
                        use available inputs.
                      </p>
                      <div className="quality-checks">
                        <span>
                          <Check size={15} />
                          Filing evidence attached to every row
                        </span>
                        <span>
                          <Check size={15} />
                          Quarterly cash flow derived from YTD
                        </span>
                        <span>
                          <Check size={15} />
                          Missing values remain explicit
                        </span>
                      </div>
                      <button
                        className="panel-link"
                        onClick={() => navigate("quality")}
                      >
                        Inspect data quality
                        <ChevronRight size={15} />
                      </button>
                    </section>
                  </div>
                </>
              )}
              {view === "companies" && (
                <>
                  <div className="more-filters-panel" style={{ justifyContent: "space-between" }}>
                    <span className="mono" style={{ fontSize: "12px", color: "var(--muted)" }}>
                      Showing {table.length} of {explorerDirectory.length} matching issuers · Universe:{" "}
                      {directorySummary?.total_companies ?? directory.length} companies · Page {safeCompanyPage + 1} of {explorerTotalPages}
                    </span>
                    <div style={{ display: "flex", gap: "6px", alignItems: "center" }}>
                      {safeCompanyPage > 0 && (
                        <button
                          type="button"
                          className="button button-white"
                          onClick={() => setCompanyPage(Math.max(0, safeCompanyPage - 1))}
                        >
                          Prev
                        </button>
                      )}
                      {safeCompanyPage + 1 < explorerTotalPages && (
                        <button
                          type="button"
                          className="button button-white"
                          onClick={() => setCompanyPage(Math.min(explorerTotalPages - 1, safeCompanyPage + 1))}
                        >
                          Next
                        </button>
                      )}
                    </div>
                  </div>
                  <CompanyTable
                    table={table}
                    rows={all}
                    rules={rules}
                    sort={sort}
                    setSort={setSort}
                    stripCaptive={stripCaptive}
                    secSectorMap={secSectorMap}
                    datasetEnd={datasetEnd}
                    ratioFence={ratioFence}
                    onFocus={setFocused}
                  />
                </>
              )}
              {view === "quality" && (
                <section className="panel">
                  <div className="panel-heading">
                    <div>
                      <h2>Metric mapping review</h2>
                      <p>
                        Selection: {reviewRows.length} flagged · {rows.length - reviewRows.length} complete ({rows.length} rows)
                        {directorySummary && (
                          <> · Universe: {directorySummary.total_review_rows} flagged / {directorySummary.total_rows} total rows</>
                        )}
                      </p>
                    </div>
                    <span className="quality-pill">Mapping review</span>
                  </div>
                  <div className="table-scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>Company</th>
                          <th>Fiscal period</th>
                          <th>Missing metrics</th>
                          <th>Review explanation</th>
                          <th>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {reviewRows.map((r) => (
                          <tr
                            key={[
                              r.sic,
                              r.ranking_year,
                              r.cik,
                              r.fiscal_quarter,
                            ].join("-")}
                          >
                            <td>
                              <strong>{shortName(r.company)}</strong>
                            </td>
                            <td>
                              FY {r.fiscal_year} Q{r.fiscal_quarter}
                              <small>{r.period_end}</small>
                            </td>
                            <td>
                              {[
                                ["cash_usd_m", "Cash"],
                                ["current_debt_usd_m", "Current debt"],
                                ["cash_to_current_debt", "Cash / debt"],
                                ["ocf_quarter_usd_m", "OCF"],
                                ["capex_quarter_usd_m", "Capex"],
                                ["free_cash_flow_usd_m", "FCF"],
                              ]
                                .filter(([key]) => r[key] == null)
                                .map(([, label]) => label)
                                .join(", ") || "See review note"}
                            </td>
                            <td className="review-explanation">
                              {quarterReviewChanges(r, all, rules, stripCaptive).mappingNew && <strong>New this quarter · </strong>}
                              {r.review}
                            </td>
                            <td>
                              <button className="button button-white" onClick={() => setFocused(r)}>
                                Review data
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {!reviewRows.length && (
                      <div className="empty-panel">
                        <CircleCheck size={28} />
                        <h2>No mapping flags in this selection</h2>
                      </div>
                    )}
                  </div>
                </section>
              )}
              {view === "investigations" && <InvestigationsPanel />}
              {view === "sources" && (
                <section className="panel">
                  <div className="panel-heading">
                    <div>
                      <h2>Original filing register</h2>
                      <p>
                        Quarterly metrics and annual revenue can refer to
                        different filings
                      </p>
                    </div>
                    <span className="quality-pill">SEC EDGAR</span>
                  </div>
                  <div className="table-scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>Company</th>
                          <th>Fiscal period</th>
                          <th>Filed</th>
                          <th>Accession</th>
                          <th>Quarterly source</th>
                          <th>Revenue source</th>
                        </tr>
                      </thead>
                      <tbody>
                        {[...rows]
                          .sort((a, b) =>
                            b.period_end.localeCompare(a.period_end)
                          )
                          .map((r) => (
                            <tr
                              key={[
                                r.sic,
                                r.ranking_year,
                                r.cik,
                                r.fiscal_quarter,
                              ].join("-")}
                            >
                              <td>
                                <strong>{shortName(r.company)}</strong>
                                <small>CIK {r.cik}</small>
                              </td>
                              <td>
                                FY {r.fiscal_year} Q{r.fiscal_quarter}
                                <small>{r.period_end}</small>
                              </td>
                              <td>{r.filing_date}</td>
                              <td className="mono">{r.accession}</td>
                              <td>
                                <SourceLink href={r.filing_url} />
                              </td>
                              <td>
                                {r.revenue_source_url ? (
                                  <SourceLink href={r.revenue_source_url} />
                                ) : (
                                  <span className="unavailable">Watchlist</span>
                                )}
                              </td>
                            </tr>
                          ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}
            </>
          )}
          {!loading && !error && view === "overview" && (
            <StressPanel latest={latest} history={all} selectHistorical={selectRows}
              canReplay={data?.source === "live"} focus={setFocused} />
          )}
          <footer className="page-footer">
            <span>
              <Layers3 size={15} />
              FilingSignal<span className="dot-separator">·</span>Evidence behind
              the overview.
            </span>
            <span>Retrospective screening · No lending recommendation</span>
          </footer>
        </main>
      </div>
      {toast && (
        <div className="toast" role="status">
          <CheckCheck size={18} />
          {toast}
        </div>
      )}
      {settings && (
        <Modal title="Screening rules" close={() => setSettings(false)} wide>
          <ScreeningRulesEditor
            rules={rules}
            rows={all}
            onSave={(updated) => {
              setRules(updated);
              setSettings(false);
              try {
                localStorage.setItem("creditscope-screening-rules", JSON.stringify(updated));
                setToast("Screening rules saved.");
              } catch {
                setToast("Rules applied for this session. Browser storage is unavailable.");
              }
            }}
          />
        </Modal>
      )}
      {info && (
        <Modal title="Your data workspace" close={() => setInfo(false)}>
          <h3>Dashboard report</h3>
          <p style={{ marginBottom: 8 }}>
            Download a ready-to-view report with KPIs, tables, alerts, and SEC
            filing links:
          </p>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 14 }}>
            <button
              type="button"
              className="button button-green"
              onClick={exportHtmlReport}
              disabled={!rows.length}
            >
              <ArrowDownToLine size={15} />
              Download report as-is (.html / Print PDF)
            </button>
          </div>
          <h3>Filtered data</h3>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, margin: "8px 0 14px" }}>
            <button
              type="button"
              className="button button-white"
              onClick={exportData}
              disabled={!rows.length}
            >
              <ArrowDownToLine size={15} />
              Download data (.csv)
            </button>
            <button
              type="button"
              className="button button-white"
              onClick={exportJsonData}
              disabled={!rows.length}
            >
              <ArrowDownToLine size={15} />
              Download data (.json)
            </button>
          </div>
          <div className="section-callout">
            <TriangleAlert size={20} />
            <p>
              Annual peer group membership is retrospective. Some company
              histories and metrics are incomplete. Every row retains filing
              links and review flags.
            </p>
          </div>
          <button
            className="button button-white modal-refresh"
            onClick={() => {
              setInfo(false);
              readData();
            }}
          >
            <RefreshCw size={16} />
            Reload website data
          </button>
        </Modal>
      )}
      {focused && (() => {
        const liq = effectiveLiquidity(focused, stripCaptive);
        const changes = liquidityChanges(focused, all, stripCaptive);
        const reviewChanges = quarterReviewChanges(focused, all, rules, stripCaptive);
        const verified = new Set(
          (focused.api_verified_fields || "")
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean)
        );
        const fmtChange = (c: { pct: number | null; basisMismatch: boolean }) =>
          c.basisMismatch
            ? "Basis changed"
            : c.pct == null
            ? "—"
            : `${c.pct >= 0 ? "+" : ""}${c.pct.toFixed(1)}%`;
        return (
          <Modal
            title={`${shortName(focused.company)} — XBRL Provenance`}
            close={() => setFocused(null)}
            wide
          >
            <div className="detail-period">
              <span>
                {industryName(focused.sic, focused.industry, secSectorMap)} · CIK {focused.cik}
                {liq.stripped ? " · Industrial-only view" : ""}
              </span>
              <strong>
                FY {focused.fiscal_year} Q{focused.fiscal_quarter} ·{" "}
                {focused.period_end}
                {focused.filing_lag_days != null
                  ? ` (filed +${focused.filing_lag_days}d)`
                  : ""}
              </strong>
            </div>
            {(focused.data_status === "review" || focused.review) && (
              <>
                <h3>Resolve data review</h3>
                {focused.review && <p>{reviewChanges.mappingNew && <strong>New this quarter · </strong>}{focused.review}</p>}
                <p>
                  A missing value can mean the company did not disclose it at the required level,
                  the filing used a tag we could not verify, or a prior period is needed to calculate it.
                  {localRecheck && " Recheck SEC Company Facts to see whether FilingSignal can fill the gap."}
                </p>
                {localRecheck && <button
                  className="button button-green"
                  type="button"
                  onClick={() => {
                    setIngestTab("company");
                    setChosenCik(focused.cik);
                    setChosenLabel(focused.company);
                    setTickerQuery("");
                    setTickerMatches([]);
                    setIngestStart(focused.fiscal_year);
                    setIngestEnd(focused.fiscal_year);
                    setIngestError("");
                    setIngestRecheck(true);
                    setFocused(null);
                    setIngestOpen(true);
                  }}
                >
                  <RefreshCw size={16} />
                  Recheck company data
                </button>}
                {auditLoading && <p>Loading filing evidence…</p>}
                {auditItems.map((item, index) => (
                  <details className="audit-candidate" key={`${item.dataset_signature}-${item.field}-${index}`}>
                    <summary>{reviewMetricLabels[item.field] ?? item.field} filing evidence</summary>
                    <p>{item.next_step === "verify_component_scope"
                      ? "Check whether the reported components cover the whole company without overlap and reconcile to the consolidated statement."
                      : reviewMetricChecks[item.field] ?? "Check the metric definition and reporting period in the filing and its notes."}</p>
                    {item.candidates.map((candidate, candidateIndex) => (
                      <div key={candidateIndex} className="mono" style={{ marginTop: 4 }}>
                        {candidate.label || candidate.tag} ({candidate.tag}, {candidate.scope}) ·{" "}
                        {candidate.values.length ? `${candidate.values.join(", ")} ${candidate.unit}` : "No matching value"}
                      </div>
                    ))}
                  </details>
                ))}
              </>
            )}
            <div className="detail-grid">
              {[
                { label: "Cash & equivalents", value: liq.cash },
                { label: "Current debt", value: liq.debt },
                { label: "Cash / current debt", value: liq.coverage, isRatio: true },
                { label: "Operating cash flow", value: focused.ocf_quarter_usd_m },
                { label: "Capital spending", value: focused.capex_quarter_usd_m },
                { label: "Free cash flow", value: focused.free_cash_flow_usd_m },
              ].map(({ label, value, isRatio }) => (
                <div key={label}>
                  <span>{label}</span>
                  <strong>
                    <FinancialValue value={value} format={isRatio ? "ratio" : "money"}
                      reason={isRatio && liq.debt === 0
                        ? "No current debt reported. The coverage ratio is undefined."
                        : missingMetricReason(focused, label)} />
                  </strong>
                </div>
              ))}
            </div>
            {liq.coverage != null && liq.cash != null && liq.debt != null && liq.debt > 0 && (
              <div className="section-callout">
                <Activity size={18} />
                <p>
                  <strong>{liq.coverage > ratioFence ? "Unusually high cash coverage" : "Cash coverage calculation"}</strong><br />
                  ${liq.cash.toLocaleString("en-US", { maximumFractionDigits: 6 })}M in {liq.stripped ? "industrial cash" : "cash and equivalents"} {"\u00f7"}
                  {" "}${liq.debt.toLocaleString("en-US", { maximumFractionDigits: 6 })}M in {liq.stripped ? "industrial current debt" : "current debt"} = {ratio(liq.coverage)}.
                  {liq.coverage > ratioFence && " The small current-debt balance relative to cash drives this ratio."}
                  {" "}Current debt is only the short-term portion of borrowings. <SourceLink href={focused.filing_url} />
                </p>
              </div>
            )}
            {(focused.industrial_current_debt_usd_m != null ||
              focused.captive_finance_current_debt_usd_m != null ||
              focused.industrial_cash_usd_m != null) && (
              <div className="section-callout">
                <Layers3 size={18} />
                <p>
                  <strong>Captive-finance split:</strong> Industrial cash{" "}
                  {money(focused.industrial_cash_usd_m)} ·
                  Industrial current debt{" "}
                  {money(focused.industrial_current_debt_usd_m)} · Captive
                  finance current debt{" "}
                  {money(focused.captive_finance_current_debt_usd_m)}
                  {focused.industrial_cash_source && (
                    <><br />Industrial cash source: {focused.industrial_cash_source}</>
                  )}
                </p>
              </div>
            )}
            <p style={{ fontSize: 12 }}>
              <strong>Liquidity change detection:</strong> QoQ cash{" "}
              <span
                className={
                  "delta-pill " +
                  (changes.qoq.basisMismatch
                    ? "warn"
                    : changes.qoq.pct != null && changes.qoq.pct < 0
                    ? "down"
                    : "")
                }
              >
                {fmtChange(changes.qoq)}
              </span>{" "}
              · YoY cash{" "}
              <span
                className={
                  "delta-pill " +
                  (changes.yoy.basisMismatch
                    ? "warn"
                    : changes.yoy.pct != null && changes.yoy.pct < 0
                    ? "down"
                    : "")
                }
              >
                {fmtChange(changes.yoy)}
              </span>
            </p>
            <h3>XBRL Tag & Basis Provenance</h3>
            {focused.capex_source_accession &&
              focused.capex_source_accession !== focused.accession && (
                <div className="section-callout" style={{ marginBottom: 10 }}>
                  <FileText size={16} />
                  <p>
                    <strong>Comparative CapEx disclosure:</strong> Capital
                    spending YTD was recovered from comparative filing{" "}
                    <code>{focused.capex_source_accession}</code>
                    {focused.capex_source_filing_date
                      ? ` (filed ${focused.capex_source_filing_date})`
                      : ""}
                    .{" "}
                    {focused.capex_source_url && (
                      <a
                        href={focused.capex_source_url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        Open disclosing filing
                      </a>
                    )}
                  </p>
                </div>
              )}
            <table className="provenance-table">
              <thead>
                <tr>
                  <th>Metric</th>
                  <th>Source Tag(s)</th>
                  <th>Basis</th>
                  <th>API Check</th>
                </tr>
              </thead>
              <tbody>
                {[
                  [
                    "Cash",
                    focused.cash_source_tag,
                    focused.cash_basis,
                    verified.has("cash_usd_m"),
                  ],
                  [
                    "Current debt",
                    focused.debt_source_tags,
                    focused.debt_basis,
                    verified.has("current_debt_usd_m"),
                  ],
                  [
                    "OCF YTD",
                    focused.ocf_source_tag,
                    focused.ocf_basis,
                    verified.has("ocf_ytd_usd_m"),
                  ],
                  [
                    "CapEx YTD",
                    focused.capex_source_tag,
                    focused.capex_basis,
                    verified.has("capex_ytd_usd_m"),
                  ],
                ].map(([label, tag, basis, isOk]) => (
                  <tr key={String(label)}>
                    <td>
                      <strong>{String(label)}</strong>
                    </td>
                    <td className="mono">{String(tag || "—")}</td>
                    <td>
                      <span className="basis-chip">{String(basis || "unmapped")}</span>
                    </td>
                    <td>
                      {isOk ? (
                        <span className="verified-chip">
                          <Check size={12} /> Verified
                        </span>
                      ) : (
                        <span className="unavailable">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <h3>Financial review signals</h3>
            {reviewChanges.signals.map((a) => (
              <div className="detail-signal" key={a.kind}>
                <Activity size={18} />
                <div>
                  <strong>{a.title}{a.isNew && " · New this quarter"}</strong>
                  <p>{a.detail}</p>
                </div>
              </div>
            ))}
            {!reviewChanges.signals.length && (
              <p>
                No signal triggered for this quarter. A rule with missing or incomparable inputs may be unevaluated.
              </p>
            )}
            <h3>Annual peer context</h3>
            <p>
              {focused.revenue_rank != null
                ? `Revenue rank #${focused.revenue_rank} in ${industryName(
                    focused.sic,
                    focused.industry,
                    secSectorMap
                  )} for FY ${focused.ranking_year}. Annual revenue: ${money(
                    focused.annual_revenue_usd_m
                  )}.`
                : `Watchlist observation (${industryName(
                    focused.sic,
                    focused.industry,
                    secSectorMap
                  )}). Annual sector rank not assigned.`}
            </p>
            <div className="drawer-actions">
              <a
                className="button button-green"
                href={focused.filing_url}
                target="_blank"
                rel="noreferrer"
              >
                Read original SEC filing
                <ExternalLink size={16} />
              </a>
              <button
                className="button button-white"
                onClick={() => exportMemo(focused, "md")}
                disabled={auditLoading}
              >
                <ArrowDownToLine size={15} />
                Export review memo (.md)
              </button>
              <button
                className="button button-white"
                onClick={() => exportMemo(focused, "json")}
                disabled={auditLoading}
              >
                <ArrowDownToLine size={15} />
                Export JSON
              </button>
              <button className="button button-white" onClick={() => exportMemo(focused, "csv")} disabled={auditLoading}>
                <ArrowDownToLine size={15} />
                Export CSV
              </button>
            </div>
          </Modal>
        );
      })()}
      {ingestOpen && (
        <Modal
          title={ingestRecheck ? "Refresh selected years" : "Add company or sector"}
          close={() => setIngestOpen(false)}
          wide
        >
          <div className="ingest-tabs">
            <button
              className={"toggle-pill " + (ingestTab === "company" ? "active" : "")}
              type="button"
              onClick={() => setIngestTab("company")}
            >
              Single Company (CIK)
            </button>
            <button
              className={"toggle-pill " + (ingestTab === "sector" ? "active" : "")}
              type="button"
              onClick={() => { setIngestRecheck(false); setIngestTab("sector"); }}
            >
              Full SEC Sector (SIC)
            </button>
          </div>
          <form onSubmit={submitIngest}>
            {ingestTab === "company" ? (
              <>
                <label className="ingest-field">
                  Search SEC ticker, company name, or CIK
                  <input
                    placeholder="e.g., AAPL, TSLA, or 0000320193"
                    value={tickerQuery}
                    onChange={(e) => {
                      setIngestRecheck(false);
                      setTickerQuery(e.target.value);
                      if (/^\d{1,10}$/.test(e.target.value.trim())) {
                        setChosenCik(e.target.value.trim());
                        setChosenLabel(`CIK ${e.target.value.trim()}`);
                      }
                    }}
                  />
                </label>
                {tickerMatches.length > 0 && (
                  <div className="ticker-results">
                    {tickerMatches.map((m) => (
                      <button
                        type="button"
                        key={m.cik + "-" + m.ticker}
                        onClick={() => {
                          setIngestRecheck(false);
                          setChosenCik(m.cik);
                          setChosenLabel(
                            m.ticker ? `${m.ticker} — ${m.title}` : m.title
                          );
                          setTickerQuery(m.ticker || m.title);
                          setTickerMatches([]);
                        }}
                      >
                        <span>
                          <strong>{m.ticker || "SEC"}</strong> · {m.title}
                        </span>
                        <span className="mono">{m.cik}</span>
                      </button>
                    ))}
                  </div>
                )}
                <label className="ingest-field">
                  Selected CIK
                  <input
                    required
                    placeholder="10-digit SEC CIK"
                    value={chosenCik}
                    onChange={(e) => { setIngestRecheck(false); setChosenCik(e.target.value); }}
                  />
                </label>
                {cikAvailability && (
                  <div
                    className={
                      "section-callout" +
                      (cikAvailability.has_periodic_filings === false ? " is-warn" : "")
                    }
                    style={{ marginBottom: 12 }}
                  >
                    {cikAvailability.loading ? (
                      <>
                        <LoaderCircle className="spin" size={16} />
                        <p>Checking SEC 10-Q/10-K disclosure history…</p>
                      </>
                    ) : (
                      <>
                        {cikAvailability.has_periodic_filings === false ? (
                          <TriangleAlert size={18} color="var(--text-red, #9e2a2b)" />
                        ) : (
                          <FileCheck2 size={18} />
                        )}
                        <p>{cikAvailability.notice}</p>
                      </>
                    )}
                  </div>
                )}
              </>
            ) : (
              <>
                <div className="ingest-field">
                  <span>
                    Selected SEC sectors ({selectedSectors.length}/5)
                  </span>
                  {selectedSectors.length > 0 ? (
                    <div className="sector-chips">
                      {selectedSectors.map((sic) => (
                        <button
                          type="button"
                          key={sic}
                          className="sector-chip"
                          onClick={() =>
                            setSelectedSectors((prev) =>
                              prev.filter((s) => s !== sic)
                            )
                          }
                          title={`Remove ${secSectorMap[sic] || sic}`}
                        >
                          <span>{secSectorMap[sic] || `Sector ${sic}`}</span>
                          <X size={12} />
                        </button>
                      ))}
                    </div>
                  ) : (
                    <small style={{ color: "var(--muted)" }}>
                      Pick 1 to 5 SEC sectors below.
                    </small>
                  )}
                </div>
                <label className="ingest-field">
                  Search SEC industries
                  <input
                    placeholder="e.g., Semiconductors, Airlines, Software, Petroleum..."
                    value={sectorQuery}
                    onChange={(e) => setSectorQuery(e.target.value)}
                  />
                </label>
                <div className="ticker-results">
                  {secSectorsLoading ? (
                    <div style={{ padding: "10px 12px", fontSize: 12, color: "var(--muted)" }}>
                      Loading SEC industry directory…
                    </div>
                  ) : !secSectors.length ? (
                    <p className="muted-note">The SEC industry directory is unavailable. Try reopening this dialog after the connection is restored.</p>
                  ) : filteredSecSectors.length > 0 ? (
                    filteredSecSectors.map((s) => {
                      const isPicked = selectedSectors.includes(s.sic);
                      return (
                        <button
                          type="button"
                          key={s.sic}
                          className={isPicked ? "is-selected" : ""}
                          onClick={() => {
                            setIngestError("");
                            setSelectedSectors((prev) => {
                              if (prev.includes(s.sic)) {
                                return prev.filter((x) => x !== s.sic);
                              }
                              if (prev.length >= 5) {
                                setIngestError("Select at most 5 SEC sectors per run.");
                                return prev;
                              }
                              return [...prev, s.sic];
                            });
                          }}
                        >
                          <span>
                            <strong>{s.title}</strong>
                            <small style={{ display: "block", color: "var(--muted)" }}>
                              {s.office}
                            </small>
                          </span>
                          <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                            {isPicked && <Check size={14} color="var(--accent)" />}
                          </span>
                        </button>
                      );
                    })
                  ) : (
                    <div style={{ padding: "10px 12px", fontSize: 12, color: "var(--muted)" }}>
                      No SEC sectors match &ldquo;{sectorQuery}&rdquo;.
                    </div>
                  )}
                </div>
                <label className="ingest-field">
                  Companies per industry per year (max 10)
                  <input
                    type="number"
                    min={1}
                    max={10}
                    value={ingestTopN}
                    onChange={(e) => setIngestTopN(Number(e.target.value))}
                  />
                </label>
              </>
            )}
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
              <label className="ingest-field">
                Start fiscal year
                <input
                  type="number"
                  min={2009}
                  max={currentYear}
                  value={ingestStart}
                  onChange={(e) => setIngestStart(Number(e.target.value))}
                />
              </label>
              <label className="ingest-field">
                End fiscal year
                <input
                  type="number"
                  min={2009}
                  max={currentYear}
                  value={ingestEnd}
                  onChange={(e) => setIngestEnd(Number(e.target.value))}
                />
              </label>
            </div>
            <div className="section-callout">
              <ShieldCheck size={18} />
              <p>
                {ingestTab === "company" && chosenCik && `${companyRangeSummary(all, chosenCik.padStart(10, "0"), ingestStart, ingestEnd)} `}
                {ingestRecheck
                  ? "Recheck this company’s filing data even if its quarters are already loaded."
                  : "FilingSignal checks the requested years and ranks first. Requests for missing data are processed in the background."}
              </p>
            </div>
            {ingestError && (
              <p className="negative" style={{ fontSize: 13 }}>
                {ingestError}
              </p>
            )}
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <button
                className="button button-green"
                type="submit"
                disabled={
                  ingestSubmitting ||
                  (ingestTab === "company" &&
                    (!chosenCik || cikAvailability?.has_periodic_filings === false)) ||
                  (ingestTab === "sector" && selectedSectors.length === 0)
                }
              >
                {ingestSubmitting ? "Checking request…" : ingestRecheck ? "Recheck company data" : "Request data"}
              </button>
              <button
                className="button button-white"
                type="button"
                onClick={() => {
                  setIngestOpen(false);
                  setHistoryOpen(true);
                  refreshWorkflowHistory(true);
                }}
              >
                Workflow history
              </button>
            </div>
          </form>
        </Modal>
      )}
      {historyOpen && (
        <Modal
          title="Workflow runs & trigger history"
          close={() => setHistoryOpen(false)}
          wide
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 12 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <a
                href="https://www.githubstatus.com/"
                target="_blank"
                rel="noreferrer"
                className={
                  "status-pill " +
                  (actionsStatus?.status === "operational"
                    ? "ok"
                    : actionsStatus?.status === "unknown" || !actionsStatus
                    ? "queued"
                    : "fail")
                }
                style={{ textDecoration: "none" }}
                title="Live status from githubstatus.com"
              >
                GitHub Actions: {(actionsStatus?.status || "checking").replace("_", " ")}
              </a>
              <span style={{ fontSize: 12, color: "var(--muted)" }}>
                GitHub runs and saved requests. Unconfirmed requests have no matching run.
              </span>
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              <button
                type="button"
                className="button button-white"
                style={{ padding: "5px 10px", fontSize: 12 }}
                onClick={() => refreshWorkflowHistory(true)}
                disabled={historyLoading}
              >
                <RefreshCw size={13} className={historyLoading ? "spin" : ""} />
                Refresh
              </button>
            </div>
          </div>
          {historyLoading && !workflowHistory.length ? (
            <p className="muted-note">Loading recent GitHub Actions runs…</p>
          ) : !workflowHistory.length ? (
            <p className="muted-note">No recent workflow runs found.</p>
          ) : (
            <div className="history-list">
              {workflowHistory.map((run) => {
                const st = run.status || "status_unavailable";
                const conc = run.conclusion;
                const badgeClass =
                  st !== "completed"
                    ? "queued"
                    : conc === "success"
                    ? "ok"
                    : "fail";
                const badgeText =
                  st !== "completed"
                    ? st.replaceAll("_", " ")
                    : (conc || "completed").replace("_", " ");
                const paramEntries = Object.entries(run.params || {}).filter(
                  ([, v]) => v !== "" && v != null
                );
                return (
                  <div className="audit-candidate" key={run.request_id}>
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: 8,
                        marginBottom: 4,
                      }}
                    >
                      <strong style={{ fontSize: 13 }}>{run.label}</strong>
                      <span className={"status-pill " + badgeClass}>
                        {badgeText}
                      </span>
                    </div>
                    <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 6 }}>
                      {run.kind === "company" ? "Single Company" : "Full SEC Sector"}
                      {" · "}
                      {run.source === "github" ? "Triggered on GitHub" : "Triggered from Dashboard"}
                      {" · "}
                      {new Date(run.dispatched_at).toLocaleString()}
                    </div>
                    {st === "completed" && conc && conc !== "success" && (
                      <p className="muted-note">{run.failure_reason || "Failure details are unavailable."}</p>
                    )}
                    {paramEntries.length > 0 && (
                      <div className="history-params">
                        {paramEntries.map(([k, v]) => (
                          <span key={k} className="history-param-chip">
                            <strong>{k}:</strong> {String(v)}
                          </span>
                        ))}
                      </div>
                    )}
                    <div style={{ display: "flex", gap: 10, marginTop: 6, alignItems: "center" }}>
                      {paramEntries.length > 0 && (
                        <button
                          type="button"
                          className="button button-white"
                          style={{ padding: "3px 9px", fontSize: 11 }}
                          onClick={() => rerunWorkflowEntry(run)}
                        >
                          <RefreshCw size={11} />
                          Request again
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}
function missingMetricReason(row: Row, metric: string) {
  const explanation = row.review ||
    "The filing does not provide a verified value for this metric and scope.";
  return `${metric} is unavailable. ${explanation}`;
}

function FinancialValue({
  value,
  format = "money",
  reason = "No reported value for this period.",
}: {
  value: number | null | undefined;
  format?: "money" | "ratio";
  reason?: string;
}) {
  if (value == null) {
    return (
      <span className="metric-missing" title={reason} aria-label={reason} tabIndex={0}>
        {"\u2014"}
      </span>
    );
  }
  return <>{format === "ratio" ? ratio(value) : money(value)}</>;
}

function ChartEmpty({ title, detail }: { title: string; detail: string }) {
  return (
    <div className="chart-empty" role="status">
      <ChartColumn size={26} aria-hidden="true" />
      <strong>{title}</strong>
      <p>{detail}</p>
    </div>
  );
}

function TrendTooltip({
  active,
  point,
  companies,
  metric,
}: {
  active?: boolean;
  point?: Record<string, unknown>;
  companies: Row[];
  metric: DashboardMetric;
}) {
  if (!active || !point) return null;
  const hasMissing = companies.some((company) => typeof point[company.cik] !== "number");
  return (
    <div className="financial-tooltip">
      <strong>{String(point.period)}</strong>
      {companies.map((company, index) => {
        const value = point[company.cik];
        return (
          <div className="financial-tooltip-row" key={company.cik}>
            <span>
              <i style={{ background: colors[index % colors.length] }} />
              {shortName(company.company)}
            </span>
            <FinancialValue
              value={typeof value === "number" ? value : null}
              format={metric === "cash_to_current_debt" ? "ratio" : "money"}
            />
          </div>
        );
      })}
      {hasMissing && (
        <small>{"\u2014"} No reported value for this period</small>
      )}
    </div>
  );
}

function CashFlowTooltip({
  active,
  point,
}: {
  active?: boolean;
  point?: {
    period: string;
    ocf: number | null;
    capex: number | null;
    ocfCount: number;
    capexCount: number;
    totalCount: number;
  };
}) {
  if (!active || !point) return null;
  return (
    <div className="financial-tooltip">
      <strong>{point.period}</strong>
      <div className="financial-tooltip-row">
        <span>Operating cash flow</span>
        <FinancialValue value={point.ocf} />
      </div>
      <small>{point.ocfCount} of {point.totalCount} companies reported</small>
      <div className="financial-tooltip-row">
        <span>Capital spending</span>
        <FinancialValue value={point.capex} />
      </div>
      <small>{point.capexCount} of {point.totalCount} companies reported</small>
    </div>
  );
}

function Kpi({
  icon,
  label,
  value,
  footer,
  children,
  tone = "",
  small = false,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  footer: string;
  children?: React.ReactNode;
  tone?: string;
  small?: boolean;
}) {
  return (
    <article className={"kpi-card " + tone}>
      <div className="kpi-label">
        {label}
        {icon}
      </div>
      <div className="kpi-body">
        <strong className={small ? "small-value" : ""}>{value}</strong>
        {children}
      </div>
      <p>{footer}</p>
    </article>
  );
}
function SourceLink({ href }: { href: string }) {
  return (
    <a className="source-link" href={href} target="_blank" rel="noreferrer">
      View filing
      <ExternalLink size={13} />
    </a>
  );
}
function CompanyTable({
  table,
  rows,
  rules,
  sort,
  setSort,
  stripCaptive,
  secSectorMap,
  datasetEnd,
  ratioFence,
  onFocus,
}: {
  table: Row[];
  rows: Row[];
  rules: Rules;
  sort: string;
  setSort: (s: string) => void;
  stripCaptive: boolean;
  secSectorMap: Record<string, string>;
  datasetEnd?: string;
  ratioFence: number;
  onFocus: (r: Row) => void;
}) {
  return (
    <section className="panel company-panel">
      <div className="panel-heading">
        <div>
          <h2>Company review</h2>
          <p>
            Latest available observation per company in the selected period
            {stripCaptive ? " · Industrial-only liquidity active" : ""}
          </p>
        </div>
        <label className="select-wrap compact">
          <ListFilter size={15} />
          <span className="sr-only">Sort companies</span>
          <select value={sort} onChange={(e) => setSort(e.target.value)}>
            <option value="review">Review priority</option>
            <option value="name">Company name</option>
            <option value="revenue">Annual revenue</option>
          </select>
          <ChevronDown size={14} />
        </label>
      </div>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Company</th>
              <th>Period end</th>
              <th className="numeric">Cash</th>
              <th className="numeric">Current debt</th>
              <th className="numeric">Cash / debt</th>
              <th className="numeric">Quarterly FCF</th>
              <th>Review status</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {table.map((r) => {
              const reviewChanges = quarterReviewChanges(r, rows, rules, stripCaptive);
              const rowSignals = reviewChanges.signals;
              const liq = effectiveLiquidity(r, stripCaptive);
              const changes = liquidityChanges(r, rows, stripCaptive);
              return (
                <tr key={r.cik}>
                  <td>
                    <button className="company-name" onClick={() => onFocus(r)}>
                      <span className={"company-initial sic-" + r.sic}>
                        {shortName(r.company).slice(0, 1)}
                      </span>
                      <span>
                        <strong>{shortName(r.company)}</strong>
                        <small>
                          {industryName(r.sic, r.industry, secSectorMap)}
                          {liq.stripped ? " · Industrial" : ""}
                        </small>
                      </span>
                    </button>
                  </td>
                  <td>
                    {r.period_end}
                    {endsBeforeLatestQuarter(r.period_end, datasetEnd) && <small className="coverage-flag">Earlier than latest loaded quarter</small>}
                    <small>
                      FY {r.fiscal_year} Q{r.fiscal_quarter}
                      {r.filing_lag_days != null ? ` · +${r.filing_lag_days}d` : ""}
                    </small>
                  </td>
                  <td
                    className={
                      "numeric " + (liq.cash == null ? "unavailable" : "")
                    }
                  >
                    <FinancialValue value={liq.cash} reason={missingMetricReason(r, "Cash")} />
                    {changes.qoq.basisMismatch ? (
                      <span className="delta-pill warn">Basis</span>
                    ) : changes.qoq.pct != null ? (
                      <span
                        className={
                          "delta-pill " + (changes.qoq.pct < 0 ? "down" : "")
                        }
                      >
                        {changes.qoq.pct >= 0 ? "+" : ""}
                        {changes.qoq.pct.toFixed(0)}%
                      </span>
                    ) : null}
                  </td>
                  <td
                    className={
                      "numeric " + (liq.debt == null ? "unavailable" : "")
                    }
                  >
                    <FinancialValue value={liq.debt} reason={missingMetricReason(r, "Current debt")} />
                  </td>
                  <td
                    className={
                      "numeric " + (liq.coverage == null ? "unavailable" : "")
                    }
                  >
                    <FinancialValue value={liq.coverage} format="ratio"
                      reason={liq.debt === 0 ? "No current debt reported. The coverage ratio is undefined." : missingMetricReason(r, "Cash / debt")} />
                    {liq.coverage != null && liq.coverage > ratioFence && (
                      <button type="button" className="panel-link coverage-flag" onClick={() => onFocus(r)}>
                        Review ratio inputs
                      </button>
                    )}
                  </td>
                  <td
                    className={
                      "numeric " +
                      (r.free_cash_flow_usd_m == null
                        ? "unavailable"
                        : r.free_cash_flow_usd_m < 0
                        ? "negative"
                        : "")
                    }
                  >
                    <FinancialValue value={r.free_cash_flow_usd_m} reason={missingMetricReason(r, "Free cash flow")} />
                  </td>
                  <td>
                    <div className="status-stack">
                      {rowSignals.map((signal) => (
                        <button type="button" key={signal.kind} className="status-badge amber" onClick={() => onFocus(r)}>
                          <Activity size={12} />
                          {signal.title}{signal.isNew && " · New"}
                        </button>
                      ))}
                      {r.data_status === "review" && (
                        <button className="button button-white" onClick={() => onFocus(r)}>
                          Review data
                        </button>
                      )}
                      {!rowSignals.length && r.data_status !== "review" && (
                        <span className="status-badge green">
                          <Check size={12} />
                          No signals triggered
                        </span>
                      )}
                    </div>
                  </td>
                  <td>
                    <button
                      className="icon-button"
                      onClick={() => onFocus(r)}
                      aria-label={"Review " + r.company}
                    >
                      <ChevronRight size={17} />
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {table.some((r) => {
        const liq = effectiveLiquidity(r, stripCaptive);
        return (
          liq.cash == null ||
          liq.debt == null ||
          liq.coverage == null ||
          r.free_cash_flow_usd_m == null
        );
      }) && (
        <div className="panel-footnote missing-value-note">
          <span aria-hidden="true">—</span> Metric unavailable. Hover or focus the dash for details.
        </div>
      )}
    </section>
  );
}
function Modal({
  title,
  close,
  children,
  wide = false,
}: {
  title: string;
  close: () => void;
  children: React.ReactNode;
  wide?: boolean;
}) {
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement;
    ref.current?.focus();
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = overflow;
      previous?.focus();
    };
  }, []);
  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <section
        className={"modal " + (wide ? "wide" : "")}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onKeyDown={(e) => {
          if (e.key === "Tab") {
            const items = [
                ...e.currentTarget.querySelectorAll<HTMLElement>(
                  "button,a,input,select"
                ),
              ],
              first = items[0],
              last = items.at(-1);
            if (e.shiftKey && document.activeElement === first) {
              e.preventDefault();
              last?.focus();
            } else if (!e.shiftKey && document.activeElement === last) {
              e.preventDefault();
              first?.focus();
            }
          }
        }}
      >
        <div className="modal-heading">
          <h2>{title}</h2>
          <button
            ref={ref}
            className="icon-button"
            onClick={close}
            aria-label="Close dialog"
          >
            <X size={21} />
          </button>
        </div>
        {children}
      </section>
    </div>
  );
}
