import crypto from "node:crypto";
import fs from "node:fs/promises";
import path from "node:path";

const DEFAULT_REPO = "Ro-cyber570/Automaker-Loan-Analysis";
const BRANCH = "main";
const HISTORY_FILE = path.join(process.cwd(), ".cache", "workflow-history.json");
const RUN_DISCOVERY_WINDOW_MS = 2 * 60 * 1000;
const TRACKED_WORKFLOW_PATHS = new Set([
  ".github/workflows/ingest-company-to-neon.yml",
  ".github/workflows/load-sectors-to-neon.yml",
]);

export type WorkflowHistoryEntry = {
  request_id: string;
  workflow: "ingest-company-to-neon.yml" | "load-sectors-to-neon.yml";
  kind: "company" | "sector";
  label: string;
  params: Record<string, string | number>;
  dispatched_at: string;
  status?: string;
  conclusion?: string | null;
  failure_reason?: string;
  updated_at?: string;
  source?: "dashboard" | "github";
};

// Server-side in-memory cooldown, fallback history, and status cache.
const activeDispatches = new Map<string, { request_id: string; started_at: number }>();
const checkingDispatch = new Set<string>();
let memoryHistory: WorkflowHistoryEntry[] = [];
let cachedActionsStatus: {
  fetchedAt: number;
  status: string;
  description: string;
} | null = null;

export async function getGithubActionsServiceStatus(): Promise<{
  status: string;
  description: string;
}> {
  if (cachedActionsStatus && Date.now() - cachedActionsStatus.fetchedAt < 120_000) {
    return {
      status: cachedActionsStatus.status,
      description: cachedActionsStatus.description,
    };
  }
  try {
    const res = await fetch("https://www.githubstatus.com/api/v2/summary.json", {
      cache: "no-store",
    });
    if (res.ok) {
      const data = (await res.json()) as {
        status?: { description?: string };
        components?: Array<{ name?: string; status?: string }>;
      };
      const actions = data.components?.find(
        (c) => (c.name || "").toLowerCase() === "actions"
      );
      const result = {
        status: actions?.status || "unknown",
        description: data.status?.description || "GitHub Actions",
      };
      cachedActionsStatus = { fetchedAt: Date.now(), ...result };
      return result;
    }
  } catch {
    // Ignore status probe failure
  }
  return { status: "unknown", description: "Status unavailable" };
}

function githubConfig() {
  const token = process.env.GH_TOKEN?.trim();
  const repo = (process.env.GITHUB_REPOSITORY || DEFAULT_REPO).trim();
  if (!token) {
    throw new Error("GH_TOKEN is not configured on the server.");
  }
  return { token, repo };
}

async function readLocalHistory(): Promise<WorkflowHistoryEntry[]> {
  try {
    const raw = await fs.readFile(HISTORY_FILE, "utf8");
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      memoryHistory = parsed;
      return parsed;
    }
  } catch {
    // Missing or unreadable cache file falls back to memoryHistory.
  }
  return memoryHistory;
}

async function saveLocalHistoryEntry(entry: WorkflowHistoryEntry): Promise<void> {
  const existing = await readLocalHistory();
  const next = [
    entry,
    ...existing.filter((item) => item.request_id !== entry.request_id),
  ].slice(0, 30);
  memoryHistory = next;
  try {
    await fs.mkdir(path.dirname(HISTORY_FILE), { recursive: true });
    await fs.writeFile(HISTORY_FILE, JSON.stringify(next, null, 2), "utf8");
  } catch {
    // Ignore write failures in read-only environments.
  }
}

async function githubFetch(apiPath: string, init: RequestInit = {}) {
  const { token, repo } = githubConfig();
  const url = `https://api.github.com/repos/${repo}${apiPath}`;
  const response = await fetch(url, {
    ...init,
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(init.headers || {}),
    },
    cache: "no-store",
  });
  return response;
}

export async function hasActiveWorkflowRun(workflowFile: string): Promise<boolean> {
  const tracked = activeDispatches.get(workflowFile);
  if (tracked && Date.now() - tracked.started_at < 30_000) {
    return true;
  }
  for (const status of ["in_progress", "queued"]) {
    const res = await githubFetch(
      `/actions/workflows/${encodeURIComponent(workflowFile)}/runs?branch=${BRANCH}&status=${status}&per_page=5`
    );
    if (!res.ok) continue;
    const data = (await res.json()) as { workflow_runs?: Array<{ id: number }> };
    if ((data.workflow_runs?.length ?? 0) > 0) return true;
  }
  activeDispatches.delete(workflowFile);
  return false;
}

export async function dispatchWorkflow(
  workflowFile: "ingest-company-to-neon.yml" | "load-sectors-to-neon.yml",
  prefix: string,
  inputs: Record<string, string>,
  meta?: {
    kind: "company" | "sector";
    label: string;
    params: Record<string, string | number>;
  }
): Promise<{ request_id: string }> {
  const busy = Object.assign(new Error("An ingestion workflow is already queued or running."), { status: 429 });
  if (checkingDispatch.has(workflowFile)) throw busy;
  checkingDispatch.add(workflowFile);
  try {
    if (await hasActiveWorkflowRun(workflowFile)) throw busy;
    const request_id = `${prefix} ${crypto.randomUUID()}`;
    const res = await githubFetch(
      `/actions/workflows/${encodeURIComponent(workflowFile)}/dispatches`,
      {
        method: "POST",
        body: JSON.stringify({
          ref: BRANCH,
          inputs: { ...inputs, request_id },
        }),
      }
    );
    if (!res.ok) {
      throw new Error(`Unable to dispatch ingestion (${res.status}).`);
    }
    activeDispatches.set(workflowFile, { request_id, started_at: Date.now() });
    await saveLocalHistoryEntry({
      request_id,
      workflow: workflowFile,
      kind: meta?.kind || (workflowFile.includes("company") ? "company" : "sector"),
      label: meta?.label || request_id,
      params: meta?.params || inputs,
      dispatched_at: new Date().toISOString(),
      status: "queued",
      conclusion: null,
      source: "dashboard",
    });
    return { request_id };
  } finally {
    checkingDispatch.delete(workflowFile);
  }
}

type GithubRunItem = {
  id: number;
  run_attempt?: number;
  name: string;
  display_title: string;
  path?: string;
  status: string;
  conclusion: string | null;
  created_at: string;
  updated_at: string;
};

const failureStages = new Map([
  ["Set up job", "The workflow runner could not start."],
  ["Run Python pipeline tests", "The pipeline tests failed before ingestion started."],
  ["Fetch SEC companyfacts and upsert to Neon", "The company ingestion step failed while retrieving SEC data or saving it to the database."],
  ["Reuse or extract the requested dataset, validate and load", "The sector ingestion step failed while obtaining, validating, or loading the dataset."],
]);
const failureReasons = new Map<string, Promise<string>>();
const unknownFailure = "The workflow failed. The failing stage could not be identified.";

async function getFailureReason(run: GithubRunItem): Promise<string | undefined> {
  if (run.status !== "completed") return;
  if (run.conclusion === "cancelled") return "The workflow was cancelled before it finished.";
  if (run.conclusion === "timed_out") return "The workflow exceeded its time limit.";
  if (run.conclusion === "startup_failure") return "The workflow could not start."
  if (run.conclusion !== "failure") return;

  const attempt = run.run_attempt ?? 1;
  const key = `${run.id}:${attempt}`;
  const cached = failureReasons.get(key);
  if (cached) return cached;

  const reason = (async () => {
    try {
      const res = await githubFetch(`/actions/runs/${run.id}/attempts/${attempt}/jobs?per_page=100`, {
        signal: AbortSignal.timeout(3000),
      });
      if (res.ok) {
        const data = (await res.json()) as {
          jobs?: Array<{ steps?: Array<{ name: string; conclusion: string }> }>;
        };
        const failed = data.jobs?.flatMap((job) => job.steps ?? [])
          .find((step) => step.conclusion === "failure");
        return failureStages.get(failed?.name ?? "") ?? unknownFailure;
      }
    } catch {
      // Preserve the run status when GitHub job details are unavailable.
    }
    failureReasons.delete(key);
    return unknownFailure;
  })();
  failureReasons.set(key, reason);
  if (failureReasons.size > 50) {
    const oldest = failureReasons.keys().next().value;
    if (oldest !== undefined) failureReasons.delete(oldest);
  }
  return reason;
}

export async function findRunByRequestId(requestId: string) {
  const res = await githubFetch(
    `/actions/runs?branch=${BRANCH}&event=workflow_dispatch&per_page=40`
  );
  if (!res.ok) {
    throw new Error(`Unable to inspect GitHub Actions runs (${res.status}).`);
  }
  const data = (await res.json()) as { workflow_runs?: GithubRunItem[] };
  const match = data.workflow_runs?.find(
    (r) => r.display_title === requestId || r.name === requestId
  );
  if (!match) {
    const entry = (await readLocalHistory()).find((r) => r.request_id === requestId);
    return {
      request_id: requestId,
      status: entry && Date.now() - Date.parse(entry.dispatched_at) < RUN_DISCOVERY_WINDOW_MS ? "queued" : "unconfirmed",
      conclusion: null,
    };
  }
  if (match.status === "completed") {
    for (const [k, v] of activeDispatches.entries()) {
      if (v.request_id === requestId) activeDispatches.delete(k);
    }
  }
  return {
    request_id: requestId,
    status: match.status,
    conclusion: match.conclusion,
    failure_reason: await getFailureReason(match),
    updated_at: match.updated_at,
  };
}

export async function listWorkflowHistory(): Promise<{
  runs: WorkflowHistoryEntry[];
  activeRun: WorkflowHistoryEntry | null;
  latestRun: WorkflowHistoryEntry | null;
  actionsStatus: { status: string; description: string };
}> {
  const local = await readLocalHistory();
  let ghRuns: GithubRunItem[] = [];
  let githubAvailable = false;
  const actionsStatusPromise = getGithubActionsServiceStatus();
  try {
    const res = await githubFetch(
      `/actions/runs?branch=${BRANCH}&event=workflow_dispatch&per_page=25`
    );
    if (res.ok) {
      const payload = (await res.json()) as { workflow_runs?: GithubRunItem[] };
      githubAvailable = true;
      ghRuns = (payload.workflow_runs || []).filter(
        (r) => !r.path || TRACKED_WORKFLOW_PATHS.has(r.path)
      );
    }
  } catch {
    // Return local history if GitHub API is temporarily unreachable.
  }

  const matchedGhIds = new Set<number>();
  const runsByRequest = new Map<string, GithubRunItem>();
  const merged: WorkflowHistoryEntry[] = local.map((entry) => {
    const match = ghRuns.find(
      (r) => r.display_title === entry.request_id || r.name === entry.request_id
    );
    if (!match) {
      if (entry.status === "completed") return entry;
      if (githubAvailable && Date.now() - Date.parse(entry.dispatched_at) < RUN_DISCOVERY_WINDOW_MS) return entry;
      return { ...entry, status: githubAvailable ? "unconfirmed" : "status_unavailable" };
    }
    matchedGhIds.add(match.id);
    runsByRequest.set(entry.request_id, match);
    if (match.status === "completed") {
      for (const [k, v] of activeDispatches.entries()) {
        if (v.request_id === entry.request_id) activeDispatches.delete(k);
      }
    }
    return {
      ...entry,
      status: match.status,
      conclusion: match.conclusion,
      updated_at: match.updated_at,
    };
  });

  for (const r of ghRuns) {
    if (matchedGhIds.has(r.id)) continue;
    const isCompany = (r.path || "").includes("ingest-company");
    const requestId = `github-${crypto.createHash("sha256").update(String(r.id)).digest("hex")}`;
    runsByRequest.set(requestId, r);
    merged.push({
      request_id: requestId,
      workflow: isCompany ? "ingest-company-to-neon.yml" : "load-sectors-to-neon.yml",
      kind: isCompany ? "company" : "sector",
      label: isCompany ? "Company ingestion" : "Sector ingestion",
      params: {},
      dispatched_at: r.created_at,
      status: r.status,
      conclusion: r.conclusion,
      updated_at: r.updated_at,
      source: "github",
    });
  }

  merged.sort((a, b) => b.dispatched_at.localeCompare(a.dispatched_at));
  const runs = await Promise.all(merged.slice(0, 20).map(async (entry) => {
    const run = runsByRequest.get(entry.request_id);
    return {
      request_id: entry.request_id,
      workflow: entry.workflow,
      kind: entry.kind,
      label: entry.label,
      params: entry.params,
      dispatched_at: entry.dispatched_at,
      status: entry.status,
      conclusion: entry.conclusion,
      failure_reason: run ? await getFailureReason(run) : undefined,
      updated_at: entry.updated_at,
      source: entry.source,
    };
  }));
  const activeRun =
    runs.find((r) => r.status && !["completed", "unconfirmed", "status_unavailable"].includes(r.status)) || null;
  const latestRun = runs[0] || null;
  const actionsStatus = await actionsStatusPromise;
  return { runs, activeRun, latestRun, actionsStatus };
}
