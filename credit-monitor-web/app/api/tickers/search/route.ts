import snapshot from "../../../../lib/sec-snapshot.json" with { type: "json" };

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

type TickerEntry = { cik: string; ticker: string; title: string; sic?: string };

let cachedTickers: { fetchedAt: number; items: TickerEntry[] } | null = null;

async function loadSecTickers(): Promise<TickerEntry[]> {
  if (cachedTickers && Date.now() - cachedTickers.fetchedAt < 6 * 60 * 60 * 1000) {
    return cachedTickers.items;
  }
  const agent = process.env.SEC_USER_AGENT?.trim();
  if (agent && agent.includes("@")) {
    try {
      const res = await fetch("https://www.sec.gov/files/company_tickers.json", {
        headers: { "User-Agent": agent, Accept: "application/json" },
        cache: "no-store",
      });
      if (res.ok) {
        const raw = (await res.json()) as Record<
          string,
          { cik_str: number; ticker: string; title: string }
        >;
        const items = Object.values(raw).map((entry) => ({
          cik: String(entry.cik_str).padStart(10, "0"),
          ticker: String(entry.ticker || ""),
          title: String(entry.title || ""),
        }));
        cachedTickers = { fetchedAt: Date.now(), items };
        return items;
      }
    } catch {
      // Fall back to snapshot companies when offline or rate-limited
    }
  }
  const seen = new Map<string, TickerEntry>();
  for (const row of snapshot.rows as Array<{ cik: string; company: string; sic: string }>) {
    if (!seen.has(row.cik)) {
      seen.set(row.cik, { cik: row.cik, ticker: "", title: row.company, sic: row.sic });
    }
  }
  return [...seen.values()];
}

export async function GET(request: Request) {
  const url = new URL(request.url);
  const q = (url.searchParams.get("q") || "").trim().toUpperCase();
  const cikLookup = (url.searchParams.get("cik") || "").trim();

  if (cikLookup && /^\d{1,10}$/.test(cikLookup)) {
    const padded = cikLookup.padStart(10, "0");
    const agent = process.env.SEC_USER_AGENT?.trim();
    if (agent && agent.includes("@")) {
      try {
        const res = await fetch(`https://data.sec.gov/submissions/CIK${padded}.json`, {
          headers: { "User-Agent": agent, Accept: "application/json" },
          cache: "no-store",
        });
        if (res.ok) {
          const sub = (await res.json()) as {
            name?: string;
            sic?: string;
            sicDescription?: string;
            tickers?: string[];
            filings?: {
              recent?: {
                form?: string[];
                filingDate?: string[];
                reportDate?: string[];
              };
            };
          };
          const recent = sub.filings?.recent;
          const forms = recent?.form || [];
          const filingDates = recent?.filingDate || [];
          const reportDates = recent?.reportDate || [];
          const periodicYears: number[] = [];
          for (let i = 0; i < forms.length; i++) {
            if (forms[i] === "10-Q" || forms[i] === "10-K") {
              const yr = Number(String(reportDates[i] || "").slice(0, 4));
              if (Number.isInteger(yr) && yr >= 1990) periodicYears.push(yr);
            }
          }
          periodicYears.sort((a, b) => a - b);
          const hasPeriodic = periodicYears.length > 0;
          const earliestYear = hasPeriodic ? periodicYears[0] : null;
          const latestYear = hasPeriodic ? periodicYears[periodicYears.length - 1] : null;
          const latestForm = forms[0] || "";
          const latestFilingDate = filingDates[0] || "";
          const companyLabel = sub.name || `CIK ${padded}`;
          const notice = !hasPeriodic
            ? `${companyLabel} has no 10-Q or 10-K filings disclosed to the SEC yet${
                latestForm ? ` (latest SEC filing: ${latestForm} on ${latestFilingDate})` : ""
              }. Quarterly financial data will be available after its first 10-Q or 10-K.`
            : `SEC 10-Q/10-K disclosures for ${companyLabel} cover ${earliestYear}–${latestYear}. Getting data as far back as SEC has disclosed.`;
          return Response.json(
            {
              cik: padded,
              title: sub.name || "",
              sic: sub.sic ? String(sub.sic).padStart(4, "0") : "",
              industry: sub.sicDescription || "",
              tickers: sub.tickers || [],
              has_periodic_filings: hasPeriodic,
              earliest_report_year: earliestYear,
              latest_report_year: latestYear,
              latest_form: latestForm,
              latest_filing_date: latestFilingDate,
              notice,
            },
            { headers }
          );
        }
      } catch {
        // Fall through
      }
    }
    return Response.json({ cik: padded, sic: "", industry: "" }, { headers });
  }

  if (q.length < 1) {
    return Response.json({ items: [] }, { headers });
  }
  const items = await loadSecTickers();
  const qNoZeros = q.replace(/^0+/, "");
  const scored: Array<{ score: number; item: TickerEntry }> = [];
  for (const item of items) {
    const t = item.ticker.toUpperCase();
    const title = item.title.toUpperCase();
    let score = 0;
    if (t === q || (qNoZeros && item.cik.replace(/^0+/, "") === qNoZeros)) score = 100;
    else if (t.startsWith(q)) score = 80;
    else if (title.startsWith(q)) score = 60;
    else if (title.includes(q)) score = 40;
    else if (item.cik.endsWith(q)) score = 20;
    if (score > 0) scored.push({ score, item });
  }
  scored.sort(
    (a, b) =>
      b.score - a.score ||
      a.item.ticker.length - b.item.ticker.length ||
      a.item.title.localeCompare(b.item.title)
  );
  const seenCiks = new Set<string>();
  const matches: TickerEntry[] = [];
  for (const s of scored) {
    if (seenCiks.has(s.item.cik)) continue;
    seenCiks.add(s.item.cik);
    matches.push(s.item);
    if (matches.length >= 15) break;
  }
  return Response.json(
    { items: matches, universe: cachedTickers ? "sec" : "snapshot" },
    { headers }
  );
}
