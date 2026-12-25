"""Idempotent database initializer and demo data seeder for self-hosted FilingSignal."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import load_sector_data
import psycopg
from psycopg import sql
import sector_financials as sf


def _num(val: Any) -> str | None:
    if val is None or val == "":
        return None
    return str(val)


def _int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    return int(val)


def _find_snapshot_path() -> Path:
    candidates = [
        Path("/app/sample_data/sec-snapshot.json"),
        ROOT_DIR / "credit-monitor-web" / "lib" / "sec-snapshot.json",
    ]
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError("Could not find sec-snapshot.json for demo seeding.")


def _ensure_sector_tables(cur: Any) -> None:
    integers = {"ranking_year", "revenue_rank", "fiscal_year", "fiscal_quarter"}
    dates = {"period_end", "filing_date", "revenue_filing_date"}
    numerics = set(sf.ALL_MONEY) | {"cash_to_current_debt"}
    definitions = []
    for name in sf.FIELDS:
        kind = (
            "integer"
            if name in integers
            else "date" if name in dates else "numeric" if name in numerics else "text"
        )
        definitions.append(sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind)))
    definitions.extend(
        map(
            sql.SQL,
            [
                "is_selected boolean NOT NULL DEFAULT true",
                "source_run_id bigint NOT NULL",
                "dataset_signature text NOT NULL",
                "loaded_at timestamptz NOT NULL DEFAULT now()",
                "PRIMARY KEY (sic,ranking_year,cik,fiscal_quarter)",
                "CHECK (fiscal_quarter BETWEEN 1 AND 4)",
                "CHECK (NOT is_selected OR revenue_rank > 0)",
            ],
        )
    )
    cur.execute(
        sql.SQL("CREATE TABLE IF NOT EXISTS public.sector_financials ({})").format(
            sql.SQL(", ").join(definitions)
        )
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS public.sector_dataset_loads ("
        "signature text PRIMARY KEY, config jsonb NOT NULL, row_count integer NOT NULL, "
        "data_digest text NOT NULL, source_run_id bigint NOT NULL, manifest jsonb NOT NULL, "
        "metric_coverage jsonb, loaded_at timestamptz NOT NULL DEFAULT now())"
    )


def _apply_sql_schemas(cur: Any) -> None:
    _ensure_sector_tables(cur)
    migrations_sql = (ROOT_DIR / "sql" / "migrations.sql").read_text(encoding="utf-8")
    cur.execute(migrations_sql)
    load_sector_data.create_reporting_views(cur)
    exc_sql = (ROOT_DIR / "sql" / "exception_workflow_migrations.sql").read_text(encoding="utf-8")
    cur.execute(exc_sql)
    sp500_path = ROOT_DIR / "sql" / "sp500_migrations.sql"
    if sp500_path.exists():
        cur.execute(sp500_path.read_text(encoding="utf-8"))


def _seed_financial_data(cur: Any) -> int:
    cur.execute("SELECT COUNT(*) FROM public.company_quarterly_facts")
    existing = cur.fetchone()[0]
    if existing > 0:
        return 0

    snapshot = json.loads(_find_snapshot_path().read_text(encoding="utf-8"))
    rows = snapshot.get("rows", [])
    if not rows:
        return 0

    source_run_id = 1
    sig = f"demo-sec-snapshot-{snapshot.get('captured_at', '2026-12-06')}"

    # 1. company_quarterly_facts
    qf_sql = """
        INSERT INTO public.company_quarterly_facts (
          cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
          accession, filing_date, filing_url,
          cash_usd_m, current_debt_usd_m, cash_to_current_debt,
          industrial_cash_usd_m, industrial_cash_source,
          industrial_current_debt_usd_m, captive_finance_current_debt_usd_m,
          ocf_ytd_usd_m, capex_ytd_usd_m, ocf_quarter_usd_m, capex_quarter_usd_m,
          free_cash_flow_usd_m,
          long_term_debt_usd_m, current_assets_usd_m, current_liabilities_usd_m,
          ebit_usd_m, interest_expense_usd_m, da_usd_m,
          cash_source_tag, debt_source_tags, ocf_source_tag, capex_source_tag,
          cash_basis, debt_basis, ocf_basis, capex_basis,
          api_verified_fields, data_status, review, source_mode, source_run_id
        ) VALUES (
          %s, %s, %s, %s, %s, %s, %s,
          %s, %s, %s,
          %s, %s, %s,
          %s, %s,
          %s, %s,
          %s, %s, %s, %s,
          %s,
          %s, %s, %s,
          %s, %s, %s,
          %s, %s, %s, %s,
          %s, %s, %s, %s,
          %s, %s, %s, %s, %s
        )
        ON CONFLICT (cik, fiscal_year, fiscal_quarter) DO NOTHING
    """
    qf_values = [
        (
            r["cik"], r["company"], r["sic"], r["industry"],
            _int(r["fiscal_year"]), _int(r["fiscal_quarter"]), r["period_end"],
            r["accession"], r["filing_date"], r["filing_url"],
            _num(r.get("cash_usd_m")), _num(r.get("current_debt_usd_m")), _num(r.get("cash_to_current_debt")),
            _num(r.get("industrial_cash_usd_m")), r.get("industrial_cash_source"),
            _num(r.get("industrial_current_debt_usd_m")), _num(r.get("captive_finance_current_debt_usd_m")),
            _num(r.get("ocf_ytd_usd_m")), _num(r.get("capex_ytd_usd_m")),
            _num(r.get("ocf_quarter_usd_m")), _num(r.get("capex_quarter_usd_m")),
            _num(r.get("free_cash_flow_usd_m")),
            _num(r.get("long_term_debt_usd_m")), _num(r.get("current_assets_usd_m")),
            _num(r.get("current_liabilities_usd_m")),
            _num(r.get("ebit_usd_m")), _num(r.get("interest_expense_usd_m")), _num(r.get("da_usd_m")),
            r.get("cash_source_tag") or "", r.get("debt_source_tags") or "",
            r.get("ocf_source_tag") or "", r.get("capex_source_tag") or "",
            r.get("cash_basis") or "", r.get("debt_basis") or "",
            r.get("ocf_basis") or "", r.get("capex_basis") or "",
            r.get("api_verified_fields") or "", r.get("data_status") or "complete",
            r.get("review") or "", "sector_fsds", source_run_id,
        )
        for r in rows
    ]
    cur.executemany(qf_sql, qf_values)

    # 2. company_filing_versions (enables point-in-time as_of queries)
    fv_sql = """
        INSERT INTO public.company_filing_versions (
          cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
          accession, filing_date, filing_url,
          cash_usd_m, current_debt_usd_m, cash_to_current_debt,
          industrial_cash_usd_m, industrial_cash_source,
          industrial_current_debt_usd_m, captive_finance_current_debt_usd_m,
          ocf_ytd_usd_m, capex_ytd_usd_m, ocf_quarter_usd_m, capex_quarter_usd_m,
          free_cash_flow_usd_m,
          long_term_debt_usd_m, current_assets_usd_m, current_liabilities_usd_m,
          ebit_usd_m, interest_expense_usd_m, da_usd_m,
          cash_source_tag, debt_source_tags, ocf_source_tag, capex_source_tag,
          cash_basis, debt_basis, ocf_basis, capex_basis,
          api_verified_fields, data_status, review, source_mode, source_run_id,
          filing_form, available_date
        ) VALUES (
          %s, %s, %s, %s, %s, %s, %s,
          %s, %s, %s,
          %s, %s, %s,
          %s, %s,
          %s, %s,
          %s, %s, %s, %s,
          %s,
          %s, %s, %s,
          %s, %s, %s,
          %s, %s, %s, %s,
          %s, %s, %s, %s,
          %s, %s, %s, %s, %s,
          %s, %s
        )
        ON CONFLICT (cik, fiscal_year, fiscal_quarter, accession, source_mode) DO NOTHING
    """
    fv_values = [
        vals + ("10-K" if _int(r["fiscal_quarter"]) == 4 else "10-Q", r["filing_date"])
        for r, vals in zip(rows, qf_values)
    ]
    cur.executemany(fv_sql, fv_values)

    # 3. sector_annual_membership + sector_revenue_filing_facts
    members: dict[tuple[str, int, str], dict[str, Any]] = {}
    for r in rows:
        rev = _num(r.get("annual_revenue_usd_m"))
        if rev is None:
            continue
        key = (r["sic"], _int(r["ranking_year"]), r["cik"])
        if key not in members:
            members[key] = r

    mem_sql = """
        INSERT INTO public.sector_annual_membership (
          sic, industry, ranking_year, cik, company, revenue_rank,
          annual_revenue_usd_m, revenue_tag, revenue_source_accession,
          revenue_filing_date, revenue_source_url, is_selected,
          dataset_signature, source_run_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s)
        ON CONFLICT (sic, ranking_year, cik) DO NOTHING
    """
    cur.executemany(
        mem_sql,
        [
            (
                r["sic"], r["industry"], _int(r["ranking_year"]), r["cik"], r["company"],
                _int(r.get("revenue_rank")), _num(r.get("annual_revenue_usd_m")),
                r.get("revenue_tag") or "Revenues",
                r.get("revenue_source_accession") or r["accession"],
                r.get("revenue_filing_date") or r["filing_date"],
                r.get("revenue_source_url") or r["filing_url"],
                sig, source_run_id,
            )
            for r in members.values()
        ],
    )

    rev_sql = """
        INSERT INTO public.sector_revenue_filing_facts (
          sic, ranking_year, cik, revenue_source_accession,
          revenue_filing_date, annual_revenue_usd_m, revenue_source_url
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (sic, ranking_year, cik, revenue_source_accession) DO NOTHING
    """
    cur.executemany(
        rev_sql,
        [
            (
                r["sic"], _int(r["ranking_year"]), r["cik"],
                r.get("revenue_source_accession") or r["accession"],
                r.get("revenue_filing_date") or r["filing_date"],
                _num(r.get("annual_revenue_usd_m")),
                r.get("revenue_source_url") or r["filing_url"],
            )
            for r in members.values()
        ],
    )

    # 4. sector_financials & sector_dataset_loads
    sf_cols = list(sf.FIELDS) + ["is_selected", "source_run_id", "dataset_signature"]
    sf_sql = sql.SQL(
        "INSERT INTO public.sector_financials ({}) VALUES ({}) ON CONFLICT (sic,ranking_year,cik,fiscal_quarter) DO NOTHING"
    ).format(
        sql.SQL(", ").join(map(sql.Identifier, sf_cols)),
        sql.SQL(", ").join(sql.Placeholder() for _ in sf_cols),
    )
    sf_values = [
        tuple(_num(r.get(k)) if k in set(sf.ALL_MONEY) | {"cash_to_current_debt"} else (
            _int(r.get(k)) if k in {"ranking_year", "revenue_rank", "fiscal_year", "fiscal_quarter"} else r.get(k)
        ) for k in sf.FIELDS) + (True, source_run_id, sig)
        for r in rows
    ]
    cur.executemany(sf_sql, sf_values)

    sics = sorted({r["sic"] for r in rows})
    years = sorted({_int(r["fiscal_year"]) for r in rows if r.get("fiscal_year")})
    cur.execute(
        """
        INSERT INTO public.sector_dataset_loads (
          signature, config, row_count, data_digest, source_run_id, manifest, metric_coverage
        ) VALUES (%s, %s::jsonb, %s, %s, %s, %s::jsonb, %s::jsonb)
        ON CONFLICT (signature) DO NOTHING
        """,
        (
            sig,
            json.dumps({
                "start_year": min(years) if years else 2021,
                "end_year": max(years) if years else 2025,
                "sic_codes": sics,
                "top_n": 5,
                "version": "demo-snapshot",
            }),
            len(rows),
            "demo-snapshot-seed",
            source_run_id,
            json.dumps({"source": "sec-snapshot.json", "mode": "self_hosted_demo"}),
            json.dumps({}),
        ),
    )
    return len(rows)


def _seed_sample_investigations(cur: Any) -> int:
    cur.execute("SELECT COUNT(*) FROM public.exceptions")
    if cur.fetchone()[0] > 0:
        return 0

    snapshot = json.loads(_find_snapshot_path().read_text(encoding="utf-8"))
    rows = snapshot.get("rows", [])
    review_rows = [r for r in rows if r.get("data_status") == "review"]
    if not review_rows:
        return 0

    # Pick up to 4 distinct companies with review items
    picked: list[dict[str, Any]] = []
    seen_ciks: set[str] = set()
    for r in review_rows:
        if r["cik"] not in seen_ciks:
            picked.append(r)
            seen_ciks.add(r["cik"])
        if len(picked) >= 4:
            break

    inserted = 0
    for idx, r in enumerate(picked):
        review_text = (r.get("review") or "").lower()
        metric = "capex_ytd_usd_m" if "capex" in review_text else "current_debt_usd_m"
        status = "awaiting_approval" if idx == 0 else "open"

        cur.execute(
            """
            INSERT INTO public.exceptions (
              cik, accession, fiscal_year, fiscal_quarter, period_end,
              metric, scope, source_run_id, source_mode, investigation_status
            ) VALUES (%s, %s, %s, %s, %s, %s, 'consolidated', 1, 'sector_fsds', %s)
            ON CONFLICT (cik, accession, period_end, metric, scope) DO NOTHING
            RETURNING id
            """,
            (
                r["cik"], r["accession"], _int(r["fiscal_year"]), _int(r["fiscal_quarter"]),
                r["period_end"], metric, status,
            ),
        )
        exc_row = cur.fetchone()
        if not exc_row:
            continue
        exc_id = exc_row[0]
        inserted += 1

        # Seed a baseline evidence item so Investigation Center displays filing context
        val = r.get(metric)
        cur.execute(
            """
            INSERT INTO public.evidence (
              exception_id, evidence_id, cik, accession, period_end,
              concept, taxonomy_version, dimensions, quarters, value,
              unit, scale, statement_label, source_ref
            ) VALUES (%s, 'ev_demo_1', %s, %s, %s, %s, 'us-gaap/2025', '', %s, %s, 'USD_M', 1, 'Sample SEC Snapshot', 'sec-snapshot.json')
            ON CONFLICT (exception_id, evidence_id) DO NOTHING
            """,
            (
                exc_id, r["cik"], r["accession"], r["period_end"],
                r.get("debt_source_tags") or r.get("capex_source_tag") or metric,
                0 if metric == "current_debt_usd_m" else _int(r["fiscal_quarter"]),
                _num(val),
            ),
        )

        # Seed one pending human approval resolution on the first sample exception
        if idx == 0:
            proposed = _num(val) or "0"
            cur.execute(
                """
                INSERT INTO public.resolutions (
                  exception_id, idempotency_key, resolution_path, proposal_status,
                  proposed_value_usd_m, verified_value_usd_m, units,
                  verification_decision, reconciliation_basis, explanation,
                  cited_evidence_ids, rule_id, rule_version,
                  approval_status
                ) VALUES (
                  %s, %s, 'deterministic_only', 'resolved',
                  %s, %s, 'USD_M',
                  'accept', 'demo_seeded_reconciliation',
                  'Sample pre-verified resolution seeded for self-hosted Investigation Center review.',
                  '["ev_demo_1"]'::jsonb, 'DEMO-SEED-001', '1.0',
                  'pending_human_approval'
                )
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (exc_id, f"demo-seed-{exc_id}", proposed, proposed),
            )

        # Also add to sector_audit_queue so company-level recovery import works cleanly
        cur.execute(
            """
            INSERT INTO public.sector_audit_queue (
              dataset_signature, sic, cik, company, accession, period_end,
              field, filing_url, review, next_step, candidates
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Verify filing metric', '[]'::jsonb)
            ON CONFLICT (dataset_signature, accession, field) DO NOTHING
            """,
            (
                "demo-sec-snapshot-2026-12-06", r["sic"], r["cik"], r["company"],
                r["accession"], r["period_end"], metric, r["filing_url"],
                r.get("review") or "Requires verification",
            ),
        )

    return inserted


def main() -> int:
    dsn = (os.environ.get("INVESTIGATION_DB_URL") or os.environ.get("NEON_DATABASE_URL") or "").strip()
    if not dsn:
        raise SystemExit("INVESTIGATION_DB_URL or NEON_DATABASE_URL must be set.")

    last_err: Exception | None = None
    for attempt in range(1, 16):
        try:
            with psycopg.connect(dsn, connect_timeout=5) as conn:
                with conn.cursor() as cur:
                    _apply_sql_schemas(cur)
                    seeded_rows = _seed_financial_data(cur)
                    seeded_exc = _seed_sample_investigations(cur)
                conn.commit()
            print(
                f"[db-init] Schema ready. Seeded {seeded_rows} financial row(s) and {seeded_exc} sample investigation(s).",
                flush=True,
            )
            return 0
        except Exception as exc:
            last_err = exc
            print(f"[db-init] Waiting for database (attempt {attempt}/15): {exc}", flush=True)
            time.sleep(2)

    raise SystemExit(f"[db-init] Failed after retries: {last_err}")


if __name__ == "__main__":
    raise SystemExit(main())
