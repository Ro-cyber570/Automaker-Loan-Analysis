"""S&P 500 historical bulk ingestion, sector-aware validation, Parquet storage, and DuckDB analytics."""

from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import sys
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ingest_company as ic
import load_sector_data as loader
from sec_client import DEFAULT_CACHE_DIR, fetch_json
import sector_financials as sf
from sp500_registry import classify_sector_profile


def apply_sector_profile_rules(
    rows: list[dict[str, Any]],
    audit_items: list[dict[str, Any]],
    sector_profile: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Avoid forcing industrial debt/working-capital/capex metrics onto banks & insurers."""
    if sector_profile not in ("bank", "insurer"):
        return rows, audit_items

    filtered_audit = [
        item for item in audit_items
        if item.get("field") not in ("current_debt_usd_m", "capex_ytd_usd_m")
    ]
    for row in rows:
        if row.get("current_debt_usd_m") is None:
            row["debt_basis"] = "not_applicable_financial_sector"
        if row.get("capex_ytd_usd_m") is None:
            row["capex_basis"] = "not_applicable_financial_sector"
        if row.get("cash_usd_m") is not None and row.get("ocf_ytd_usd_m") is not None:
            row["data_status"] = "complete"
            row["review"] = ""
    return rows, filtered_audit


def extract_raw_xbrl_facts(
    cik: str,
    companyfacts: dict[str, Any],
    *,
    start_year: int,
    end_year: int,
) -> list[dict[str, Any]]:
    """Normalize raw SEC companyfacts JSON into tabular records for partitioned Parquet."""
    norm_cik = cik.zfill(10)
    facts_root = companyfacts.get("facts", {})
    out: list[dict[str, Any]] = []
    for taxonomy, concepts in facts_root.items():
        if not isinstance(concepts, dict):
            continue
        for concept, meta in concepts.items():
            units = meta.get("units", {})
            for unit, items in units.items():
                for item in items:
                    end_dt = str(item.get("end") or "")
                    if len(end_dt) < 4 or not end_dt[:4].isdigit():
                        continue
                    yr = int(end_dt[:4])
                    if yr < start_year - 1 or yr > end_year + 1:
                        continue
                    form = str(item.get("form") or "")
                    if form not in ("10-K", "10-Q", "10-K/A", "10-Q/A"):
                        continue
                    val = item.get("val")
                    if val is None:
                        continue
                    try:
                        fval = float(val)
                    except (TypeError, ValueError):
                        continue
                    out.append({
                        "cik": norm_cik,
                        "accession": str(item.get("accn") or ""),
                        "taxonomy": taxonomy,
                        "concept": concept,
                        "unit": unit,
                        "value": fval,
                        "start_date": str(item.get("start") or ""),
                        "end_date": end_dt,
                        "filed": str(item.get("filed") or ""),
                        "form": form,
                        "fiscal_year": yr,
                        "fp": str(item.get("fp") or ""),
                        "frame": str(item.get("frame") or ""),
                    })
    return out


def write_partitioned_parquet(
    records: list[dict[str, Any]],
    base_dir: Path,
    *,
    partition_col: str = "fiscal_year",
    compression: str = "zstd",
) -> int:
    """Write records into partitioned Parquet files (<base_dir>/<partition_col>=<val>/part.parquet)."""
    if not records:
        return 0
    import pyarrow as pa
    import pyarrow.parquet as pq

    grouped: dict[Any, list[dict[str, Any]]] = {}
    for rec in records:
        grouped.setdefault(rec.get(partition_col, 0), []).append(rec)

    written = 0
    for pval, group in grouped.items():
        part_dir = base_dir / f"{partition_col}={pval}"
        part_dir.mkdir(parents=True, exist_ok=True)
        cik = str(group[0].get("cik") or "batch")
        out_path = part_dir / f"{cik}.parquet"
        # Convert any Decimal values to float/str for Arrow compatibility
        clean = []
        for row in group:
            clean_row = {}
            for k, v in row.items():
                if hasattr(v, "as_tuple"):  # Decimal
                    clean_row[k] = float(v)
                else:
                    clean_row[k] = v
            clean.append(clean_row)
        table = pa.Table.from_pylist(clean)
        pq.write_table(table, out_path, compression=compression)
        written += len(clean)
    return written


def route_genuine_exceptions(
    conn: Any,
    audit_items: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    *,
    sector_profile: str,
    run_id: int,
) -> int:
    """Route only genuine unresolved industrial/non-exempt exceptions to public.exceptions (no Groq calls)."""
    if sector_profile in ("bank", "insurer") or not audit_items:
        return 0
    row_by_acc = {r["accession"]: r for r in rows}
    routed = 0
    with conn.cursor() as cur:
        for item in audit_items:
            field = item.get("field")
            if field not in ("current_debt_usd_m", "capex_ytd_usd_m"):
                continue
            r = row_by_acc.get(item["accession"])
            if not r:
                continue
            cur.execute(
                """
                INSERT INTO public.exceptions (
                  cik, accession, fiscal_year, fiscal_quarter, period_end,
                  metric, scope, source_run_id, source_mode, investigation_status
                ) VALUES (%s, %s, %s, %s, %s, %s, 'consolidated', %s, 'company_ingest', 'open')
                ON CONFLICT (cik, accession, period_end, metric, scope) DO NOTHING
                """,
                (
                    r["cik"], r["accession"], r["fiscal_year"], r["fiscal_quarter"],
                    r["period_end"], field, run_id,
                ),
            )
            routed += cur.rowcount
    conn.commit()
    return routed


def _norm_company_tokens(name: str) -> set[str]:
    stop = {"inc", "corp", "corporation", "co", "company", "holdings", "holding", "plc", "ltd", "llc", "sa", "nv", "group", "the", "of", "and"}
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in (name or ""))
    return {t for t in cleaned.split() if t and t not in stop}


def is_verified_predecessor(current_sub: dict[str, Any], pred_sub: dict[str, Any]) -> bool:
    """Require independent SEC corporate-identity evidence before merging predecessor filings.

    Rejects filing agents / financial printers (e.g. DFIN, Workiva) whose CIKs appear in accession prefixes.
    """
    if (pred_sub.get("entityType") or "").lower() != "operating":
        return False

    c_ein = str(current_sub.get("ein") or "").strip()
    p_ein = str(pred_sub.get("ein") or "").strip()
    if c_ein and p_ein and c_ein != "000000000" and c_ein == p_ein:
        return True

    c_tickers = {str(t).upper() for t in (current_sub.get("tickers") or []) if t}
    p_tickers = {str(t).upper() for t in (pred_sub.get("tickers") or []) if t}
    if c_tickers & p_tickers:
        return True

    c_sic = str(current_sub.get("sic") or "").strip()
    p_sic = str(pred_sub.get("sic") or "").strip()
    if not c_sic or c_sic != p_sic:
        return False

    c_tokens = _norm_company_tokens(current_sub.get("name", ""))
    p_tokens = _norm_company_tokens(pred_sub.get("name", ""))
    for fn in (current_sub.get("formerNames") or []):
        c_tokens |= _norm_company_tokens(fn.get("name", "") if isinstance(fn, dict) else str(fn))
    for fn in (pred_sub.get("formerNames") or []):
        p_tokens |= _norm_company_tokens(fn.get("name", "") if isinstance(fn, dict) else str(fn))

    if c_tokens & p_tokens:
        return True
    return any(
        len(ct) >= 4 and len(pt) >= 4 and (ct.startswith(pt) or pt.startswith(ct))
        for ct in c_tokens for pt in p_tokens
    )


def build_companyfacts_from_edgar_filings(
    cik: str,
    submissions: dict[str, Any],
    *,
    user_agent: str,
    start_year: int,
    end_year: int,
    cache_dir: Path,
    stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Fallback when SEC companyfacts/CIK*.json returns 404: parse XBRL instance XMLs from EDGAR Archives."""
    from urllib.error import HTTPError
    import xml.etree.ElementTree as ET
    from sec_client import fetch_cached

    norm_cik = cik.zfill(10)
    int_cik = str(int(norm_cik))
    filings = [
        f for f in ic._extract_recent_filings(submissions)
        if start_year - 1 <= int(f["period_end"][:4]) <= end_year
    ]
    facts: dict[str, dict[str, Any]] = {"us-gaap": {}, "dei": {}}

    for f in filings:
        accn = f["accession"]
        acc_nodash = accn.replace("-", "")
        base_url = f"https://www.sec.gov/Archives/edgar/data/{int_cik}/{acc_nodash}"
        try:
            idx, _ = fetch_json(
                f"{base_url}/index.json",
                user_agent=user_agent,
                cache_dir=cache_dir,
                cache_ttl_seconds=86400.0,
                stats=stats,
            )
        except HTTPError:
            continue

        items = [it.get("name", "") for it in idx.get("directory", {}).get("item", [])]
        xml_name = next((n for n in items if n.endswith("_htm.xml")), None)
        if not xml_name:
            xml_name = next(
                (n for n in items if n.endswith(".xml") and not n.startswith("R") and n not in ("FilingSummary.xml", "MetaLinks.xml") and "cal" not in n and "def" not in n and "lab" not in n and "pre" not in n),
                None,
            )
        if not xml_name:
            continue

        try:
            raw_xml, _ = fetch_cached(
                f"{base_url}/{xml_name}",
                user_agent=user_agent,
                cache_dir=cache_dir,
                cache_ttl_seconds=86400.0,
                stats=stats,
            )
            root = ET.fromstring(raw_xml)
        except Exception:
            continue

        # Parse XBRL contexts (undimensioned only, matching sector_financials/companyfacts consolidated scope)
        contexts: dict[str, tuple[str, str]] = {}
        units_map: dict[str, str] = {}
        for elem in root:
            tag_local = elem.tag.rsplit("}", 1)[-1]
            if tag_local == "context":
                cid = elem.attrib.get("id", "")
                has_dim = False
                start_dt = ""
                end_dt = ""
                for child in elem:
                    cl = child.tag.rsplit("}", 1)[-1]
                    if cl == "entity":
                        for sub in child:
                            if sub.tag.rsplit("}", 1)[-1] == "segment":
                                has_dim = True
                    elif cl == "period":
                        for sub in child:
                            sl = sub.tag.rsplit("}", 1)[-1]
                            if sl == "startDate" and sub.text:
                                start_dt = sub.text.strip()
                            elif sl in ("endDate", "instant") and sub.text:
                                end_dt = sub.text.strip()
                if cid and not has_dim and end_dt:
                    contexts[cid] = (start_dt, end_dt)
            elif tag_local == "unit":
                uid = elem.attrib.get("id", "")
                measures = [m.text.strip() for m in elem.iter() if m.tag.rsplit("}", 1)[-1] == "measure" and m.text]
                if uid and measures:
                    units_map[uid] = measures[0].split(":")[-1]

        for elem in root:
            if "}" not in elem.tag:
                continue
            ns, local = elem.tag[1:].split("}", 1)
            if "us-gaap" in ns:
                tax = "us-gaap"
            elif "dei" in ns:
                tax = "dei"
            else:
                continue
            cid = elem.attrib.get("contextRef", "")
            if cid not in contexts:
                continue
            start_dt, end_dt = contexts[cid]
            text = (elem.text or "").strip()
            if not text:
                continue
            if tax == "us-gaap":
                try:
                    val: Any = float(text)
                except ValueError:
                    continue
                unit = units_map.get(elem.attrib.get("unitRef", ""), "USD")
            else:
                val = int(text) if text.isdigit() else text
                unit = "pure"

            entry = {
                "accn": accn,
                "end": end_dt,
                "filed": f["filing_date"],
                "form": f["form"],
                "val": val,
            }
            if start_dt:
                entry["start"] = start_dt
            facts[tax].setdefault(local, {"units": {}})["units"].setdefault(unit, []).append(entry)

    return {"cik": int(norm_cik), "entityName": submissions.get("name", ""), "facts": facts}


def discover_predecessor_ciks(submissions: dict[str, Any], current_cik: str) -> list[str]:
    """Identify predecessor SEC registrant CIKs referenced in a holding company's filing accessions."""
    norm = current_cik.zfill(10)
    preds: list[str] = []
    seen = {norm}
    for f in ic._extract_recent_filings(submissions):
        accn = str(f.get("accession") or "")
        if len(accn) >= 10 and accn[:10].isdigit():
            cand = accn[:10]
            if cand not in seen:
                seen.add(cand)
                preds.append(cand)
    return preds


def _fetch_submissions_with_archives(
    cik: str,
    *,
    user_agent: str,
    start_year: int,
    cache_dir: Path,
    stats: dict[str, int] | None,
) -> dict[str, Any]:
    norm_cik = cik.zfill(10)
    submissions, _ = fetch_json(
        f"https://data.sec.gov/submissions/CIK{norm_cik}.json",
        user_agent=user_agent,
        cache_dir=cache_dir,
        cache_ttl_seconds=3600.0,
        stats=stats,
    )
    for meta in submissions.get("filings", {}).get("files", []):
        name = meta.get("name", "")
        filing_to = str(meta.get("filingTo") or "")
        to_year = int(filing_to[:4]) if filing_to[:4].isdigit() else None
        if not name or (to_year is not None and to_year < start_year - 1):
            continue
        arch, _ = fetch_json(
            f"https://data.sec.gov/submissions/{name}",
            user_agent=user_agent,
            cache_dir=cache_dir,
            cache_ttl_seconds=86400.0,
            stats=stats,
        )
        submissions.setdefault("filings", {}).setdefault("archived_payloads", []).append(arch)
    return submissions


def ingest_sp500_company(
    conn_dsn: str,
    *,
    cik: str,
    user_agent: str,
    start_year: int,
    end_year: int,
    sector_profile: str = "industrial",
    parquet_dir: Path | None = None,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    run_id: int = 1,
    stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Fetch, normalize, validate, store in Parquet, and upsert into PostgreSQL for one company."""
    import psycopg

    from urllib.error import HTTPError

    norm_cik = cik.zfill(10)
    submissions = _fetch_submissions_with_archives(
        norm_cik, user_agent=user_agent, start_year=start_year, cache_dir=cache_dir, stats=stats
    )
    try:
        companyfacts, _ = fetch_json(
            f"https://data.sec.gov/api/xbrl/companyfacts/CIK{norm_cik}.json",
            user_agent=user_agent,
            cache_dir=cache_dir,
            cache_ttl_seconds=3600.0,
            stats=stats,
        )
    except HTTPError as exc:
        if exc.code != 404:
            raise
        companyfacts = build_companyfacts_from_edgar_filings(
            norm_cik,
            submissions,
            user_agent=user_agent,
            start_year=start_year,
            end_year=end_year,
            cache_dir=cache_dir,
            stats=stats,
        )

    sic = str(submissions.get("sic") or "").strip().zfill(4) if str(submissions.get("sic") or "").strip().isdigit() else ""
    effective_profile = classify_sector_profile("", "", sic) if sic and sector_profile == "industrial" else sector_profile

    raw_facts = extract_raw_xbrl_facts(norm_cik, companyfacts, start_year=start_year, end_year=end_year)
    rows, audit_items = ic.build_company_rows(submissions, companyfacts, start_year, end_year, user_agent)

    # Generalized holding-company reorganization support: require independent SEC evidence of succession
    # before merging predecessor filings (rejects filing agents like DFIN / Workiva).
    avail = ic.summarize_filing_availability(submissions, companyfacts)
    if not rows or (avail.get("earliest_year") and avail["earliest_year"] > start_year):
        existing_periods = {(r["fiscal_year"], r["fiscal_quarter"], r["accession"]) for r in rows}
        for pred_cik in discover_predecessor_ciks(submissions, norm_cik):
            try:
                pred_sub = _fetch_submissions_with_archives(
                    pred_cik, user_agent=user_agent, start_year=start_year, cache_dir=cache_dir, stats=stats
                )
            except HTTPError:
                continue
            if not is_verified_predecessor(submissions, pred_sub):
                continue
            try:
                pred_cf, _ = fetch_json(
                    f"https://data.sec.gov/api/xbrl/companyfacts/CIK{pred_cik}.json",
                    user_agent=user_agent,
                    cache_dir=cache_dir,
                    cache_ttl_seconds=3600.0,
                    stats=stats,
                )
            except HTTPError as exc:
                if exc.code != 404:
                    raise
                pred_cf = build_companyfacts_from_edgar_filings(
                    pred_cik,
                    pred_sub,
                    user_agent=user_agent,
                    start_year=start_year,
                    end_year=end_year,
                    cache_dir=cache_dir,
                    stats=stats,
                )
            pred_raw = extract_raw_xbrl_facts(norm_cik, pred_cf, start_year=start_year, end_year=end_year)
            raw_facts.extend(pred_raw)
            pred_rows, pred_audit = ic.build_company_rows(pred_sub, pred_cf, start_year, end_year, user_agent)
            for pr in pred_rows:
                pr["cik"] = norm_cik
                key = (pr["fiscal_year"], pr["fiscal_quarter"], pr["accession"])
                if key not in existing_periods:
                    existing_periods.add(key)
                    rows.append(pr)
            for pa in pred_audit:
                pa["cik"] = norm_cik
                audit_items.append(pa)

    rows, audit_items = apply_sector_profile_rules(rows, audit_items, effective_profile)

    if parquet_dir is not None:
        write_partitioned_parquet(raw_facts, parquet_dir / "facts_raw")
        for r in rows:
            r["sector_profile"] = effective_profile
        write_partitioned_parquet(rows, parquet_dir / "quarterly_metrics")

    if rows:
        # Use local SSL-aware DSN for PostgreSQL upsert
        with psycopg.connect(conn_dsn, connect_timeout=30) as conn:
            # Update SIC in company_registry if discovered
            if sic:
                conn.execute(
                    "UPDATE public.company_registry SET sic = %s, sector_profile = %s WHERE cik = %s",
                    (sic, effective_profile, norm_cik),
                )
            conn.commit()
        ic.load_company(conn_dsn, norm_cik, rows, audit_items, run_id)
        with psycopg.connect(conn_dsn, connect_timeout=30) as conn:
            routed = route_genuine_exceptions(
                conn, audit_items, rows, sector_profile=effective_profile, run_id=run_id
            )
    else:
        routed = 0

    return {
        "cik": norm_cik,
        "sic": sic,
        "sector_profile": effective_profile,
        "raw_facts": len(raw_facts),
        "quarterly_rows": len(rows),
        "audit_items": len(audit_items),
        "exceptions_routed": routed,
        "amendments": sum(1 for r in rows if str(r.get("filing_form", "")).endswith("/A")),
    }


def run_duckdb_analytics(parquet_dir: Path) -> dict[str, Any]:
    """Run analytical queries over partitioned Parquet using DuckDB."""
    import duckdb

    qm_glob = str(parquet_dir / "quarterly_metrics" / "*" / "*.parquet").replace("\\", "/")
    rf_glob = str(parquet_dir / "facts_raw" / "*" / "*.parquet").replace("\\", "/")
    con = duckdb.connect(":memory:")

    sector_summary = con.execute(
        f"""
        SELECT sector_profile,
               COUNT(*) AS quarterly_rows,
               COUNT(DISTINCT cik) AS companies,
               SUM(CASE WHEN cash_usd_m IS NOT NULL THEN 1 ELSE 0 END) AS cash_cov,
               SUM(CASE WHEN current_debt_usd_m IS NOT NULL THEN 1 ELSE 0 END) AS debt_cov,
               SUM(CASE WHEN ocf_ytd_usd_m IS NOT NULL THEN 1 ELSE 0 END) AS ocf_cov,
               SUM(CASE WHEN capex_ytd_usd_m IS NOT NULL THEN 1 ELSE 0 END) AS capex_cov,
               ROUND(MEDIAN(cash_to_current_debt), 3) AS median_cash_to_debt
        FROM read_parquet('{qm_glob}', union_by_name=true)
        GROUP BY sector_profile
        ORDER BY quarterly_rows DESC
        """
    ).fetchall()

    raw_stats = con.execute(
        f"""
        SELECT COUNT(*) AS total_facts,
               COUNT(DISTINCT cik) AS companies,
               COUNT(DISTINCT accession) AS filings,
               COUNT(DISTINCT concept) AS distinct_concepts
        FROM read_parquet('{rf_glob}', union_by_name=true)
        """
    ).fetchone()

    return {
        "sector_summary": [
            {
                "sector_profile": r[0],
                "quarterly_rows": r[1],
                "companies": r[2],
                "cash_cov": r[3],
                "debt_cov": r[4],
                "ocf_cov": r[5],
                "capex_cov": r[6],
                "median_cash_to_debt": float(r[7]) if r[7] is not None else None,
            }
            for r in sector_summary
        ],
        "raw_stats": {
            "total_facts": raw_stats[0],
            "companies": raw_stats[1],
            "filings": raw_stats[2],
            "distinct_concepts": raw_stats[3],
        },
    }


def run_python_analytics(parquet_dir: Path) -> dict[str, Any]:
    """Run the identical analytical aggregations over Parquet in pure Python (pyarrow) for benchmarking."""
    import statistics
    import pyarrow.parquet as pq

    groups: dict[str, dict[str, Any]] = {}
    for p in (parquet_dir / "quarterly_metrics").rglob("*.parquet"):
        tbl = pq.read_table(
            p,
            columns=[
                "sector_profile", "cik", "cash_usd_m", "current_debt_usd_m",
                "ocf_ytd_usd_m", "capex_ytd_usd_m", "cash_to_current_debt",
            ],
        )
        for row in tbl.to_pylist():
            sp = row["sector_profile"]
            g = groups.setdefault(sp, {
                "quarterly_rows": 0, "ciks": set(),
                "cash_cov": 0, "debt_cov": 0, "ocf_cov": 0, "capex_cov": 0,
                "ratios": [],
            })
            g["quarterly_rows"] += 1
            g["ciks"].add(row["cik"])
            if row["cash_usd_m"] is not None:
                g["cash_cov"] += 1
            if row["current_debt_usd_m"] is not None:
                g["debt_cov"] += 1
            if row["ocf_ytd_usd_m"] is not None:
                g["ocf_cov"] += 1
            if row["capex_ytd_usd_m"] is not None:
                g["capex_cov"] += 1
            if row["cash_to_current_debt"] is not None:
                g["ratios"].append(float(row["cash_to_current_debt"]))

    sector_summary = sorted(
        [
            {
                "sector_profile": sp,
                "quarterly_rows": g["quarterly_rows"],
                "companies": len(g["ciks"]),
                "cash_cov": g["cash_cov"],
                "debt_cov": g["debt_cov"],
                "ocf_cov": g["ocf_cov"],
                "capex_cov": g["capex_cov"],
                "median_cash_to_debt": round(statistics.median(g["ratios"]), 3) if g["ratios"] else None,
            }
            for sp, g in groups.items()
        ],
        key=lambda r: r["quarterly_rows"],
        reverse=True,
    )

    total_facts = 0
    ciks: set[str] = set()
    accs: set[str] = set()
    concepts: set[str] = set()
    for p in (parquet_dir / "facts_raw").rglob("*.parquet"):
        tbl = pq.read_table(p, columns=["cik", "accession", "concept"])
        total_facts += tbl.num_rows
        ciks.update(tbl.column("cik").to_pylist())
        accs.update(tbl.column("accession").to_pylist())
        concepts.update(tbl.column("concept").to_pylist())

    return {
        "sector_summary": sector_summary,
        "raw_stats": {
            "total_facts": total_facts,
            "companies": len(ciks),
            "filings": len(accs),
            "distinct_concepts": len(concepts),
        },
    }
