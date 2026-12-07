"use client";
import { useEffect, useMemo, useRef, useState } from "react";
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
  Database,
  ExternalLink,
  FileCheck2,
  FileText,
  Hand,
  Layers3,
  LayoutDashboard,
  ListFilter,
  LoaderCircle,
  Menu,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  SlidersHorizontal,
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
  csvText,
  Dataset,
  effectiveLiquidity,
  industryName,
  liquidityChanges,
  money,
  normalizeRows,
  ratio,
  Row,
  Rules,
  shortName,
  signals,
} from "../lib/financials";
const colors = [
  "#2c7e68",
  "#6d8cda",
  "#b582c6",
  "#dba258",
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
const workflow =
  "https://github.com/Ro-cyber570/Automaker-Loan-Analysis/actions/workflows/load-sectors-to-neon.yml";
type View = "overview" | "companies" | "quality" | "sources";
type Metric =
  | "cash_usd_m"
  | "current_debt_usd_m"
  | "cash_to_current_debt"
  | "ocf_quarter_usd_m"
  | "free_cash_flow_usd_m";
const metricLabels: Record<Metric, string> = {
  cash_usd_m: "Cash & equivalents",
  current_debt_usd_m: "Current debt",
  cash_to_current_debt: "Cash / current debt",
  ocf_quarter_usd_m: "Operating cash flow",
  free_cash_flow_usd_m: "Free cash flow",
};
const titles = {
  overview: "Financial overview",
  companies: "Company review",
  quality: "Data quality",
  sources: "Filing register",
};
const subtitles = {
  overview:
    "Compare liquidity across issuers and trace quarterly changes to their SEC filings.",
  companies: "Explore companies available in your selected dataset.",
  quality:
    "Inspect missing mappings separately from financial screening signals.",
  sources: "Open the SEC filing behind each company-quarter.",
};
export default function Home() {
  const [data, setData] = useState<Dataset | null>(null),
    [error, setError] = useState(""),
    [loading, setLoading] = useState(true),
    [view, setView] = useState<View>("overview");
  const [selected, setSelected] = useState<string[]>([]),
    [start, setStart] = useState(2021),
    [end, setEnd] = useState(2025),
    [industry, setIndustry] = useState("all"),
    [search, setSearch] = useState("");
  const [picker, setPicker] = useState(false),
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
    [selectedSectors, setSelectedSectors] = useState<string[]>(["3711", "2834", "2911"]),
    [sectorQuery, setSectorQuery] = useState(""),
    [secSectors, setSecSectors] = useState<
      Array<{ sic: string; office: string; title: string }>
    >([]),
    [secSectorsLoading, setSecSectorsLoading] = useState(false),
    [pbitAvailable, setPbitAvailable] = useState<{ available: boolean; filename: string | null }>({
      available: false,
      filename: null,
    }),
    [ingestStart, setIngestStart] = useState(2021),
    [ingestEnd, setIngestEnd] = useState(2025),
    [ingestTopN, setIngestTopN] = useState(5),
    [ingestSubmitting, setIngestSubmitting] = useState(false),
    [ingestError, setIngestError] = useState(""),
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
        run_id?: number | null;
        html_url?: string | null;
        updated_at?: string;
        actor?: string;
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
      html_url: string | null;
    } | null>(null),
    [auditItems, setAuditItems] = useState<AuditItem[]>([]),
    [auditLoading, setAuditLoading] = useState(false),
    [secPickerMatches, setSecPickerMatches] = useState<
      Array<{ cik: string; ticker: string; title: string }>
    >([]),
    [secSearching, setSecSearching] = useState(false);
  const [metric, setMetric] = useState<Metric>("cash_usd_m"),
    [showAllChart, setShowAllChart] = useState(true),
    [yZoom, setYZoom] = useState<number>(1),
    [yPanRatio, setYPanRatio] = useState<number>(0),
    [panMode, setPanMode] = useState(false),
    [isPanning, setIsPanning] = useState(false),
    [xRange, setXRange] = useState<[number, number] | null>(null),
    [showTimeBrush, setShowTimeBrush] = useState(false),
    [focusedSeries, setFocusedSeries] = useState<string | null>(null),
    [railTooltip, setRailTooltip] = useState<{ label: string; top: number } | null>(null),
    [rules, setRules] = useState<Rules>({ cashDecline: 20, coverage: 1 }),
    [sort, setSort] = useState("review"),
    [toast, setToast] = useState("");
  const pickerRef = useRef<HTMLDivElement>(null);
  const panDragRef = useRef<{
    startX: number;
    startY: number;
    startPanRatio: number;
    startXRange: [number, number] | null;
    height: number;
    width: number;
  } | null>(null);
  async function readData() {
    setLoading(true);
    setData(null);
    setError("");
    try {
      const response = await fetch("/api/financials", { cache: "no-store" });
      const result = await response.json();
      if (!response.ok) throw Error(result.error || "Unable to read data.");
      result.rows = normalizeRows(result.rows);
      setData(result);
      if (result.rows.length) {
        setStart(Math.min(...result.rows.map((r: Row) => r.fiscal_year)));
        setEnd(Math.max(...result.rows.map((r: Row) => r.fiscal_year)));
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
        setActiveJob({
          request_id: payload.activeRun.request_id,
          label: payload.activeRun.label,
          kind: payload.activeRun.kind,
          params: payload.activeRun.params,
          status: payload.activeRun.status || "queued",
          conclusion: payload.activeRun.conclusion ?? null,
          html_url: payload.activeRun.html_url ?? null,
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
                  html_url: payload.latestRun.html_url ?? null,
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
  useEffect(() => {
    readData();
    refreshWorkflowHistory();
    fetch("/api/powerbi/template?check=1", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : { available: false, filename: null }))
      .then((payload) =>
        setPbitAvailable({
          available: Boolean(payload?.available),
          filename: payload?.filename || null,
        })
      )
      .catch(() => setPbitAvailable({ available: false, filename: null }));
    setSecSectorsLoading(true);
    fetch("/api/sectors", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : { items: [] }))
      .then((payload) => setSecSectors(Array.isArray(payload.items) ? payload.items : []))
      .catch(() => setSecSectors([]))
      .finally(() => setSecSectorsLoading(false));
    try {
      const saved = JSON.parse(
        localStorage.getItem("creditscope-watchlist") || "null"
      );
      if (Array.isArray(saved) && saved.every((x) => typeof x === "string"))
        setSelected(saved);
    } catch {}
  }, []);
  useEffect(() => {
    const close = (e: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node))
        setPicker(false);
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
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
    setAuditLoading(true);
    fetch(`/api/audit/${encodeURIComponent(focused.accession)}`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : { items: [] }))
      .then((payload) => {
        if (!cancelled) setAuditItems(Array.isArray(payload.items) ? payload.items : []);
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
            typeof payload.earliest_report_year === "number" &&
            payload.earliest_report_year > ingestStart
          ) {
            const clampedEnd =
              typeof payload.latest_report_year === "number"
                ? Math.max(payload.earliest_report_year, Math.min(2026, payload.latest_report_year))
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
    if (!activeJob || activeJob.status === "completed") return;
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
                    html_url: match.html_url ?? prev.html_url,
                  }
                : null
            );
            if (match.status === "completed") {
              if (match.conclusion === "success") {
                setToast(`${activeJob.label} completed. Refreshing dataset.`);
                readData();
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
            readData();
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
  const all = data?.rows || [];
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
  const directory = useMemo(() => companies(all), [data]);
  const years = useMemo(
    () => [...new Set(all.map((r) => r.fiscal_year))].sort((a, b) => a - b),
    [data]
  );
  const industries = [...new Set(all.map((r) => r.sic))].sort();
  const activeIds = selected.length ? selected : directory.map((r) => r.cik);
  const rows = all.filter(
    (r) =>
      activeIds.includes(r.cik) &&
      r.fiscal_year >= start &&
      r.fiscal_year <= end &&
      (industry === "all" || r.sic === industry)
  );
  const latest = companies(rows),
    alerts = latest.flatMap((row) =>
      signals(row, all, rules, stripCaptive).map((signal) => ({ ...signal, row }))
    ),
    reviewRows = rows.filter((r) => r.data_status === "review");
  const percent = rows.length
    ? Math.round(((rows.length - reviewRows.length) / rows.length) * 100)
    : 0;
  const latestDate = latest.map((r) => r.period_end).sort().at(-1);
  const chartData = useMemo(() => {
    const periods = new Map<string, Record<string, unknown>>();
    for (let y = start; y <= end; y++) {
      for (let q = 1; q <= 4; q++) {
        const period = y + " Q" + q;
        periods.set(period, { period });
      }
    }
    for (const r of rows) {
      const key = `${r.fiscal_year} Q${r.fiscal_quarter}`,
        point = periods.get(key) || { period: key };
      const liq = effectiveLiquidity(r, stripCaptive);
      point[r.cik] =
        metric === "cash_usd_m"
          ? liq.cash
          : metric === "current_debt_usd_m"
          ? liq.debt
          : metric === "cash_to_current_debt"
          ? liq.coverage
          : r[metric];
      periods.set(key, point);
    }
    return [...periods.values()].sort((a, b) =>
      String(a.period).localeCompare(String(b.period))
    );
  }, [data, selected, start, end, industry, metric, stripCaptive]);
  const availableChartCompanies = latest.filter((company) =>
    chartData.some((point) => typeof point[company.cik] === "number")
  );
  const chartCompanies = showAllChart ? availableChartCompanies : availableChartCompanies.slice(0, 8);
  const missingChartCompanies = latest.length - availableChartCompanies.length;
  const { yDomain, yTickMax, yTickMin } = useMemo(() => {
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
  const isPannable = yZoom > 1 || panMode || (xRange != null && chartData.length > 2);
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
    const grouped = new Map<string, Row[]>();
    for (const r of rows) {
      const key = `${r.fiscal_year} Q${r.fiscal_quarter}`;
      grouped.set(key, [...(grouped.get(key) || []), r]);
    }
    return [...grouped.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([period, group]) => {
        const ocfRows = group.filter((r) => r.ocf_quarter_usd_m != null);
        const capexRows = group.filter((r) => r.capex_quarter_usd_m != null);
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
  }, [data, selected, start, end, industry]);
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
  const secMatchedCiks = new Set(secPickerMatches.map((m) => m.cik));
  const filteredDirectory = directory
    .filter(
      (r) =>
        (r.company + " " + r.cik + " " + industryName(r.sic, r.industry, secSectorMap))
          .toLowerCase()
          .includes(search.toLowerCase()) ||
        (search.trim().length > 0 && secMatchedCiks.has(r.cik))
    )
    .sort((a, b) => {
      const aSel = selected.includes(a.cik) ? 0 : 1;
      const bSel = selected.includes(b.cik) ? 0 : 1;
      if (aSel !== bSel) return aSel - bSel;
      return a.company.localeCompare(b.company);
    });
  const loadedCiks = new Set(directory.map((r) => r.cik));
  const unloadedSecMatches = secPickerMatches.filter((m) => !loadedCiks.has(m.cik));
  const toggle = (id: string) =>
    setSelected((previous) => {
      const existing = previous,
        next = existing.includes(id)
          ? existing.filter((x) => x !== id)
          : [...existing, id];
      return next;
    });
  const reset = () => {
    setSelected([]);
    setIndustry("all");
    setStart(years[0] || 2021);
    setEnd(years.at(-1) || 2025);
    setSearch("");
  };
  const exportData = () => {
    const url = URL.createObjectURL(
        new Blob([csvText(rows)], { type: "text/csv;charset=utf-8" })
      ),
      a = document.createElement("a");
    a.href = url;
    a.download = `creditscope-${start}-${end}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    setToast(`Exported ${rows.length} company-quarter rows (CSV).`);
  };
  const exportJsonData = () => {
    const payload = JSON.stringify(
      {
        source: data?.source || "neon",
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
    a.download = `creditscope-${start}-${end}.json`;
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
      source: data?.source || "neon",
      sectorMap: secSectorMap,
    });
    const url = URL.createObjectURL(
        new Blob([html], { type: "text/html;charset=utf-8" })
      ),
      a = document.createElement("a");
    a.href = url;
    a.download = `creditscope-report-${start}-${end}.html`;
    a.click();
    URL.revokeObjectURL(url);
    setToast("Downloaded standalone dashboard report (.html).");
  };
  const exportMemo = (row: Row, format: "md" | "json") => {
    const content =
      format === "md"
        ? buildReviewMemoMarkdown(row, all, rules, auditItems)
        : JSON.stringify(
            {
              observation: row,
              signals: signals(row, all, rules, stripCaptive),
              changes: liquidityChanges(row, all),
              audit_queue: auditItems,
            },
            null,
            2
          );
    const url = URL.createObjectURL(
        new Blob([content], {
          type: format === "md" ? "text/markdown;charset=utf-8" : "application/json",
        })
      ),
      a = document.createElement("a");
    a.href = url;
    a.download = `creditscope-${row.cik}-FY${row.fiscal_year}Q${row.fiscal_quarter}.${format}`;
    a.click();
    URL.revokeObjectURL(url);
    setToast(`Exported ${format.toUpperCase()} analyst review record.`);
  };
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
      setActiveJob({
        request_id: payload.request_id,
        label: isCompany
          ? `Company ingest (${chosenLabel || chosenCik})`
          : `Sector ingest (${sectorSummary})`,
        status: "queued",
        conclusion: null,
        html_url: null,
      });
      refreshWorkflowHistory();
      setIngestOpen(false);
      setToast("Dispatched Python GitHub Action.");
    } catch (err) {
      setIngestError(err instanceof Error ? err.message : "Dispatch failed.");
    } finally {
      setIngestSubmitting(false);
    }
  }
  async function rerunWorkflowEntry(entry: {
    kind: "company" | "sector";
    label: string;
    params: Record<string, string | number>;
  }) {
    const p = entry.params || {};
    try {
      const isCompany = entry.kind === "company";
      const res = await fetch(
        isCompany ? "/api/ingest/company" : "/api/ingest/sector",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(
            isCompany
              ? {
                  cik: String(p.cik || ""),
                  label: String(p.company || entry.label || p.cik || ""),
                  start_year: Number(p.start_year || 2021),
                  end_year: Number(p.end_year || 2026),
                }
              : {
                  industries: String(p.industries || ""),
                  industry_names: String(p.industry_names || ""),
                  start_year: Number(p.start_year || 2021),
                  end_year: Number(p.end_year || 2025),
                  top_n: Number(p.top_n || 5),
                }
          ),
        }
      );
      const payload = await res.json();
      if (!res.ok) throw Error(payload.error || "Unable to re-dispatch workflow.");
      setActiveJob({
        request_id: payload.request_id,
        label: entry.label,
        status: "queued",
        conclusion: null,
        html_url: null,
      });
      setHistoryOpen(false);
      refreshWorkflowHistory();
      setToast(`Re-dispatched ${entry.label}.`);
    } catch (err) {
      setToast(err instanceof Error ? err.message : "Unable to re-run workflow.");
    }
  }
  const navigate = (v: View) => {
    setView(v);
    setMobile(false);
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
          onMouseEnter={showTip("CreditScope — Reset view")}
          onMouseLeave={hideTip}
          aria-label="CreditScope home"
        >
          <span className="brand-mark">
            <Layers3 size={23} />
          </span>
          <span className="brand-text">
            Credit<span className="brand-light">Scope</span>
          </span>
        </a>
        <div
          className="workspace"
          onMouseEnter={showTip("Research workspace · Company financial monitor")}
          onMouseLeave={hideTip}
        >
          <div className="workspace-avatar">RC</div>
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
            onMouseEnter={showTip("Power BI & Neon connection details")}
            onMouseLeave={hideTip}
            aria-label="Power BI & connection"
          >
            <ChartColumn size={19} />
            <span className="nav-text">Power BI & connection</span>
          </button>
        </nav>
        <div className="sidebar-bottom">
          <div
            className="source-note"
            onMouseEnter={showTip(
              data?.source === "neon"
                ? "Neon connected (read-only reporting)"
                : data?.source === "snapshot"
                ? "SEC data snapshot preview"
                : "Reporting view"
            )}
            onMouseLeave={hideTip}
          >
            <div className="source-icon">
              <Database size={17} />
            </div>
            <div className="source-note-text">
              <strong>
                {data?.source === "neon"
                  ? "Neon connected"
                  : data?.source === "snapshot"
                  ? "SEC data snapshot"
                  : "Reporting view"}
              </strong>
              <p>
                {data?.source === "neon"
                  ? "Read-only reporting connection"
                  : data?.source === "snapshot"
                  ? "Dated preview"
                  : "Connection pending"}
              </p>
            </div>
          </div>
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
          <div
            className="user"
            onMouseEnter={showTip("Rohit Chitale · Workspace owner")}
            onMouseLeave={hideTip}
          >
            <span className="user-avatar">RC</span>
            <div className="user-text">
              <strong>Rohit Chitale</strong>
              <span>Workspace owner</span>
            </div>
          </div>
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
              className="icon-button"
              onClick={() => setInfo(true)}
              aria-label="Workspace information"
            >
              <CircleHelp size={19} />
            </button>
            <span className="mini-avatar">RC</span>
          </div>
        </header>
        <main>
          <div className="page-heading">
            <div>
              <div className="eyebrow">COMPANY FINANCIAL MONITOR</div>
              <h1>{titles[view]}</h1>
              <p>{subtitles[view]}</p>
            </div>
            <button
              className="button button-white export-button"
              onClick={exportData}
              disabled={!rows.length}
            >
              <ArrowDownToLine size={17} />
              Export data
            </button>
          </div>
          <div
            className={
              "connection-banner " +
              (data?.source === "neon" ? "connected" : "")
            }
          >
            <div>
              <Database size={17} />
              <span>
                <strong>
                  {data?.source === "neon"
                    ? "Live Neon reporting data"
                    : data?.source === "snapshot"
                    ? "SEC snapshot preview"
                    : error
                    ? "Connection unavailable"
                    : "Connecting to Neon"}
                </strong>
                {data?.captured_at ? " · " + data.captured_at.slice(0, 10) : ""}
                <span className="banner-desktop">
                  {data?.source === "neon"
                    ? " · Read-only connection"
                    : " · Connect your database for live data"}
                </span>
              </span>
            </div>
            <button onClick={() => setInfo(true)}>
              {data?.source === "neon" ? "Connection details" : "Connect Neon"}
              <ChevronRight size={15} />
            </button>
          </div>
          <section className="filter-bar" aria-label="Dataset filters">
            <div className="company-picker" ref={pickerRef}>
              <button
                className="company-trigger"
                aria-expanded={picker}
                onClick={() => setPicker(!picker)}
              >
                <Search size={18} />
                <span>
                  {selected.length === 1
                    ? shortName(
                        directory.find((r) => r.cik === selected[0])?.company ||
                          "Selected company"
                      )
                    : selected.length
                    ? `${selected.length} companies selected`
                    : "Search & select companies"}
                </span>
                <span className="selection-count">{activeIds.length}</span>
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
                    {filteredDirectory.length} loaded · SEC universe enabled
                    <button onClick={() => setSelected([])}>
                      Show all companies
                    </button>
                  </div>
                  <div className="picker-list">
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
                          <strong>{shortName(c.company)}</strong>
                          <small>
                            {industryName(c.sic, c.industry, secSectorMap)} · CIK {c.cik}
                          </small>
                        </span>
                      </button>
                    ))}
                    {search.trim().length > 0 && (
                      <>
                        <div className="picker-section-label">
                          {secSearching
                            ? "Searching SEC EDGAR universe…"
                            : `SEC EDGAR universe (${unloadedSecMatches.length} not in Neon)`}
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
                              <small>CIK {m.cik} · Click to ingest to Neon</small>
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
            <label className="select-wrap">
              <span className="sr-only">Industry</span>
              <select
                value={industry}
                onChange={(e) => setIndustry(e.target.value)}
              >
                <option value="all">All industries</option>
                {industries.map((sic) => (
                  <option key={sic} value={sic}>
                    {industryName(sic, all.find((r) => r.sic === sic)?.industry, secSectorMap)}
                  </option>
                ))}
              </select>
              <ChevronDown size={15} />
            </label>
            <div className="year-range">
              <label>
                <span className="sr-only">First fiscal year</span>
                <select
                  value={start}
                  onChange={(e) => {
                    const y = Number(e.target.value);
                    setStart(y);
                    if (y > end) setEnd(y);
                  }}
                >
                  {years.map((y) => (
                    <option key={y}>{y}</option>
                  ))}
                </select>
              </label>
              <span>to</span>
              <label>
                <span className="sr-only">Last fiscal year</span>
                <select
                  value={end}
                  onChange={(e) => {
                    const y = Number(e.target.value);
                    setEnd(y);
                    if (y < start) setStart(y);
                  }}
                >
                  {years.map((y) => (
                    <option key={y}>{y}</option>
                  ))}
                </select>
              </label>
            </div>
            <button className="filter-reset" onClick={reset}>
              Reset
            </button>
            <button
              className={"toggle-pill " + (stripCaptive ? "active" : "")}
              aria-pressed={stripCaptive}
              onClick={() => setStripCaptive((v) => !v)}
              title="Toggle industrial-only liquidity for captive-finance issuers (Ford, GM, PACCAR)"
            >
              <SlidersHorizontal size={14} />
              Strip captive finance
            </button>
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
          </section>
          <div className="context-line">
            <span>
              <span className="context-dot" />
              {latest.length} companies<span className="dot-separator">·</span>
              {rows.length} company-quarters
              <span className="dot-separator">·</span>FY {start}–{end}
            </span>
            <span>USD millions unless stated otherwise</span>
          </div>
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
                {activeJob.status !== "completed" ? (
                  <LoaderCircle className="spin" size={16} />
                ) : activeJob.conclusion === "success" ? (
                  <CircleCheck size={16} color="#1c5b4a" />
                ) : (
                  <TriangleAlert size={16} color="#9e2a2b" />
                )}
                <span>
                  <strong>{activeJob.label}</strong> ·{" "}
                  {activeJob.status.replace("_", " ")}
                  {activeJob.conclusion
                    ? ` (${activeJob.conclusion.replace("_", " ")})`
                    : ""}
                  {activeJob.status === "completed" &&
                    activeJob.conclusion &&
                    activeJob.conclusion !== "success" && (
                      <> — transient GitHub Actions error or failed run; retry or check GitHub Status.</>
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
                {activeJob.html_url && (
                  <a
                    className="source-link"
                    href={activeJob.html_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    GitHub Action
                    <ExternalLink size={13} />
                  </a>
                )}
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
              <h2>Data connection needs attention</h2>
              <p>{error}</p>
              <button className="button button-white" onClick={readData}>
                Try again
              </button>
            </div>
          )}
          {!loading && !error && !rows.length && (
            <div className="empty-panel">
              <Building2 size={30} />
              <h2>No observations match these filters</h2>
              <p>
                Try another industry or fiscal-year range. This dataset follows
                each year’s selected peer group.
              </p>
              <button className="button button-green" onClick={reset}>
                Reset filters
              </button>
            </div>
          )}
          {!loading && !error && rows.length > 0 && (
            <>
              {view === "overview" && (
                <>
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
                  <div className="dashboard-grid">
                    <section className="panel main-chart">
                      <div className="panel-heading">
                        <div>
                          <h2>Financial position over time</h2>
                          <p>Compare reported company-quarter values</p>
                        </div>
                        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                          {availableChartCompanies.length > 8 && (
                            <button
                              type="button"
                              className={"toggle-pill " + (showAllChart ? "active" : "")}
                              onClick={() => setShowAllChart((v) => !v)}
                            >
                              {showAllChart ? `All (${availableChartCompanies.length})` : "First 8"}
                            </button>
                          )}
                          <div className="zoom-controls" role="group" aria-label="Chart Y-axis zoom">
                            <button
                              type="button"
                              className={panMode ? "active" : ""}
                              onClick={() => {
                                setPanMode((p) => {
                                  const next = !p;
                                  if (next && yZoom <= 1) setYZoom(2);
                                  return next;
                                });
                              }}
                              disabled={chartCompanies.length === 0}
                              title="Hand tool — click and drag the chart to pan"
                              aria-label="Toggle hand pan tool"
                              aria-pressed={panMode}
                            >
                              <Hand size={14} />
                            </button>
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
                                    setPanMode(false);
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
                          <label className="select-wrap compact">
                          <span className="sr-only">Chart metric</span>
                          <select
                            value={metric}
                            onChange={(e) => {
                              setMetric(e.target.value as Metric);
                              setYZoom(1);
                              setYPanRatio(0);
                            }}
                          >
                            {Object.entries(metricLabels).map(
                              ([key, label]) => (
                                <option key={key} value={key}>
                                  {label}
                                </option>
                              )
                            )}
                          </select>
                          <ChevronDown size={14} />
                        </label>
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
                              stroke="#e9efec"
                              strokeDasharray="3 4"
                            />
                            <XAxis
                              dataKey="period"
                              tick={{ fontSize: 12, fill: "#7e8986" }}
                              tickLine={false}
                              axisLine={false}
                              minTickGap={55}
                            />
                            <YAxis
                              domain={yDomain}
                              allowDataOverflow={yZoom > 1}
                              tick={{ fontSize: 12, fill: "#7e8986" }}
                              tickLine={false}
                              axisLine={false}
                              tickFormatter={(v) => {
                                const n = Number(v);
                                if (metric === "cash_to_current_debt") {
                                  return yTickMax > 0 && yTickMax < 5 ? n.toFixed(1) : String(Math.round(n * 10) / 10);
                                }
                                if (yZoom > 1 && yTickMax - yTickMin < 6000) {
                                  return Math.abs(n) < 1000
                                    ? "$" + Math.round(n) + "M"
                                    : "$" + (n / 1000).toFixed(1) + "B";
                                }
                                return "$" + (n / 1000).toFixed(0) + "B";
                              }}
                            />
                            <Tooltip filterNull={false}
                              content={({ active, label }) => (
                                <TrendTooltip active={active} metric={metric}
                                  point={chartData.find((point) => point.period === label)}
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
                                    stroke: "#fff",
                                  }}
                                  connectNulls={false}
                                />
                              );
                            })}
                            {showTimeBrush && (
                              <Brush
                                dataKey="period"
                                height={24}
                                stroke="#2c7e68"
                                fill="#f4f7f4"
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
                        Showing {chartCompanies.length} of {availableChartCompanies.length} available company series.
                        {missingChartCompanies > 0 && (
                          <> {missingChartCompanies} {missingChartCompanies === 1 ? "company has" : "companies have"} no reported values for this metric.</>
                        )}
                        {" "}Gaps mark missing disclosures or periods outside the loaded history.
                      </div>
                    </section>
                    <section className="panel attention-panel">
                      <div className="panel-heading">
                        <div>
                          <div className="heading-with-icon">
                            <span className="attention-icon">
                              <Activity size={16} />
                            </span>
                            <h2>Review queue</h2>
                          </div>
                          <p>Signals with the reason attached</p>
                        </div>
                        <button
                          className="icon-button"
                          aria-label="Configure screening thresholds"
                          onClick={() => setSettings(true)}
                        >
                          <SlidersHorizontal size={17} />
                        </button>
                      </div>
                      <div className="queue-items">
                        {alerts.slice(0, 3).map((a) => (
                          <button
                            className="queue-item"
                            key={a.row.cik + a.kind}
                            onClick={() => setFocused(a.row)}
                          >
                            <div className="queue-item-top">
                              <strong>{shortName(a.row.company)}</strong>
                              <span className="signal-tag">Review</span>
                            </div>
                            <p>{a.title}</p>
                            <small>{a.detail}</small>
                            <span className="queue-period">
                              FY {a.row.fiscal_year} · Q{a.row.fiscal_quarter}
                              <ChevronRight size={14} />
                            </span>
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
                  <CompanyTable
                    table={table}
                    rows={all}
                    rules={rules}
                    sort={sort}
                    setSort={setSort}
                    stripCaptive={stripCaptive}
                    secSectorMap={secSectorMap}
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
                            <CartesianGrid vertical={false} stroke="#edf0ef" />
                            <XAxis
                              dataKey="period"
                              tick={{ fontSize: 11, fill: "#7e8986" }}
                              axisLine={false}
                              tickLine={false}
                              minTickGap={50}
                            />
                            <YAxis
                              tick={{ fontSize: 11, fill: "#7e8986" }}
                              axisLine={false}
                              tickLine={false}
                              tickFormatter={(v) =>
                                "$" + (Number(v) / 1000).toFixed(0) + "B"
                              }
                            />
                            <Tooltip filterNull={false}
                              content={({ active, label }) => (
                                <CashFlowTooltip active={active}
                                  point={flowData.find((point) => point.period === label)} />
                              )} />
                            <ReferenceLine y={0} stroke="#dce3df" />
                            <Bar
                              dataKey="ocf"
                              fill="#2c7e68"
                              radius={[3, 3, 0, 0]}
                            />
                            <Bar
                              dataKey="capex"
                              fill="#b6d1c7"
                              radius={[3, 3, 0, 0]}
                            />
                          </BarChart>
                        </ResponsiveContainer>}
                      </div>
                      <div className="chart-legend flow-legend">
                        <span>
                          <i style={{ background: "#2c7e68" }} />
                          Operating cash flow
                        </span>
                        <span>
                          <i style={{ background: "#b6d1c7" }} />
                          Capital spending
                        </span>
                      </div>
                      <div className="panel-footnote">
                        Sums reflect available companies per quarter; hover a bar
                        to see exact reporting coverage.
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
                        onClick={() => setView("quality")}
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
                  <div className="section-callout">
                    <Building2 size={20} />
                    <p>
                      <strong>Your selection controls the analysis.</strong>{" "}
                      Observations exist when a company belonged to that year’s
                      extracted peer group. Adding an arbitrary company is a
                      separate extraction step.
                    </p>
                  </div>
                  <CompanyTable
                    table={table}
                    rows={all}
                    rules={rules}
                    sort={sort}
                    setSort={setSort}
                    stripCaptive={stripCaptive}
                    secSectorMap={secSectorMap}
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
                        {reviewRows.length} flagged rows ·{" "}
                        {rows.length - reviewRows.length} complete rows ·
                        Missing values are never treated as zero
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
                          <th>Evidence</th>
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
                            <td className="review-explanation">{r.review}</td>
                            <td>
                              <SourceLink href={r.filing_url} />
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
          <footer className="page-footer">
            <span>
              <Layers3 size={15} />
              CreditScope<span className="dot-separator">·</span>Evidence behind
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
        <Modal title="Screening rules" close={() => setSettings(false)}>
          <p>
            These rules prioritize review. They do not assign credit ratings or
            determine loan eligibility.
          </p>
          <label className="setting-label">
            Year-over-year cash decline (%)
            <input
              type="number"
              min="1"
              max="100"
              value={rules.cashDecline}
              onChange={(e) =>
                setRules({
                  ...rules,
                  cashDecline: Math.max(
                    1,
                    Math.min(100, Number(e.target.value))
                  ),
                })
              }
            />
          </label>
          <label className="setting-label">
            Cash / current debt below (×)
            <input
              type="number"
              min="0"
              max="20"
              step="0.1"
              value={rules.coverage}
              onChange={(e) =>
                setRules({
                  ...rules,
                  coverage: Math.max(0, Math.min(20, Number(e.target.value))),
                })
              }
            />
          </label>
          <div className="section-callout">
            <Activity size={20} />
            <p>
              Two consecutive quarters of negative operating cash flow also
              trigger review. Missing inputs do not trigger financial signals.
            </p>
          </div>
          <button
            className="button button-green"
            onClick={() => setSettings(false)}
          >
            Apply rules
          </button>
        </Modal>
      )}
      {info && (
        <Modal title="Your data workspace" close={() => setInfo(false)}>
          <div className="modal-source">
            <Database size={22} />
            <div>
              <strong>
                {data?.source === "neon"
                  ? "Connected to Neon"
                  : data?.source === "snapshot"
                  ? "Using the SEC snapshot"
                  : "Neon connection pending"}
              </strong>
              <span>
                {data?.source === "neon"
                  ? "Server-side reporting query"
                  : data?.source === "snapshot"
                  ? "Saved extract from " + data.captured_at
                  : "Server-side reporting connection"}
              </span>
            </div>
          </div>
          <p>
            To read your database, configure <code>NEON_DATABASE_URL</code> as a
            server-side secret for this site and restart the server. Use a role
            with SELECT access to <code>public.v_sector_financials</code>.
          </p>
          <p>
            GitHub Actions secrets do not automatically connect this website to
            Neon. Your connection string is never sent to the browser.
          </p>
          <h3>1. As-is report download</h3>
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
            {pbitAvailable.available ? (
              <a
                className="button button-white"
                href="/api/powerbi/template"
                download={pbitAvailable.filename || "creditscope-report.pbit"}
              >
                <ArrowDownToLine size={15} />
                Download Power BI Report ({pbitAvailable.filename})
              </a>
            ) : (
              <span style={{ fontSize: 12, color: "var(--muted)", alignSelf: "center" }}>
                Power BI Desktop template (<code>.pbit</code>) not bundled yet —
                save one to <code>credit-monitor-web/public/creditscope-report.pbit</code> to
                enable <code>.pbit</code> downloads.
              </span>
            )}
          </div>
          <h3>2. Data file &amp; Power BI connection</h3>
          <p style={{ marginBottom: 8 }}>
            Download raw filtered observations or connect Power BI Desktop
            directly to Neon (<code>public.v_watchlist_financials</code> &amp;{" "}
            <code>public.v_sector_financials</code>):
          </p>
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
            {data?.source === "neon" && (
              <>
                <a
                  className="button button-white"
                  href="/api/powerbi/pbids"
                  download="creditscope-neon.pbids"
                >
                  <ArrowDownToLine size={15} />
                  Power BI connection (.pbids)
                </a>
                <a
                  className="button button-white"
                  href="/api/powerbi/pbids?format=pq"
                  download="creditscope-powerquery.pq"
                >
                  <ArrowDownToLine size={15} />
                  Power Query (.pq)
                </a>
              </>
            )}
          </div>
          <div className="section-callout">
            <TriangleAlert size={20} />
            <p>
              Annual peer group membership is retrospective. Some company
              histories and metrics are incomplete. Every row retains filing
              links and review flags.
            </p>
          </div>
          <a
            className="button button-green"
            href={workflow}
            target="_blank"
            rel="noreferrer"
          >
            Open extraction & load workflow
            <ExternalLink size={16} />
          </a>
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
        const changes = liquidityChanges(focused, all);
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
            <h3>Review signals</h3>
            {signals(focused, all, rules, stripCaptive).map((a) => (
              <div className="detail-signal" key={a.kind}>
                <Activity size={18} />
                <div>
                  <strong>{a.title}</strong>
                  <p>{a.detail}</p>
                </div>
              </div>
            ))}
            {!signals(focused, all, rules, stripCaptive).length && (
              <p>
                No configured financial screening rules triggered on this
                observation.
              </p>
            )}
            <h3>Data mapping & audit queue</h3>
            <p>
              {focused.review ||
                "All tracked metrics are mapped for this observation."}
            </p>
            {auditLoading && (
              <p style={{ fontSize: 12 }}>Loading audit queue evidence…</p>
            )}
            {auditItems.map((item) => (
              <div className="audit-candidate" key={item.field}>
                <strong>{item.field}</strong> · {item.next_step}
                {item.candidates.slice(0, 4).map((c, idx) => (
                  <div key={idx} className="mono" style={{ marginTop: 4 }}>
                    {c.tag} [{c.scope}]: {c.values.join(", ") || "empty"}
                  </div>
                ))}
              </div>
            ))}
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
              >
                <ArrowDownToLine size={15} />
                Export review memo (.md)
              </button>
              <button
                className="button button-white"
                onClick={() => exportMemo(focused, "json")}
              >
                <ArrowDownToLine size={15} />
                Export JSON
              </button>
            </div>
          </Modal>
        );
      })()}
      {ingestOpen && (
        <Modal
          title="Add company or sector"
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
              onClick={() => setIngestTab("sector")}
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
                    onChange={(e) => setChosenCik(e.target.value)}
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
                          <TriangleAlert size={18} color="#9e2a2b" />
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
                            <span className="mono">SIC {s.sic}</span>
                            {isPicked && <Check size={14} color="#1c5b4a" />}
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
                  max={2026}
                  value={ingestStart}
                  onChange={(e) => setIngestStart(Number(e.target.value))}
                />
              </label>
              <label className="ingest-field">
                End fiscal year
                <input
                  type="number"
                  min={2009}
                  max={2026}
                  value={ingestEnd}
                  onChange={(e) => setIngestEnd(Number(e.target.value))}
                />
              </label>
            </div>
            <div className="section-callout">
              <ShieldCheck size={18} />
              <p>
                Dispatches an async Python GitHub Action using server-side{" "}
                <code>GH_TOKEN</code>. All XBRL parsing, <code>Decimal</code>{" "}
                checks, and Neon writes stay in Python.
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
                {ingestSubmitting ? "Dispatching…" : "Dispatch Python workflow"}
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
                Live runs + saved parameters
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
              <a
                className="button button-white"
                style={{ padding: "5px 10px", fontSize: 12 }}
                href={workflow}
                target="_blank"
                rel="noreferrer"
              >
                GitHub Actions
                <ExternalLink size={12} />
              </a>
            </div>
          </div>
          {historyLoading && !workflowHistory.length ? (
            <p className="muted-note">Loading recent GitHub Actions runs…</p>
          ) : !workflowHistory.length ? (
            <p className="muted-note">No recent workflow runs found.</p>
          ) : (
            <div className="history-list">
              {workflowHistory.map((run) => {
                const st = run.status || "queued";
                const conc = run.conclusion;
                const badgeClass =
                  st !== "completed"
                    ? "queued"
                    : conc === "success"
                    ? "ok"
                    : "fail";
                const badgeText =
                  st !== "completed"
                    ? st.replace("_", " ")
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
                      {run.html_url && (
                        <a
                          className="source-link"
                          href={run.html_url}
                          target="_blank"
                          rel="noreferrer"
                        >
                          View run
                          <ExternalLink size={12} />
                        </a>
                      )}
                      {paramEntries.length > 0 && (
                        <button
                          type="button"
                          className="button button-white"
                          style={{ padding: "3px 9px", fontSize: 11 }}
                          onClick={() => rerunWorkflowEntry(run)}
                        >
                          <RefreshCw size={11} />
                          Re-run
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
  metric: Metric;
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
  onFocus,
}: {
  table: Row[];
  rows: Row[];
  rules: Rules;
  sort: string;
  setSort: (s: string) => void;
  stripCaptive: boolean;
  secSectorMap: Record<string, string>;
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
              const count = signals(r, rows, rules, stripCaptive).length;
              const liq = effectiveLiquidity(r, stripCaptive);
              const changes = liquidityChanges(r, rows);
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
                      {count > 0 && (
                        <span className="status-badge amber">
                          <Activity size={12} />
                          {count} signal{count > 1 ? "s" : ""}
                        </span>
                      )}
                      {r.data_status === "review" && (
                        <span className="status-badge neutral">
                          Mapping review
                        </span>
                      )}
                      {!count && r.data_status !== "review" && (
                        <span className="status-badge green">
                          <Check size={12} />
                          No flags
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
