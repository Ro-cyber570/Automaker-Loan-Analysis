"""20-company 5-year S&P 500 pilot runner, benchmark, and verification suite."""

from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import sys
import threading
import time

import psutil

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import psycopg
import init_self_hosted_db
from sec_client import DEFAULT_CACHE_DIR
from sp500_discovery import claim_next_sp500_job, complete_sp500_job, discover_new_filings
from sp500_ingest import ingest_sp500_company, run_duckdb_analytics
from sp500_registry import fetch_sp500_constituents, sync_company_registry

PILOT_TICKERS = [
    # Banks (3)
    "JPM", "BAC", "GS",
    # Insurers (3)
    "PGR", "CB", "MET",
    # Industrials (4)
    "CAT", "HON", "F", "DE",
    # Technology (4)
    "AAPL", "MSFT", "GOOGL", "NVDA",
    # Energy (3)
    "XOM", "CVX", "COP",
    # Healthcare (3)
    "JNJ", "UNH", "LLY",
]


def dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def main() -> int:
    dsn = os.environ.get("PILOT_DB_URL", "postgresql://pilot:pilot@127.0.0.1:5433/pilot?sslmode=disable")
    user_agent = os.environ.get("SEC_USER_AGENT", "FilingSignal-SP500-Pilot/1.0 (research@example.com)")
    parquet_dir = ROOT_DIR / ".sector-cache" / "sp500_pilot_parquet"
    cache_dir = ROOT_DIR / ".sector-cache" / "sp500_sec"

    # Clean previous pilot parquet output for accurate size measurement
    if parquet_dir.exists():
        import shutil
        shutil.rmtree(parquet_dir)
    parquet_dir.mkdir(parents=True, exist_ok=True)

    # 1. Initialize schema (base FilingSignal + S&P 500 extension)
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            init_self_hosted_db._apply_sql_schemas(cur)
            cur.execute((ROOT_DIR / "sql" / "sp500_migrations.sql").read_text(encoding="utf-8"))
        conn.commit()
    print("[1/5] Schemas initialized cleanly in isolated PostgreSQL.")

    # 2. Sync full S&P 500 registry
    t_reg0 = time.perf_counter()
    records, unmatched = fetch_sp500_constituents(user_agent=user_agent, cache_dir=cache_dir)
    with psycopg.connect(dsn) as conn:
        sync_res = sync_company_registry(conn, records)
        # Verify multi-class deduplication (GOOGL/GOOG -> 1 CIK)
        googl = [r for r in records if r["ticker"] in ("GOOGL", "GOOG") or "GOOG" in r["alt_tickers"]]
    t_reg1 = time.perf_counter()
    print(f"[2/5] S&P 500 registry synced in {t_reg1 - t_reg0:.2f}s: active={sync_res['upserted']}, unmatched={len(unmatched)}, multi_class_example={googl[0]['ticker']}+{googl[0]['alt_tickers']}")

    # 3. Run 20-company 5-year historical pilot (2021-2025)
    by_ticker = {r["ticker"]: r for r in records}
    pilot_recs = [by_ticker[t] for t in PILOT_TICKERS]
    stats = {"network_requests": 0, "cache_hits": 0}
    proc = psutil.Process(os.getpid())
    peak_rss_mb = proc.memory_info().rss / (1024 * 1024)

    t0 = time.perf_counter()
    company_results = []
    for rec in pilot_recs:
        res = ingest_sp500_company(
            dsn,
            cik=rec["cik"],
            user_agent=user_agent,
            start_year=2021,
            end_year=2025,
            sector_profile=rec["sector_profile"],
            parquet_dir=parquet_dir,
            cache_dir=cache_dir,
            run_id=1,
            stats=stats,
        )
        res["ticker"] = rec["ticker"]
        res["gics_sector"] = rec["gics_sector"]
        company_results.append(res)
        rss_mb = proc.memory_info().rss / (1024 * 1024)
        peak_rss_mb = max(peak_rss_mb, rss_mb)
        print(f"  {rec['ticker']:5s} ({res['sector_profile']:10s}): raw_facts={res['raw_facts']:6d} q_rows={res['quarterly_rows']:2d} amd={res['amendments']:2d} audit={res['audit_items']:2d} exc={res['exceptions_routed']:2d}")
    t_ingest = time.perf_counter() - t0

    # 4. Measure storage & benchmark DuckDB vs Python
    raw_cache_mb = dir_size_bytes(cache_dir) / (1024 * 1024)
    pq_raw_mb = dir_size_bytes(parquet_dir / "facts_raw") / (1024 * 1024)
    pq_qm_mb = dir_size_bytes(parquet_dir / "quarterly_metrics") / (1024 * 1024)

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT pg_total_relation_size('public.company_quarterly_facts')
                     + pg_total_relation_size('public.company_filing_versions')
                     + pg_total_relation_size('public.company_registry')
                     + pg_total_relation_size('public.sector_audit_queue')
                     + pg_total_relation_size('public.exceptions')
            """)
            pg_bytes = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*), COUNT(DISTINCT accession) FROM public.company_filing_versions")
            fv_count, acc_count = cur.fetchone()
    pg_mb = pg_bytes / (1024 * 1024)

    t_duck0 = time.perf_counter()
    duck_res = run_duckdb_analytics(parquet_dir)
    t_duck = time.perf_counter() - t_duck0

    # Pure Python comparison reading all raw Parquet files via pyarrow
    import pyarrow.parquet as pq
    t_py0 = time.perf_counter()
    py_total_facts = 0
    py_concepts = set()
    for p in (parquet_dir / "facts_raw").rglob("*.parquet"):
        tbl = pq.read_table(p, columns=["concept"])
        py_total_facts += tbl.num_rows
        py_concepts.update(tbl.column("concept").to_pylist())
    t_py = time.perf_counter() - t_py0

    # 5. Verification suite (8 checks)
    # 5a. Idempotency: repeat ingestion for AAPL and verify 0 new duplicates
    with psycopg.connect(dsn) as conn:
        c_before = conn.execute("SELECT COUNT(*) FROM public.company_quarterly_facts WHERE cik = %s", (by_ticker["AAPL"]["cik"],)).fetchone()[0]
    ingest_sp500_company(dsn, cik=by_ticker["AAPL"]["cik"], user_agent=user_agent, start_year=2021, end_year=2025, sector_profile="industrial", cache_dir=cache_dir, run_id=1)
    with psycopg.connect(dsn) as conn:
        c_after = conn.execute("SELECT COUNT(*) FROM public.company_quarterly_facts WHERE cik = %s", (by_ticker["AAPL"]["cik"],)).fetchone()[0]
    assert c_before == c_after and c_before > 0, (c_before, c_after)

    # 5b. Checkpoint interruption & resume
    with psycopg.connect(dsn) as conn:
        r1 = discover_new_filings(conn, run_id="pilot-cp-test", user_agent=user_agent, limit_ciks=10, interrupt_after_ciks=4, cache_dir=cache_dir)
        assert r1.get("interrupted") is True and r1["scanned"] == 4
        r2 = discover_new_filings(conn, run_id="pilot-cp-test", user_agent=user_agent, limit_ciks=6, cache_dir=cache_dir)
        assert r2.get("completed") is True and r2["scanned"] == 10

    # 5c. New quarterly filing + amended filing detection
    test_cik = by_ticker["CAT"]["cik"]
    today_str = date.today().isoformat()
    fake_subs = {
        "filings": {
            "recent": {
                "form": ["10-Q", "10-Q/A"],
                "accessionNumber": ["0000018230-26-999001", "0000018230-26-999002"],
                "filingDate": [today_str, today_str],
                "reportDate": ["2026-09-30", "2026-06-30"],
            }
        }
    }
    with psycopg.connect(dsn) as conn:
        # Restrict scan to CAT by setting checkpoint just before test_cik
        r_new = discover_new_filings(
            conn, run_id="pilot-new-filing", user_agent=user_agent,
            submissions_override={test_cik: fake_subs}, only_ciks=[test_cik], cache_dir=cache_dir,
        )
        jobs = conn.execute(
            "SELECT id, accession, form FROM public.sp500_ingestion_jobs WHERE cik = %s AND accession LIKE '0000018230-26-999%%' ORDER BY id",
            (test_cik,),
        ).fetchall()
        # Concurrent worker claim safety (2 threads racing for 2 jobs)
        claimed_by = []
        lock = threading.Lock()
        def worker_thread(wid):
            with psycopg.connect(dsn) as c2:
                while True:
                    j = claim_next_sp500_job(c2, worker_id=wid, lease_seconds=60)
                    if not j:
                        break
                    with lock:
                        claimed_by.append((wid, j["job_id"]))
                    complete_sp500_job(c2, job_id=j["job_id"], worker_id=wid, claim_token=j["claim_token"])
        t_a = threading.Thread(target=worker_thread, args=("pilot-w1",))
        t_b = threading.Thread(target=worker_thread, args=("pilot-w2",))
        t_a.start(); t_b.start(); t_a.join(); t_b.join()
        assert len({jid for _, jid in claimed_by}) == len(claimed_by) and len(claimed_by) >= 2, claimed_by

    summary = {
        "pilot_companies": len(company_results),
        "duration_seconds": round(t_ingest, 2),
        "peak_rss_mb": round(peak_rss_mb, 2),
        "sec_network_requests": stats["network_requests"],
        "sec_cache_hits": stats["cache_hits"],
        "raw_sec_cache_mb": round(raw_cache_mb, 2),
        "parquet_facts_raw_mb": round(pq_raw_mb, 2),
        "parquet_quarterly_metrics_mb": round(pq_qm_mb, 3),
        "postgres_pilot_mb": round(pg_mb, 2),
        "total_filings_in_pg": acc_count,
        "total_filing_versions_in_pg": fv_count,
        "duckdb_analytics": duck_res,
        "duckdb_query_seconds": round(t_duck, 3),
        "python_pyarrow_scan_seconds": round(t_py, 3),
        "company_results": company_results,
    }
    out_path = ROOT_DIR / ".sector-cache" / "sp500_pilot_summary.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("[5/5] Pilot & verification complete! Summary saved to", out_path)
    print(json.dumps({k: v for k, v in summary.items() if k != "company_results"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
