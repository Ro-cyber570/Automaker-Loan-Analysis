"""Resumable 500-company 5-year S&P 500 historical backfill in batches of 50."""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

import psutil

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import psycopg
import init_self_hosted_db
from sp500_discovery import discover_new_filings
from sp500_ingest import ingest_sp500_company, run_duckdb_analytics, run_python_analytics
from sp500_registry import fetch_sp500_constituents, sync_company_registry


def dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def main() -> int:
    parser = argparse.ArgumentParser(description="Resumable S&P 500 5-year backfill")
    parser.add_argument("--dsn", default=os.environ.get("BACKFILL_DB_URL", "postgresql://pilot:pilot@127.0.0.1:5434/pilot?sslmode=disable"))
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--start-year", type=int, default=2021)
    parser.add_argument("--end-year", type=int, default=2025)
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    user_agent = os.environ.get("SEC_USER_AGENT", "FilingSignal-SP500-Backfill/1.0 (research@example.com)")
    parquet_dir = ROOT_DIR / ".sector-cache" / "sp500_500_parquet"
    cache_dir = ROOT_DIR / ".sector-cache" / "sp500_sec"
    cp_path = ROOT_DIR / ".sector-cache" / "sp500_backfill_checkpoint.json"

    if args.reset and parquet_dir.exists():
        import shutil
        shutil.rmtree(parquet_dir)
    if args.reset and cp_path.exists():
        cp_path.unlink()
    parquet_dir.mkdir(parents=True, exist_ok=True)

    # 1. Initialize schema
    with psycopg.connect(args.dsn, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            init_self_hosted_db._apply_sql_schemas(cur)
            cur.execute((ROOT_DIR / "sql" / "sp500_migrations.sql").read_text(encoding="utf-8"))
        conn.commit()

    # 2. Sync S&P 500 registry
    records, unmatched = fetch_sp500_constituents(user_agent=user_agent, cache_dir=cache_dir)
    with psycopg.connect(args.dsn) as conn:
        sync_res = sync_company_registry(conn, records)
    print(f"[registry] active={sync_res['upserted']} unmatched={len(unmatched)}", flush=True)

    # Load resumable batch checkpoint
    completed_ciks: set[str] = set()
    failures: list[dict[str, str]] = []
    if cp_path.exists():
        cp = json.loads(cp_path.read_text(encoding="utf-8"))
        completed_ciks = set(cp.get("completed_ciks", []))
        failures = cp.get("failures", [])

    pending = [r for r in records if r["cik"] not in completed_ciks]
    total_batches = (len(records) + args.batch_size - 1) // args.batch_size
    stats = {"network_requests": 0, "cache_hits": 0}
    proc = psutil.Process(os.getpid())
    peak_rss_mb = proc.memory_info().rss / (1024 * 1024)
    t_start = time.perf_counter()

    for idx in range(0, len(pending), args.batch_size):
        batch = pending[idx : idx + args.batch_size]
        batch_num = (len(completed_ciks) // args.batch_size) + 1
        b_t0 = time.perf_counter()
        b_rows = 0
        b_facts = 0
        for rec in batch:
            try:
                res = ingest_sp500_company(
                    args.dsn,
                    cik=rec["cik"],
                    user_agent=user_agent,
                    start_year=args.start_year,
                    end_year=args.end_year,
                    sector_profile=rec["sector_profile"],
                    parquet_dir=parquet_dir,
                    cache_dir=cache_dir,
                    run_id=1,
                    stats=stats,
                )
                b_rows += res["quarterly_rows"]
                b_facts += res["raw_facts"]
                completed_ciks.add(rec["cik"])
            except Exception as exc:
                failures.append({"cik": rec["cik"], "ticker": rec["ticker"], "error": f"{type(exc).__name__}: {exc}"})
            peak_rss_mb = max(peak_rss_mb, proc.memory_info().rss / (1024 * 1024))

        cp_path.write_text(
            json.dumps({"completed_ciks": sorted(completed_ciks), "failures": failures}, indent=2),
            encoding="utf-8",
        )
        print(
            f"[batch {batch_num}/{total_batches}] done={len(completed_ciks)}/{len(records)} "
            f"batch_rows={b_rows} batch_facts={b_facts} elapsed={time.perf_counter() - b_t0:.1f}s "
            f"peak_rss={peak_rss_mb:.1f}MB failures={len(failures)}",
            flush=True,
        )

    total_duration = time.perf_counter() - t_start

    # 3. Apples-to-apples DuckDB vs Python benchmark over full 500-company Parquet
    t_duck0 = time.perf_counter()
    duck_res = run_duckdb_analytics(parquet_dir)
    t_duck = time.perf_counter() - t_duck0

    t_py0 = time.perf_counter()
    py_res = run_python_analytics(parquet_dir)
    t_py = time.perf_counter() - t_py0
    assert duck_res["raw_stats"] == py_res["raw_stats"], (duck_res["raw_stats"], py_res["raw_stats"])

    # 4. PostgreSQL metrics + incremental discovery verification
    with psycopg.connect(args.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT pg_total_relation_size('public.company_quarterly_facts')
                     + pg_total_relation_size('public.company_filing_versions')
                     + pg_total_relation_size('public.company_registry')
                     + pg_total_relation_size('public.sector_audit_queue')
                     + pg_total_relation_size('public.exceptions')
            """)
            pg_mb = cur.fetchone()[0] / (1024 * 1024)
            q_count = cur.execute("SELECT COUNT(*) FROM public.company_quarterly_facts").fetchone()[0]
            fv_count = cur.execute("SELECT COUNT(*) FROM public.company_filing_versions").fetchone()[0]
            exc_count = cur.execute("SELECT COUNT(*) FROM public.exceptions").fetchone()[0]
            aud_count = cur.execute("SELECT COUNT(*) FROM public.sector_audit_queue").fetchone()[0]
            xom_rows = cur.execute(
                "SELECT COUNT(*) FROM public.company_quarterly_facts f JOIN public.company_registry r ON r.cik = f.cik WHERE r.ticker = 'XOM'"
            ).fetchone()[0]

        # Verify incremental discovery on completed dataset (sample 25 active CIKs using cached submissions)
        t_disc0 = time.perf_counter()
        disc = discover_new_filings(
            conn, run_id="sp500-post-backfill-check", user_agent=user_agent,
            lookback_days=14, limit_ciks=25, cache_dir=cache_dir,
        )
        t_disc = time.perf_counter() - t_disc0

    summary = {
        "companies_completed": len(completed_ciks),
        "failed_issuers_count": len(failures),
        "failed_issuers": failures[:20],
        "xom_quarterly_rows": xom_rows,
        "duration_seconds": round(total_duration, 2),
        "peak_rss_mb": round(peak_rss_mb, 2),
        "sec_network_requests": stats["network_requests"],
        "sec_cache_hits": stats["cache_hits"],
        "raw_sec_cache_mb": round(dir_size_bytes(cache_dir) / (1024 * 1024), 2),
        "parquet_facts_raw_mb": round(dir_size_bytes(parquet_dir / "facts_raw") / (1024 * 1024), 2),
        "parquet_quarterly_metrics_mb": round(dir_size_bytes(parquet_dir / "quarterly_metrics") / (1024 * 1024), 2),
        "postgres_mb": round(pg_mb, 2),
        "postgres_quarterly_facts": q_count,
        "postgres_filing_versions": fv_count,
        "postgres_audit_queue": aud_count,
        "postgres_exceptions": exc_count,
        "duckdb_analytics": duck_res,
        "duckdb_query_seconds": round(t_duck, 3),
        "python_pyarrow_query_seconds": round(t_py, 3),
        "incremental_discovery_25_ciks": {**disc, "seconds": round(t_disc, 2)},
    }
    out_path = ROOT_DIR / ".sector-cache" / "sp500_backfill_summary.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("[BACKFILL COMPLETE] Summary saved to", out_path)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
