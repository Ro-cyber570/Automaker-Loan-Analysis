/**
 * Utilities for persisting shareable UI navigation state in URL query parameters
 * and ephemeral UI state (scroll positions, expanded panels) in sessionStorage.
 */

export function readUrlParams(): URLSearchParams {
  if (typeof window === "undefined") return new URLSearchParams();
  return new URLSearchParams(window.location.search);
}

/**
 * Update URL query parameters without triggering a Next.js full-page reload.
 * Keys mapped to null, undefined, or empty string are deleted.
 */
export function writeUrlParams(
  updates: Record<string, string | number | null | undefined>,
  options: { replace?: boolean } = {}
): boolean {
  if (typeof window === "undefined") return false;
  const params = new URLSearchParams(window.location.search);
  for (const [key, value] of Object.entries(updates)) {
    if (value === null || value === undefined || value === "") {
      params.delete(key);
    } else {
      params.set(key, String(value));
    }
  }
  const nextSearch = params.toString();
  const currentSearch = window.location.search.replace(/^\?/, "");
  if (nextSearch === currentSearch) return false;

  const nextUrl =
    window.location.pathname +
    (nextSearch ? `?${nextSearch}` : "") +
    window.location.hash;

  if (options.replace) {
    window.history.replaceState(window.history.state, "", nextUrl);
  } else {
    window.history.pushState(window.history.state, "", nextUrl);
  }
  return true;
}

export function readSessionJson<T>(key: string, fallback: T): T {
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.sessionStorage.getItem(key);
    if (raw === null) return fallback;
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

export function writeSessionJson(key: string, value: unknown): void {
  if (typeof window === "undefined") return;
  try {
    if (value === undefined || value === null) {
      window.sessionStorage.removeItem(key);
    } else {
      window.sessionStorage.setItem(key, JSON.stringify(value));
    }
  } catch {
    // Ignore quota or private-browsing storage errors.
  }
}

export function saveScrollPosition(key: string, element?: HTMLElement | null): void {
  if (typeof window === "undefined") return;
  const top = element ? element.scrollTop : window.scrollY;
  writeSessionJson(key, Math.max(0, Math.round(top)));
}

export function restoreScrollPosition(
  key: string,
  element?: HTMLElement | null
): () => void {
  if (typeof window === "undefined") return () => {};
  const saved = readSessionJson<number | null>(key, null);
  if (typeof saved !== "number" || !Number.isFinite(saved) || saved < 0) {
    return () => {};
  }
  const rafId = window.requestAnimationFrame(() => {
    if (element) {
      element.scrollTop = saved;
    } else {
      window.scrollTo({ top: saved, behavior: "auto" });
    }
  });
  return () => window.cancelAnimationFrame(rafId);
}
