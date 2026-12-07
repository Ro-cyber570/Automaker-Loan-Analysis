import crypto from "node:crypto";

const DEFAULT_REPO = "Ro-cyber570/Automaker-Loan-Analysis";
const BRANCH = "main";

// Server-side in-memory cooldown to enforce max 1 concurrent dispatch per workflow.
const activeDispatches = new Map<string, { request_id: string; started_at: number }>();

function githubConfig() {
  const token = process.env.GH_TOKEN?.trim();
  const repo = (process.env.GITHUB_REPOSITORY || DEFAULT_REPO).trim();
  if (!token) {
    throw new Error("GH_TOKEN is not configured on the server.");
  }
  return { token, repo };
}

async function githubFetch(path: string, init: RequestInit = {}) {
  const { token, repo } = githubConfig();
  const url = `https://api.github.com/repos/${repo}${path}`;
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
  workflowFile: string,
  prefix: string,
  inputs: Record<string, string>
): Promise<{ request_id: string }> {
  if (await hasActiveWorkflowRun(workflowFile)) {
    const err = new Error("An ingestion workflow is already queued or running.");
    (err as Error & { status?: number }).status = 429;
    throw err;
  }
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
    const text = await res.text();
    throw new Error(`GitHub dispatch failed (${res.status}): ${text}`);
  }
  activeDispatches.set(workflowFile, { request_id, started_at: Date.now() });
  return { request_id };
}

export async function findRunByRequestId(requestId: string) {
  const res = await githubFetch(
    `/actions/runs?branch=${BRANCH}&event=workflow_dispatch&per_page=40`
  );
  if (!res.ok) {
    throw new Error(`Unable to inspect GitHub Actions runs (${res.status}).`);
  }
  const data = (await res.json()) as {
    workflow_runs?: Array<{
      id: number;
      name: string;
      display_title: string;
      status: string;
      conclusion: string | null;
      html_url: string;
      created_at: string;
      updated_at: string;
    }>;
  };
  const match = data.workflow_runs?.find(
    (r) => r.display_title === requestId || r.name === requestId
  );
  if (!match) {
    return {
      request_id: requestId,
      status: "queued",
      conclusion: null,
      run_id: null,
      html_url: null,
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
    run_id: match.id,
    html_url: match.html_url,
    updated_at: match.updated_at,
  };
}
