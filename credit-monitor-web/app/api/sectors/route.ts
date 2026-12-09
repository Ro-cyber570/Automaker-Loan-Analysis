export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export type SectorEntry = {
  sic: string;
  office: string;
  title: string;
};

let cachedSectors: { fetchedAt: number; items: SectorEntry[] } | null = null;

function decodeHtml(value: string): string {
  return value
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&nbsp;/gi, " ")
    .replace(/<[^>]+>/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function formatSectorTitle(raw: string): string {
  const minor = new Set(["and", "of", "or", "for", "in", "on", "the", "ex"]);
  return raw
    .toLowerCase()
    .split(/(\s+|\/|-)/)
    .map((part, idx) => {
      if (!/[a-z]/.test(part)) return part;
      if (part === "nec" || part === "n.e.c.") return "NEC";
      if (idx > 0 && minor.has(part)) return part;
      return part[0].toUpperCase() + part.slice(1);
    })
    .join("");
}

async function loadSecSectors(): Promise<SectorEntry[]> {
  if (cachedSectors && Date.now() - cachedSectors.fetchedAt < 24 * 60 * 60 * 1000) {
    return cachedSectors.items;
  }
  const agent = process.env.SEC_USER_AGENT?.trim();
  if (agent && agent.includes("@")) {
    try {
      const res = await fetch(
        "https://www.sec.gov/search-filings/standard-industrial-classification-sic-code-list",
        {
          headers: { "User-Agent": agent, Accept: "text/html" },
          cache: "no-store",
          signal: AbortSignal.timeout(8000),
        }
      );
      if (res.ok) {
        const html = await res.text();
        const items: SectorEntry[] = [];
        const seen = new Set<string>();
        const rowRe = /<tr\b[^>]*>([\s\S]*?)<\/tr>/gi;
        const cellRe = /<td\b[^>]*>([\s\S]*?)<\/td>/gi;
        let rowMatch: RegExpExecArray | null;
        while ((rowMatch = rowRe.exec(html)) !== null) {
          const cells: string[] = [];
          let cellMatch: RegExpExecArray | null;
          cellRe.lastIndex = 0;
          while ((cellMatch = cellRe.exec(rowMatch[1])) !== null) {
            cells.push(decodeHtml(cellMatch[1]));
          }
          if (cells.length >= 3 && /^\d{3,4}$/.test(cells[0])) {
            const sic = cells[0].padStart(4, "0");
            if (!seen.has(sic)) {
              seen.add(sic);
              items.push({
                sic,
                office: cells[1] || "SEC Division of Corporation Finance",
                title: formatSectorTitle(cells[2]),
              });
            }
          }
        }
        if (items.length > 0) {
          items.sort((a, b) => a.title.localeCompare(b.title));
          cachedSectors = { fetchedAt: Date.now(), items };
          return items;
        }
      }
    } catch {
      // A previously fetched SEC directory can still be searched during an outage.
    }
  }
  return cachedSectors?.items ?? [];
}

export async function GET(request: Request) {
  const url = new URL(request.url);
  const q = (url.searchParams.get("q") || "").trim().toLowerCase();
  const items = await loadSecSectors();
  if (!items.length) {
    return Response.json({ error: "The live SEC industry directory is unavailable. Check SEC_USER_AGENT and outbound SEC access on the server." },
      { status: 503, headers });
  }

  if (!q) {
    return Response.json({ items, source: "sec" }, { headers });
  }

  const scored: Array<{ score: number; item: SectorEntry }> = [];
  for (const item of items) {
    const title = item.title.toLowerCase();
    const office = item.office.toLowerCase();
    let score = 0;
    if (item.sic === q.padStart(4, "0") || title === q) score = 100;
    else if (title.startsWith(q)) score = 80;
    else if (title.includes(q)) score = 60;
    else if (office.includes(q)) score = 40;
    else if (item.sic.includes(q)) score = 20;
    if (score > 0) scored.push({ score, item });
  }
  scored.sort((a, b) => b.score - a.score || a.item.title.localeCompare(b.item.title));
  return Response.json(
    { items: scored.slice(0, 30).map((s) => s.item), source: "sec" },
    { headers }
  );
}
