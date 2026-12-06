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
        if set(bundle.namelist()) != expected or len(bundle.namelist()) != len(expected):
            raise ValueError("Unexpected source artifact contents.")
        if sum(x.file_size for x in bundle.infolist()) > 100_000_000:
            raise ValueError("Uncompressed artifact is too large.")
        folder.mkdir(parents=True, exist_ok=True)
        for name in expected:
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


def load(url, settings, rows, manifest, run):
    import psycopg
    from psycopg import sql

    integers = {"ranking_year", "revenue_rank", "fiscal_year", "fiscal_quarter"}
    dates = {"period_end", "filing_date", "revenue_filing_date"}
    numerics = set(data.MONEY) | {"cash_to_current_debt"}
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
    values = [
        tuple(row[k] for k in data.FIELDS) + (True, run["id"], data.signature(settings))
        for row in rows
    ]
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
                "CREATE TABLE IF NOT EXISTS public.sector_dataset_loads (signature text PRIMARY KEY, config jsonb NOT NULL, row_count integer NOT NULL,data_digest text NOT NULL,source_run_id bigint NOT NULL,manifest jsonb NOT NULL,loaded_at timestamptz NOT NULL DEFAULT now())"
            )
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
                "INSERT INTO public.sector_dataset_loads(signature,config,row_count,data_digest,source_run_id,manifest) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(signature) DO UPDATE SET config=EXCLUDED.config,row_count=EXCLUDED.row_count,data_digest=EXCLUDED.data_digest,source_run_id=EXCLUDED.source_run_id,manifest=EXCLUDED.manifest,loaded_at=now()",
                (
                    data.signature(settings),
                    json.dumps(settings),
                    len(rows),
                    digest,
                    run["id"],
                    json.dumps(manifest),
                ),
            )
            cur.execute(
                "CREATE OR REPLACE VIEW public.v_sector_financials AS SELECT * FROM public.sector_financials WHERE is_selected"
            )
    data.note(
        f"Committed and reconciled {len(rows)} rows in public.sector_financials. Power BI can use public.v_sector_financials. Metric-review rows: {sum(r['data_status']=='review' for r in rows)}."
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
    load(url, settings, rows, manifest, selected)


if __name__ == "__main__":
    main()
