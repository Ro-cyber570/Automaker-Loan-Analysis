"""S&P 500 constituent registry builder with SEC CIK cross-referencing & history preservation."""

from __future__ import annotations

import csv
from datetime import date
import io
from pathlib import Path
import sys
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from sec_client import fetch_cached, fetch_json, get_sec_user_agent

DATAHUB_SP500_CSV = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
SEC_COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"

# Standard SIC ranges / GICS sub-industry rules for specialized financial sectors
BANK_SICS = {"6021", "6022", "6029", "6035", "6036", "6099", "6141", "6153", "6159", "6199", "6211", "6712"}
INSURER_SICS = {"6311", "6321", "6324", "6331", "6351", "6361", "6399", "6411"}
REIT_SICS = {"6798"}
UTILITY_SICS = {"4911", "4922", "4923", "4924", "4931", "4932", "4941"}


def classify_sector_profile(gics_sector: str, gics_sub_industry: str = "", sic: str = "") -> str:
    """Map GICS sector/sub-industry and SEC SIC to a FilingSignal accounting profile."""
    s = (sic or "").strip().zfill(4) if (sic or "").strip().isdigit() else ""
    sub = (gics_sub_industry or "").lower()
    sec = (gics_sector or "").lower()

    if s in BANK_SICS or "bank" in sub or "capital markets" in sub or "consumer finance" in sub:
        return "bank"
    if s in INSURER_SICS or "insurance" in sub:
        return "insurer"
    if s in REIT_SICS or "reit" in sub or "real estate" in sec:
        return "reit"
    if s in UTILITY_SICS or "utilities" in sec:
        return "utility"
    return "industrial"


def normalize_ticker_variants(ticker: str) -> list[str]:
    t = ticker.strip().upper()
    return [t, t.replace(".", "-"), t.replace("-", ".")]


def load_sec_ticker_map(user_agent: str, cache_dir: Path | None = None) -> dict[str, str]:
    """Return mapping of uppercase ticker -> 10-digit zero-padded SEC CIK."""
    payload, _ = fetch_json(
        SEC_COMPANY_TICKERS_URL,
        user_agent=user_agent,
        cache_dir=cache_dir,
        cache_ttl_seconds=86400.0,
    )
    mapping: dict[str, str] = {}
    for entry in payload.values():
        ticker = str(entry.get("ticker") or "").strip().upper()
        cik = str(entry.get("cik_str") or "").strip()
        if ticker and cik.isdigit():
            mapping[ticker] = cik.zfill(10)
    return mapping


def fetch_sp500_constituents(
    *,
    user_agent: str,
    csv_path: Path | None = None,
    cache_dir: Path | None = None,
    snapshot_date: date | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch S&P 500 constituents, cross-reference SEC CIKs, and deduplicate share classes.

    Returns (deduplicated_records, unmatched_rows).
    """
    snap = (snapshot_date or date.today()).isoformat()
    if csv_path is not None and csv_path.exists():
        raw_text = csv_path.read_text(encoding="utf-8")
        provenance = f"local_csv:{csv_path.name}"
    else:
        raw_bytes, _ = fetch_cached(
            DATAHUB_SP500_CSV,
            user_agent=user_agent,
            cache_dir=cache_dir,
            cache_ttl_seconds=86400.0,
        )
        raw_text = raw_bytes.decode("utf-8")
        provenance = f"datahub_sp500:{DATAHUB_SP500_CSV}"

    sec_map = load_sec_ticker_map(user_agent, cache_dir=cache_dir)
    reader = csv.DictReader(io.StringIO(raw_text))

    by_cik: dict[str, dict[str, Any]] = {}
    unmatched: list[dict[str, Any]] = []

    for row in reader:
        ticker = (row.get("Symbol") or row.get("Ticker") or "").strip().upper()
        name = (row.get("Security") or row.get("Name") or "").strip()
        sector = (row.get("GICS Sector") or row.get("Sector") or "").strip()
        sub_ind = (row.get("GICS Sub-Industry") or row.get("Sub-Industry") or "").strip()
        raw_cik = (row.get("CIK") or "").strip()

        cik = raw_cik.zfill(10) if raw_cik.isdigit() else ""
        if not cik:
            for variant in normalize_ticker_variants(ticker):
                if variant in sec_map:
                    cik = sec_map[variant]
                    break
        if not cik:
            unmatched.append({"ticker": ticker, "company": name, "gics_sector": sector})
            continue

        if cik in by_cik:
            existing = by_cik[cik]
            if ticker and ticker != existing["ticker"] and ticker not in existing["alt_tickers"]:
                existing["alt_tickers"].append(ticker)
            continue

        by_cik[cik] = {
            "cik": cik,
            "ticker": ticker,
            "alt_tickers": [],
            "company": name or f"CIK {cik}",
            "gics_sector": sector,
            "gics_sub_industry": sub_ind,
            "sic": "",
            "sector_profile": classify_sector_profile(sector, sub_ind),
            "membership_status": "active",
            "snapshot_date": snap,
            "source_provenance": provenance,
        }

    return list(by_cik.values()), unmatched


def sync_company_registry(
    conn: Any,
    records: list[dict[str, Any]],
    *,
    snapshot_date: date | None = None,
    mark_missing_removed: bool = True,
) -> dict[str, int]:
    """Upsert S&P 500 constituents into company_registry and append immutable history."""
    snap = (snapshot_date or date.today()).isoformat()
    active_ciks = {r["cik"] for r in records}
    upserted = 0
    removed_count = 0

    with conn.cursor() as cur:
        for r in records:
            cur.execute(
                """
                INSERT INTO public.company_registry (
                  cik, ticker, alt_tickers, company, gics_sector, gics_sub_industry,
                  sic, sector_profile, membership_status,
                  first_seen_date, last_seen_date, removed_date, snapshot_date, source_provenance, updated_at
                ) VALUES (
                  %s, %s, %s, %s, %s, %s,
                  %s, %s, 'active',
                  %s::date, %s::date, NULL, %s::date, %s, now()
                )
                ON CONFLICT (cik) DO UPDATE SET
                  ticker = EXCLUDED.ticker,
                  alt_tickers = EXCLUDED.alt_tickers,
                  company = EXCLUDED.company,
                  gics_sector = EXCLUDED.gics_sector,
                  gics_sub_industry = EXCLUDED.gics_sub_industry,
                  sic = COALESCE(NULLIF(EXCLUDED.sic, ''), public.company_registry.sic),
                  sector_profile = EXCLUDED.sector_profile,
                  membership_status = 'active',
                  last_seen_date = EXCLUDED.last_seen_date,
                  removed_date = NULL,
                  snapshot_date = EXCLUDED.snapshot_date,
                  source_provenance = EXCLUDED.source_provenance,
                  updated_at = now()
                """,
                (
                    r["cik"], r["ticker"], r["alt_tickers"], r["company"],
                    r["gics_sector"], r["gics_sub_industry"], r.get("sic", ""),
                    r["sector_profile"], snap, snap, snap, r["source_provenance"],
                ),
            )
            cur.execute(
                """
                INSERT INTO public.company_registry_history (
                  cik, ticker, company, gics_sector, gics_sub_industry,
                  membership_status, snapshot_date, source_provenance
                ) VALUES (%s, %s, %s, %s, %s, 'active', %s::date, %s)
                ON CONFLICT (cik, snapshot_date, membership_status) DO NOTHING
                """,
                (
                    r["cik"], r["ticker"], r["company"],
                    r["gics_sector"], r["gics_sub_industry"],
                    snap, r["source_provenance"],
                ),
            )
            upserted += 1

        if mark_missing_removed and active_ciks:
            cur.execute(
                """
                UPDATE public.company_registry
                   SET membership_status = 'removed',
                       removed_date = %s::date,
                       snapshot_date = %s::date,
                       updated_at = now()
                 WHERE membership_status = 'active'
                   AND NOT (cik = ANY(%s))
                RETURNING cik, ticker, company, gics_sector, gics_sub_industry, source_provenance
                """,
                (snap, snap, list(active_ciks)),
            )
            for cik, ticker, company, gics_sector, gics_sub, prov in cur.fetchall():
                removed_count += 1
                cur.execute(
                    """
                    INSERT INTO public.company_registry_history (
                      cik, ticker, company, gics_sector, gics_sub_industry,
                      membership_status, snapshot_date, source_provenance
                    ) VALUES (%s, %s, %s, %s, %s, 'removed', %s::date, %s)
                    ON CONFLICT (cik, snapshot_date, membership_status) DO NOTHING
                    """,
                    (cik, ticker, company, gics_sector, gics_sub, snap, prov),
                )
    conn.commit()
    return {"upserted": upserted, "removed": removed_count}
