"""Reuse a matching sector dataset or dispatch extraction, then reconcile a Neon load."""

import argparse
import io
import json
import os
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

import sector_financials as data

WORKFLOW = "Sector quarterly financials"
ARTIFACT = "sector-financials"
BRANCH = "main"
MIGRATIONS_PATH = Path(__file__).resolve().parents[1] / "sql" / "migrations.sql"
VIEWS_PATH = MIGRATIONS_PATH.with_name("views.sql")


class Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, url):
        redirected = super().redirect_request(req, fp, code, msg, headers, url)
        if urlsplit(req.full_url).netloc != urlsplit(url).netloc:
            redirected.remove_header("Authorization")
        return redirected


class GitHub:
    def __init__(self):
        self.repo = os.environ["GITHUB_REPOSITORY"]
        self.base = (
            os.environ.get("GITHUB_API_URL", "https://api.github.com") + "/repos/" + self.repo
        )
        self.opener = build_opener(Redirect())

    def call(self, path, payload=None):
        request = Request(
            self.base + path,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={
                "Authorization": "Bearer " + os.environ["GH_TOKEN"],
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with self.opener.open(request, timeout=120) as response:
            return response.read()

    def pages(self, path, field):
        page = 1
        while True:
            separator = "&" if "?" in path else "?"
            items = json.loads(
                self.call(path + separator + urlencode({"per_page": 100, "page": page}))
            )[field]
            yield from items
            if len(items) < 100:
                return
            page += 1

    def artifact(self, run):
        artifacts = [
            a
            for a in self.pages(f"/actions/runs/{run['id']}/artifacts", "artifacts")
            if a["name"] == ARTIFACT and not a["expired"]
        ]
        if not artifacts:
            return None
        if len(artifacts) != 1:
            raise ValueError("Multiple source artifacts found.")
        content = self.call(f"/actions/artifacts/{artifacts[0]['id']}/zip")
        if len(content) > 30_000_000:
            raise ValueError("Artifact exceeds expected size.")
        return content


def unpack(content, folder):
    expected = {
        "sector-financials.csv",
        "annual-rankings.csv",
        "ranking-candidates.csv",
        "validation.json",
        "manifest.json",
    }
    with zipfile.ZipFile(io.BytesIO(content)) as bundle:
        names = bundle.namelist()
        if set(names) not in (expected, expected | {"company-history.csv"}) or len(names) != len(set(names)):
            raise ValueError("Unexpected source artifact contents.")
        if sum(x.file_size for x in bundle.infolist()) > 100_000_000:
            raise ValueError("Uncompressed artifact is too large.")
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (folder / name).write_bytes(bundle.read(name))


def selected_rows(cur, settings):
    import psycopg.sql as sql

    cur.execute(
        sql.SQL(
            "SELECT {} FROM public.sector_financials WHERE is_selected AND sic = ANY(%s) AND ranking_year BETWEEN %s AND %s"
        ).format(sql.SQL(", ").join(map(sql.Identifier, data.FIELDS))),
        (settings["sic_codes"], settings["start_year"], settings["end_year"]),
    )
    return [dict(zip(data.FIELDS, values)) for values in cur.fetchall()]


def already_loaded(url, settings):
    import psycopg

    with psycopg.connect(url, sslmode="require", connect_timeout=30) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout='30s'")
            cur.execute(
                "SELECT to_regclass('public.sector_dataset_loads'),to_regclass('public.sector_financials')"
            )
            if None in cur.fetchone():
                return False
            cur.execute(
                "SELECT row_count,data_digest FROM public.sector_dataset_loads WHERE signature=%s",
                (data.signature(settings),),
            )
            previous = cur.fetchone()
            if previous is None:
                return False
            rows = selected_rows(cur, settings)
            return len(rows) == previous[0] and data.row_digest(rows) == previous[1]


def apply_migrations(cur):
    cur.execute(MIGRATIONS_PATH.read_text(encoding="utf8"))


def _company_fact_update_clause_strings(fact_cols):
    skip = {"cik", "fiscal_year", "fiscal_quarter"}
    group_guards = {
        "cash_usd_m": "cash_usd_m",
        "cash_source_tag": "cash_usd_m",
        "cash_basis": "cash_usd_m",
        "industrial_cash_usd_m": "industrial_cash_usd_m",
        "industrial_cash_source": "industrial_cash_usd_m",
        "current_debt_usd_m": "current_debt_usd_m",
        "debt_source_tags": "current_debt_usd_m",
        "debt_basis": "current_debt_usd_m",
        "industrial_current_debt_usd_m": "industrial_current_debt_usd_m",
        "captive_finance_current_debt_usd_m": "captive_finance_current_debt_usd_m",
        "ocf_ytd_usd_m": "ocf_ytd_usd_m",
        "ocf_quarter_usd_m": "ocf_quarter_usd_m",
        "ocf_source_tag": "ocf_ytd_usd_m",
        "ocf_basis": "ocf_ytd_usd_m",
        "capex_ytd_usd_m": "capex_ytd_usd_m",
        "capex_quarter_usd_m": "capex_quarter_usd_m",
        "capex_source_tag": "capex_ytd_usd_m",
        "capex_basis": "capex_ytd_usd_m",
        "capex_source_accession": "capex_ytd_usd_m",
        "capex_source_filing_date": "capex_ytd_usd_m",
        "capex_source_url": "capex_ytd_usd_m",
        "cash_to_current_debt": "cash_to_current_debt",
        "free_cash_flow_usd_m": "free_cash_flow_usd_m",
    }
    clauses = []
    for col in fact_cols:
        if col in skip:
            continue
        if not col.isidentifier():
            raise ValueError(f"Unexpected column identifier: {col}")
        if col in group_guards:
            g = group_guards[col]
            clauses.append(
                f"{col} = CASE WHEN EXCLUDED.source_mode = 'sector_fsds' THEN EXCLUDED.{col} "
                f"WHEN company_quarterly_facts.{g} IS NOT NULL THEN company_quarterly_facts.{col} "
                f"WHEN EXCLUDED.{g} IS NOT NULL THEN EXCLUDED.{col} "
                f"ELSE company_quarterly_facts.{col} END"
            )
        else:
            clauses.append(
                f"{col} = CASE WHEN EXCLUDED.source_mode = 'sector_fsds' THEN EXCLUDED.{col} "
                f"WHEN company_quarterly_facts.source_mode = 'sector_fsds' THEN company_quarterly_facts.{col} "
                f"ELSE EXCLUDED.{col} END"
            )
    return clauses


def _company_fact_update_clauses(fact_cols):
    from psycopg import sql

    return [sql.SQL(stmt) for stmt in _company_fact_update_clause_strings(fact_cols)]


def upsert_company_quarterly_facts(cur, rows, run_id, source_mode="sector_fsds"):
    from psycopg import sql

    fact_cols = [
        "cik", "company", "sic", "industry", "fiscal_year", "fiscal_quarter",
        "period_end", "accession", "filing_date", "filing_url",
        "cash_usd_m", "current_debt_usd_m", "cash_to_current_debt",
        "industrial_cash_usd_m", "industrial_current_debt_usd_m", "captive_finance_current_debt_usd_m",
        "ocf_ytd_usd_m", "capex_ytd_usd_m", "ocf_quarter_usd_m", "capex_quarter_usd_m", "free_cash_flow_usd_m",
        "cash_source_tag", "debt_source_tags", "ocf_source_tag", "capex_source_tag",
        "capex_source_accession", "capex_source_filing_date", "capex_source_url",
        "cash_basis", "debt_basis", "ocf_basis", "capex_basis",
        "api_verified_fields", "data_status", "review", "industrial_cash_source",
    ]
    fact_cols.extend(data.SOLVENCY_MONEY)
    all_cols = fact_cols + ["source_mode", "source_run_id"]
    version_cols = all_cols + ["filing_form", "available_date"]
    dedup = {}
    version_rows = []
    for row in rows:
        enriched = dict(row)
        enriched.setdefault("industrial_cash_source", None)
        if enriched.get("capex_ytd_usd_m") is not None:
            enriched.setdefault("capex_source_accession", enriched["accession"])
            enriched.setdefault("capex_source_filing_date", enriched["filing_date"])
            enriched.setdefault("capex_source_url", enriched["filing_url"])
        else:
            enriched.setdefault("capex_source_accession", None)
            enriched.setdefault("capex_source_filing_date", None)
            enriched.setdefault("capex_source_url", None)
        tuple_val = tuple(enriched.get(c) for c in fact_cols) + (source_mode, run_id)
        form = row.get("filing_form", "10-K" if row["fiscal_quarter"] == 4 else "10-Q")
        if not form.endswith("/A"):
            dedup[(row["cik"], row["fiscal_year"], row["fiscal_quarter"])] = tuple_val
        version_rows.append(tuple_val + (form, row.get("available_date", row["filing_date"])))

    # 1. Retain append-only version history by (cik, fiscal_year, fiscal_quarter, accession, source_mode).
    version_pk = {"cik", "fiscal_year", "fiscal_quarter", "accession", "source_mode"}
    version_updates = sql.SQL(", ").join(
        sql.SQL("{}=EXCLUDED.{}").format(sql.Identifier(c), sql.Identifier(c))
        for c in version_cols
        if c not in version_pk
    )
    version_stmt = sql.SQL(
        "INSERT INTO public.company_filing_versions ({}) VALUES ({}) "
        "ON CONFLICT (cik, fiscal_year, fiscal_quarter, accession, source_mode) "
        "DO UPDATE SET {} WHERE company_filing_versions.available_date IS NULL"
    ).format(
        sql.SQL(", ").join(map(sql.Identifier, version_cols)),
        sql.SQL(", ").join(sql.Placeholder() for _ in version_cols),
        version_updates,
    )
    cur.executemany(version_stmt, version_rows)

    # 2. Upsert active quarterly facts enforcing source precedence (sector_fsds > company_ingest).
    updates = sql.SQL(", ").join(_company_fact_update_clauses(all_cols))
    stmt = sql.SQL(
        "INSERT INTO public.company_quarterly_facts ({}) VALUES ({}) "
        "ON CONFLICT (cik, fiscal_year, fiscal_quarter) DO UPDATE SET {}, loaded_at=now()"
    ).format(
        sql.SQL(", ").join(map(sql.Identifier, all_cols)),
        sql.SQL(", ").join(sql.Placeholder() for _ in all_cols),
        updates,
    )
    cur.executemany(stmt, list(dedup.values()))


def create_reporting_views(cur):
    cur.execute(
        """
        DO $$ BEGIN
          IF to_regclass('public.sector_financials') IS NOT NULL THEN
            CREATE OR REPLACE VIEW public.v_sector_financials AS
            SELECT * FROM public.sector_financials WHERE is_selected;
          END IF;
        END $$;
        """
    )
    cur.execute(
        """
        CREATE OR REPLACE VIEW public.v_watchlist_financials AS
        SELECT
          q.sic,
          q.industry,
          COALESCE(m.ranking_year, q.fiscal_year) AS ranking_year,
          m.revenue_rank,
          q.company,
          q.cik,
          q.fiscal_year,
          q.fiscal_quarter,
          q.period_end,
          q.accession,
          q.filing_date,
          q.filing_url,
          m.annual_revenue_usd_m,
          m.revenue_tag,
          m.revenue_source_accession,
          m.revenue_filing_date,
          m.revenue_source_url,
          q.cash_usd_m,
          q.current_debt_usd_m,
          q.cash_to_current_debt,
          q.industrial_cash_usd_m,
          q.industrial_current_debt_usd_m,
          q.captive_finance_current_debt_usd_m,
          q.ocf_ytd_usd_m,
          q.capex_ytd_usd_m,
          q.ocf_quarter_usd_m,
          q.capex_quarter_usd_m,
          q.free_cash_flow_usd_m,
          q.cash_source_tag,
          q.debt_source_tags,
          q.ocf_source_tag,
          q.capex_source_tag,
          q.cash_basis,
          q.debt_basis,
          q.ocf_basis,
          q.capex_basis,
          q.api_verified_fields,
          q.data_status,
          q.review,
          q.source_mode,
          (m.cik IS NOT NULL) AS is_selected,
          q.source_run_id,
          q.loaded_at,
          q.capex_source_accession,
          q.capex_source_filing_date,
          q.capex_source_url,
          q.industrial_cash_source,
          q.long_term_debt_usd_m,
          q.current_assets_usd_m,
          q.current_liabilities_usd_m,
          q.ebit_usd_m,
          q.interest_expense_usd_m,
          q.da_usd_m
        FROM public.company_quarterly_facts AS q
        LEFT JOIN public.sector_annual_membership AS m
          ON m.sic = q.sic
         AND m.ranking_year = q.fiscal_year
         AND m.cik = q.cik
         AND m.is_selected
        """
    )
    cur.execute(VIEWS_PATH.read_text(encoding="utf8"))


def load(url, settings, rows, manifest, run, validation=None, rankings=None, candidates=(), history=()):
    import psycopg
    from psycopg import sql

    integers = {"ranking_year", "revenue_rank", "fiscal_year", "fiscal_quarter"}
    dates = {"period_end", "filing_date", "revenue_filing_date"}
    numerics = set(data.ALL_MONEY) | {"cash_to_current_debt"}
    definitions = []
    for name in data.FIELDS:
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
    columns = list(data.FIELDS) + ["is_selected", "source_run_id", "dataset_signature"]
    identifiers = sql.SQL(", ").join(map(sql.Identifier, columns))
    updates = sql.SQL(", ").join(
        sql.SQL("{}=EXCLUDED.{}").format(sql.Identifier(k), sql.Identifier(k))
        for k in columns
        if k not in data.KEYS
    )
    statement = sql.SQL(
        "INSERT INTO public.sector_financials ({}) VALUES ({}) ON CONFLICT (sic,ranking_year,cik,fiscal_quarter) DO UPDATE SET {},loaded_at=now()"
    ).format(identifiers, sql.SQL(", ").join(sql.Placeholder() for _ in columns), updates)
    sig = data.signature(settings)
    values = [
        tuple(row[k] for k in data.FIELDS) + (True, run["id"], sig)
        for row in rows
    ]
    all_facts = [*rows, *history]
    sic_by_accession = {row["accession"]: row["sic"] for row in all_facts}
    validation = validation or {}
    recovery_items = validation.get("recovery_queue", [])
    coverage_json = json.dumps(validation.get("metric_coverage", {}))
    with psycopg.connect(url, sslmode="require", connect_timeout=30) as conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout='120s'")
            cur.execute("SET LOCAL lock_timeout='30s'")
            cur.execute("SELECT pg_advisory_xact_lock(731904263)")
            cur.execute(
                sql.SQL("CREATE TABLE IF NOT EXISTS public.sector_financials ({})").format(
                    sql.SQL(", ").join(definitions)
                )
            )
            cur.execute(
                "CREATE TABLE IF NOT EXISTS public.sector_dataset_loads (signature text PRIMARY KEY, config jsonb NOT NULL, row_count integer NOT NULL,data_digest text NOT NULL,source_run_id bigint NOT NULL,manifest jsonb NOT NULL,metric_coverage jsonb,loaded_at timestamptz NOT NULL DEFAULT now())"
            )
            apply_migrations(cur)
            # Retain old observations while changing which annual companies belong to the current top-N view.
            cur.execute(
                "UPDATE public.sector_financials SET is_selected=false,revenue_rank=NULL WHERE sic=ANY(%s) AND ranking_year BETWEEN %s AND %s",
                (settings["sic_codes"], settings["start_year"], settings["end_year"]),
            )
            cur.executemany(statement, values)
            cur.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS sector_selected_rank ON public.sector_financials(sic,ranking_year,revenue_rank,fiscal_quarter) WHERE is_selected"
            )
            actual = selected_rows(cur, settings)
            digest = data.row_digest(rows)
            if len(actual) != len(rows) or data.row_digest(actual) != digest:
                raise ValueError(
                    "Neon readback differs from the validated dataset. Transaction will roll back."
                )
            cur.execute(
                "INSERT INTO public.sector_dataset_loads(signature,config,row_count,data_digest,source_run_id,manifest,metric_coverage) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT(signature) DO UPDATE SET config=EXCLUDED.config,row_count=EXCLUDED.row_count,data_digest=EXCLUDED.data_digest,source_run_id=EXCLUDED.source_run_id,manifest=EXCLUDED.manifest,metric_coverage=EXCLUDED.metric_coverage,loaded_at=now()",
                (
                    sig,
                    json.dumps(settings),
                    len(rows),
                    digest,
                    run["id"],
                    json.dumps(manifest),
                    coverage_json,
                ),
            )
            cur.execute("DELETE FROM public.sector_audit_queue WHERE dataset_signature=%s", (sig,))
            if recovery_items:
                cur.executemany(
                    """
                    INSERT INTO public.sector_audit_queue (
                      dataset_signature, sic, cik, company, accession, period_end,
                      field, filing_url, review, next_step, candidates
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (dataset_signature, accession, field) DO UPDATE SET
                      sic=EXCLUDED.sic, company=EXCLUDED.company, period_end=EXCLUDED.period_end,
                      filing_url=EXCLUDED.filing_url, review=EXCLUDED.review,
                      next_step=EXCLUDED.next_step, candidates=EXCLUDED.candidates, loaded_at=now()
                    """,
                    [
                        (
                            sig,
                            sic_by_accession.get(item["accession"], ""),
                            item["cik"],
                            item["company"],
                            item["accession"],
                            item["period_end"],
                            item["field"],
                            item["filing_url"],
                            item["review"],
                            item["next_step"],
                            json.dumps(item.get("candidates", [])),
                        )
                        for item in recovery_items
                    ],
                )
            upsert_company_quarterly_facts(cur, all_facts, run["id"], source_mode="sector_fsds")
            cur.executemany(
                """
                INSERT INTO public.sector_revenue_filing_facts (
                  sic, ranking_year, cik, revenue_source_accession, revenue_filing_date,
                  annual_revenue_usd_m, revenue_source_url
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                [
                    (r["sic"], int(r["ranking_year"]), r["cik"], r["revenue_source_accession"],
                     r["revenue_filing_date"], r["annual_revenue_usd_m"], r["revenue_source_url"])
                    for r in candidates if r["eligibility"] == "eligible"
                ],
            )
            if rankings:
                cur.execute(
                    "UPDATE public.sector_annual_membership SET is_selected=false, revenue_rank=NULL "
                    "WHERE sic=ANY(%s) AND ranking_year BETWEEN %s AND %s",
                    (settings["sic_codes"], settings["start_year"], settings["end_year"]),
                )
                cur.executemany(
                    """
                    INSERT INTO public.sector_annual_membership (
                      sic, industry, ranking_year, cik, company, revenue_rank,
                      annual_revenue_usd_m, revenue_tag, revenue_source_accession,
                      revenue_filing_date, revenue_source_url, is_selected,
                      dataset_signature, source_run_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s)
                    ON CONFLICT (sic, ranking_year, cik) DO UPDATE SET
                      industry=EXCLUDED.industry, company=EXCLUDED.company,
                      revenue_rank=EXCLUDED.revenue_rank, annual_revenue_usd_m=EXCLUDED.annual_revenue_usd_m,
                      revenue_tag=EXCLUDED.revenue_tag, revenue_source_accession=EXCLUDED.revenue_source_accession,
                      revenue_filing_date=EXCLUDED.revenue_filing_date, revenue_source_url=EXCLUDED.revenue_source_url,
                      is_selected=true, dataset_signature=EXCLUDED.dataset_signature,
                      source_run_id=EXCLUDED.source_run_id, loaded_at=now()
                    """,
                    [
                        (
                            r["sic"], r["industry"], int(r["ranking_year"]), r["cik"], r["company"],
                            int(r["revenue_rank"]), r["annual_revenue_usd_m"], r["revenue_tag"],
                            r["revenue_source_accession"], r["revenue_filing_date"],
                            r["revenue_source_url"], sig, run["id"],
                        )
                        for r in rankings
                    ],
                )
            create_reporting_views(cur)
    data.note(
        f"Committed and reconciled {len(rows)} rows in public.sector_financials (audit queue: {len(recovery_items)} items). Power BI can use public.v_sector_financials. Metric-review rows: {sum(r['data_status']=='review' for r in rows)}."
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-year", type=int, required=True)
    parser.add_argument("--end-year", type=int, required=True)
    parser.add_argument("--industries", required=True)
    parser.add_argument("--top-n", type=int, default=5)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--source-run-id", type=int)
    args = parser.parse_args()
    settings = data.config(args.start_year, args.end_year, args.industries, args.top_n)
    url = os.environ.get("NEON_DATABASE_URL", "").strip()
    if not url and not args.preview:
        raise ValueError("Set the NEON_DATABASE_URL Actions secret.")
    if url and not args.source_run_id and already_loaded(url, settings):
        data.note(
            "The requested industry/year/top-N dataset is already loaded and its values reconcile. Skipped extraction and loading."
        )
        return
    github = GitHub()
    workflows = [
        w for w in github.pages("/actions/workflows", "workflows") if w["name"] == WORKFLOW
    ]
    if len(workflows) != 1:
        raise ValueError("Expected one workflow named " + WORKFLOW)
    workflow_id = workflows[0]["id"]

    def acceptable(run):
        return (
            run["workflow_id"] == workflow_id
            and run["head_branch"] == BRANCH
            and run["status"] == "completed"
            and run["conclusion"] == "success"
            and run["head_repository"]["full_name"] == github.repo
        )

    folder = Path("selected-data")
    selected = None
    if args.source_run_id:
        runs = [json.loads(github.call(f"/actions/runs/{args.source_run_id}"))]
    else:
        runs = json.loads(
            github.call(
                f"/actions/workflows/{workflow_id}/runs?"
                + urlencode({"branch": BRANCH, "status": "success", "per_page": 20})
            )
        )["workflow_runs"]
    for run in runs:
        if not acceptable(run):
            if args.source_run_id:
                raise ValueError("Explicit run is not an eligible successful sector extraction.")
            continue
        content = github.artifact(run)
        if content is None:
            continue
        unpack(content, folder)
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
        if manifest.get("signature") == data.signature(settings):
            selected = run
            break
    if selected is None:
        if args.source_run_id:
            raise ValueError("Explicit run has no matching unexpired artifact.")
        if args.preview:
            data.note(
                "Preview: a fresh industry discovery and annual ranking run is needed. Run with preview_only unchecked to extract and load."
            )
            return
        request_id = "Sector request " + uuid.uuid4().hex
        github.call(
            f"/actions/workflows/{workflow_id}/dispatches",
            {
                "ref": BRANCH,
                "inputs": {
                    "start_year": str(args.start_year),
                    "end_year": str(args.end_year),
                    "industries": args.industries,
                    "top_n": str(args.top_n),
                    "request_id": request_id,
                },
            },
        )
        data.note("Dispatched annual company discovery and extraction. Request " + request_id)
        deadline = time.monotonic() + 130 * 60
        run_id = None
        while time.monotonic() < deadline:
            if run_id is None:
                runs = json.loads(
                    github.call(
                        f"/actions/workflows/{workflow_id}/runs?"
                        + urlencode(
                            {"branch": BRANCH, "event": "workflow_dispatch", "per_page": 100}
                        )
                    )
                )["workflow_runs"]
                matches = [r for r in runs if r["display_title"] == request_id]
                if len(matches) > 1:
                    raise ValueError("Ambiguous extraction request.")
                if matches:
                    run_id = matches[0]["id"]
                    data.note("Following extraction " + matches[0]["html_url"])
            if run_id is not None:
                run = json.loads(github.call(f"/actions/runs/{run_id}"))
                if run["status"] == "completed":
                    if not acceptable(run):
                        raise ValueError("Extraction failed. Inspect " + run["html_url"])
                    content = github.artifact(run)
                    if content is None:
                        raise ValueError("Successful extraction has no available artifact.")
                    unpack(content, folder)
                    selected = run
                    break
            time.sleep(15)
        if selected is None:
            raise TimeoutError("Extraction exceeded the 130-minute wait limit.")
    rows, manifest = data.load_csv_bundle(folder, settings)
    history = data.load_continuous_history(folder, manifest, rows)
    data.note(
        f"Selected [source run #{selected['run_number']}]({selected['html_url']}). Revalidated {len(rows)} rows, annual ranking membership and CSV checksums."
    )
    if args.preview:
        data.note(
            "Preview completed. Set source_run_id="
            + str(selected["id"])
            + " and uncheck preview_only to load this exact source."
        )
        return
    validation = json.loads((folder / "validation.json").read_text(encoding="utf8"))
    with (folder / "annual-rankings.csv").open(encoding="utf8", newline="") as handle:
        import csv as _csv
        rankings = list(_csv.DictReader(handle))
    with (folder / "ranking-candidates.csv").open(encoding="utf8", newline="") as handle:
        candidates = list(_csv.DictReader(handle))
    load(url, settings, rows, manifest, selected, validation=validation, rankings=rankings,
         candidates=candidates, history=history)


if __name__ == "__main__":
    main()
