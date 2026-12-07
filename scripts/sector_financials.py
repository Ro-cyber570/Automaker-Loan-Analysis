"""Annual SEC industry selection and quarterly extraction. Python standard library only."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import re
import time
import zipfile
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

VERSION = "sector-v3"

# Exact, mutually exclusive business scopes from Ford and GM balance sheets.
# Each partition must also reconcile against the consolidated current liabilities.
DEBT_PARTITIONS = {
    "37996": (
        (("BusinessSegments=CompanyExcludingFordCredit;", "BusinessSegments=FordCredit;"),
         ("BusinessSegments=CompanyExcludingFordCredit;ConsolidationItems=OperatingSegments;",
          "BusinessSegments=FordCredit;ConsolidationItems=OperatingSegments;")),
        ("AccountsPayableAndAccruedLiabilitiesCurrent", "OtherLiabilitiesCurrent"),
    ),
    "1467858": (
        (("BusinessGroup=Automotive;", "BusinessGroup=GmFinancial;"),),
        ("AccountsPayableCurrent", "AccruedLiabilitiesCurrent"),
    ),
}
REVENUE_TAGS = (
    "Revenues",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
)
CASH_TAGS = ("CashAndCashEquivalentsAtCarryingValue",)
OCF_TAGS = ("NetCashProvidedByUsedInOperatingActivities",)
CAPEX_TAGS = ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets")
REVENUE_LABELS = (
    "totalrevenues",
    "totalrevenue",
    "totalnetsales",
    "netsales",
    "netrevenues",
    "netrevenue",
    "revenues",
    "revenue",
    "salesandrevenues",
    "salesandrevenue",
    "totalsalesandrevenues",
    "sales",
)
KEYS = ("sic", "ranking_year", "cik", "fiscal_quarter")
MONEY = (
    "annual_revenue_usd_m",
    "cash_usd_m",
    "current_debt_usd_m",
    "ocf_ytd_usd_m",
    "capex_ytd_usd_m",
    "ocf_quarter_usd_m",
    "capex_quarter_usd_m",
    "free_cash_flow_usd_m",
)
FIELDS = (
    "sic",
    "industry",
    "ranking_year",
    "revenue_rank",
    "company",
    "cik",
    "fiscal_year",
    "fiscal_quarter",
    "period_end",
    "accession",
    "filing_date",
    "filing_url",
    "annual_revenue_usd_m",
    "revenue_tag",
    "revenue_source_accession",
    "revenue_filing_date",
    "revenue_source_url",
    "cash_usd_m",
    "current_debt_usd_m",
    "cash_to_current_debt",
    "ocf_ytd_usd_m",
    "capex_ytd_usd_m",
    "ocf_quarter_usd_m",
    "capex_quarter_usd_m",
    "free_cash_flow_usd_m",
    "cash_source_tag",
    "debt_source_tags",
    "ocf_source_tag",
    "capex_source_tag",
    "api_verified_fields",
    "data_status",
    "review",
)


def config(first, last, industries, top_n):
    sics = sorted({str(int(x.strip())).zfill(4) for x in industries.split(",") if x.strip()})
    if not sics or any(not re.fullmatch(r"\d{4}", s) for s in sics):
        raise ValueError("Enter comma-separated SEC SIC codes.")
    if not 2009 <= first <= last <= date.today().year:
        raise ValueError("Choose fiscal years from 2009 through the current year.")
    if not 1 <= top_n <= 50:
        raise ValueError("top_n must be between 1 and 50.")
    return dict(start_year=first, end_year=last, sic_codes=sics, top_n=top_n, version=VERSION)


def signature(settings):
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def fetch(url, agent, destination=None):
    for attempt in range(3):
        time.sleep(0.2)
        try:
            req = Request(url, headers={"User-Agent": agent, "Accept": "*/*"})
            with urlopen(req, timeout=180) as response:
                if destination is None:
                    return response.read()
                tmp = destination.with_suffix(".part")
                with tmp.open("wb") as handle:
                    while chunk := response.read(1024 * 1024):
                        handle.write(chunk)
                tmp.replace(destination)
                return destination
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(3 * (attempt + 1))


def table(bundle, name):
    with bundle.open(name) as handle:
        yield from csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8-sig"), delimiter="\t")


def normalize(value):
    return re.sub("[^a-z0-9]", "", value.lower())


def read_quarter(path, settings):
    """Keep primary-statement facts for historical industry filers, including delisted filers."""
    records = {}
    with zipfile.ZipFile(path) as bundle:
        for sub in table(bundle, "sub.txt"):
            if (
                sub["form"] not in ("10-K", "10-Q")
                or sub.get("sic", "").zfill(4) not in settings["sic_codes"]
                or not sub.get("fy", "").isdigit()
            ):
                continue
            if not settings["start_year"] <= int(sub["fy"]) <= settings["end_year"]:
                continue
            fp = sub.get("fp", "")
            if (sub["form"] == "10-K" and fp != "FY") or (
                sub["form"] == "10-Q" and fp not in ("Q1", "Q2", "Q3")
            ):
                continue
            fields = ("adsh", "cik", "name", "sic", "fy", "fp", "form", "period", "filed")
            records[sub["adsh"]] = dict((key, sub[key]) for key in fields)
            records[sub["adsh"]]["lines"] = []
            records[sub["adsh"]]["facts"] = {}
        for pre in table(bundle, "pre.txt"):
            record = records.get(pre["adsh"])
            if record is not None and pre["stmt"] in ("IS", "BS", "CF") and pre["inpth"] == "0":
                record["lines"].append(
                    {k: pre[k] for k in ("stmt", "tag", "version", "plabel", "report", "line")}
                )
        accepted = {
            adsh: {(p["tag"], p["version"]) for p in sub["lines"]} for adsh, sub in records.items()
        }
        for num in table(bundle, "num.txt"):
            record = records.get(num["adsh"])
            if (
                record is None
                or num.get("coreg")
                or num["uom"] != "USD"
                or num["ddate"] != record["period"]
                or not num.get("value")
                or (num["tag"], num["version"]) not in accepted[num["adsh"]]
            ):
                continue
            segment = num.get("segments")
            if segment:
                partition = DEBT_PARTITIONS.get(record["cik"].lstrip("0"))
                if (not partition or num["tag"] != "DebtCurrent" or num["qtrs"] != "0"
                        or not num["version"].startswith("us-gaap/")
                        or not any(segment in pair for pair in partition[0])):
                    continue
                scoped = record.setdefault("debt_components", {}).setdefault(num["version"], {})
                scoped.setdefault(segment, []).append(num["value"])
                continue
            value = Decimal(num["value"])
            if not value.is_finite():
                raise ValueError("Nonfinite SEC numeric value in " + num["adsh"])
            key = "|".join((num["tag"], num["version"], num["qtrs"]))
            values = record["facts"].setdefault(key, [])
            if str(value) not in values:
                values.append(str(value))
    return list(records.values())


def fact(record, tag, version, quarters):
    vals = record["facts"].get(f"{tag}|{version}|{quarters}", [])
    values = {Decimal(x) for x in vals}
    if len(values) != 1:
        return None
    return next(iter(values))


def choose(record, tags, quarters, statement):
    for tag in tags:
        matches = [
            (p, fact(record, p["tag"], p["version"], quarters))
            for p in record["lines"]
            if p["stmt"] == statement and p["tag"] == tag and p["version"].startswith("us-gaap")
        ]
        values = {value for _, value in matches if value is not None}
        if len(values) == 1:
            return next(iter(values)), tag
        if len(values) > 1:
            raise ValueError(f"Conflicting {tag} facts in {record['adsh']}")
    return None, ""


def annual_revenue(record):
    # Prefer a consolidated total-revenue presentation row, including custom total tags.
    lines = [p for p in record["lines"] if p["stmt"] == "IS"]
    for line in lines:
        if normalize(line["plabel"]) in REVENUE_LABELS or line["tag"] in REVENUE_TAGS:
            key = f"{line['tag']}|{line['version']}|4"
            values = {Decimal(value) for value in record["facts"].get(key, [])}
            if len(values) > 1:
                raise ValueError("Ambiguous consolidated annual revenue in " + record["adsh"])
    for label in REVENUE_LABELS:
        candidates = [
            (p, fact(record, p["tag"], p["version"], 4))
            for p in lines
            if normalize(p["plabel"]) == label
        ]
        values = {v for _, v in candidates if v is not None}
        if len(values) > 1:
            raise ValueError("Conflicting annual revenue totals in " + record["adsh"])
        if len(values) == 1:
            value = next(iter(values))
            return value, next(p["tag"] for p, v in candidates if v == value)
    return choose(record, REVENUE_TAGS, 4, "IS")


def select_rankings(records, settings, industries):
    annual = {}
    for record in records:
        if record["form"] != "10-K":
            continue
        key = record["sic"].zfill(4), int(record["fy"]), record["cik"].zfill(10)
        if key not in annual or (record["filed"], record["adsh"]) < (
            annual[key]["filed"],
            annual[key]["adsh"],
        ):
            annual[key] = record
    groups = defaultdict(list)
    candidates = []
    for (sic, year, cik), record in sorted(annual.items()):
        value, tag = annual_revenue(record)
        status = (
            "eligible" if value is not None and value > 0 else "no_resolved_positive_annual_revenue"
        )
        item = dict(
            sic=sic,
            industry=industries[sic],
            ranking_year=year,
            company=record["name"],
            cik=cik,
            annual_revenue_usd_m=None if value is None else value / Decimal(1_000_000),
            revenue_tag=tag,
            revenue_source_accession=record["adsh"],
            revenue_filing_date=iso(record["filed"]),
            revenue_source_url=filing_url(record),
            eligibility=status,
        )
        candidates.append(item)
        if status == "eligible":
            groups[sic, year].append(item)
    selected = []
    for sic in settings["sic_codes"]:
        for year in range(settings["start_year"], settings["end_year"] + 1):
            members = groups[sic, year]
            if not members:
                raise ValueError(
                    f"No eligible annual revenue reporters found for SIC {sic}, FY{year}. Annual filings may be unavailable."
                )
            members.sort(key=lambda r: (-r["annual_revenue_usd_m"], r["cik"]))
            for rank, item in enumerate(members[: settings["top_n"]], 1):
                selected.append(dict(item, revenue_rank=rank))
    return selected, candidates


def iso(value):
    return datetime.strptime(value, "%Y%m%d").date().isoformat()


def filing_url(record):
    return f"https://www.sec.gov/Archives/edgar/data/{int(record['cik'])}/{record['adsh'].replace('-', '')}/{record['adsh']}-index.html"


def current_debt(record):
    total_tags = {"DebtCurrent", "LongTermDebtAndShortTermBorrowingsCurrent"}
    total_labels = {
        "totalcurrentdebt", "totaldebtpayablewithinoneyear",
        "shorttermborrowingsandcurrentportionoflongtermdebt",
        "shorttermdebtandcurrentportionoflongtermdebt",
    }
    totals = {}
    for line in record["lines"]:
        if line["stmt"] != "BS":
            continue
        standard_total = line["version"].startswith("us-gaap/") and line["tag"] in total_tags
        if not standard_total and normalize(line["plabel"]) not in total_labels:
            continue
        key = f"{line['tag']}|{line['version']}|0"
        for raw in record["facts"].get(key, []):
            totals.setdefault(Decimal(raw), set()).add(line["tag"])
    if len(totals) == 1:
        value, tags = next(iter(totals.items()))
        return value, sorted(tags)[0], ""
    if totals:
        return None, "", "conflicting consolidated current debt totals"
    partition = DEBT_PARTITIONS.get(record["cik"].lstrip("0"))
    if partition:
        for version, scoped in record.get("debt_components", {}).items():
            for pair in partition[0]:
                if set(scoped) != set(pair):
                    continue
                components = [{Decimal(v) for v in scoped[member]} for member in pair]
                if any(len(values) != 1 for values in components):
                    continue
                amounts = [next(iter(values)) for values in components]
                if any(not amount.is_finite() or amount < 0 for amount in amounts):
                    continue
                tags = ("LiabilitiesCurrent", *partition[1])
                bs_tags = {line["tag"] for line in record["lines"]
                           if line["stmt"] == "BS" and line["version"] == version}
                if not {"DebtCurrent", *tags} <= bs_tags:
                    continue
                total, first, second = (fact(record, tag, version, 0) for tag in tags)
                if None not in (total, first, second) and sum(amounts) == total - first - second:
                    evidence = "+".join(f"DebtCurrent[{member}]" for member in pair)
                    return sum(amounts), evidence, ""
    return None, "", "current debt mapping requires review: no verified consolidated total"


def quarterly_rows(records, rankings):
    filings = {}
    for record in records:
        q = 4 if record["fp"] == "FY" else int(record["fp"][1])
        key = record["cik"].zfill(10), int(record["fy"]), q
        if key not in filings or (record["filed"], record["adsh"]) < (
            filings[key]["filed"],
            filings[key]["adsh"],
        ):
            filings[key] = record
    rows, errors = [], []
    for selected in rankings:
        prior_ocf, prior_capex = Decimal(0), Decimal(0)
        prior_capex_tag = None
        prior_end = None
        for quarter in range(1, 5):
            key = selected["cik"], selected["ranking_year"], quarter
            record = filings.get(key)
            if record is None:
                errors.append(
                    dict(check="missing_quarter", cik=key[0], year=key[1], quarter=quarter)
                )
                prior_ocf, prior_capex = None, None
                continue
            review = []
            cash, cash_tag = choose(record, CASH_TAGS, 0, "BS")
            ocf, ocf_tag = choose(record, OCF_TAGS, quarter, "CF")
            capex, capex_tag = choose(record, CAPEX_TAGS, quarter, "CF")
            debt, debt_tags, issue = current_debt(record)
            if issue:
                review.append(issue)
            for name, value in [
                ("cash", cash),
                ("operating cash flow YTD", ocf),
                ("capital spending YTD", capex),
            ]:
                if value is None:
                    review.append(name + " mapping requires review")
            for name, value in [
                ("cash", cash),
                ("current debt", debt),
                ("capital spending YTD", capex),
            ]:
                if value is not None and value < 0:
                    errors.append(dict(check="negative_" + name, accession=record["adsh"]))
            ocf_q = None if ocf is None or prior_ocf is None else ocf - prior_ocf
            capex_q = None if capex is None or prior_capex is None else capex - prior_capex
            if quarter > 1 and capex_q is not None and capex_tag != prior_capex_tag:
                capex_q = None
                review.append("capital spending concept changed between YTD filings")
            prior_capex_tag = capex_tag
            if capex_q is not None and capex_q < 0:
                review.append("negative quarterly capital spending requires review")
            if (ocf is not None and prior_ocf is None) or (
                capex is not None and prior_capex is None
            ):
                review.append("prior YTD input unavailable")
            if prior_end and record["period"] <= prior_end:
                errors.append(dict(check="nonincreasing_period", accession=record["adsh"]))
            prior_end = record["period"]
            prior_ocf, prior_capex = ocf, capex
            million = lambda value: None if value is None else value / Decimal(1_000_000)
            row = {
                k: selected[k]
                for k in (
                    "sic",
                    "industry",
                    "ranking_year",
                    "revenue_rank",
                    "company",
                    "cik",
                    "annual_revenue_usd_m",
                    "revenue_tag",
                    "revenue_source_accession",
                    "revenue_filing_date",
                    "revenue_source_url",
                )
            }
            row.update(
                fiscal_year=int(record["fy"]),
                fiscal_quarter=quarter,
                period_end=iso(record["period"]),
                accession=record["adsh"],
                filing_date=iso(record["filed"]),
                filing_url=filing_url(record),
                cash_usd_m=million(cash),
                current_debt_usd_m=million(debt),
                cash_to_current_debt=cash / debt if cash is not None and debt else None,
                ocf_ytd_usd_m=million(ocf),
                capex_ytd_usd_m=million(capex),
                ocf_quarter_usd_m=million(ocf_q),
                capex_quarter_usd_m=million(capex_q),
                free_cash_flow_usd_m=million(
                    None if ocf_q is None or capex_q is None else ocf_q - capex_q
                ),
                cash_source_tag=cash_tag,
                debt_source_tags=debt_tags,
                ocf_source_tag=ocf_tag,
                capex_source_tag=capex_tag,
                api_verified_fields="",
                data_status="review" if review else "complete",
                review="; ".join(review),
            )
            rows.append(row)
    return rows, errors


def crosscheck_api(rows, agent, cache):
    """Compare resolved metrics with the exact accession and period in Company Facts."""
    payloads = {}
    for cik in sorted({r["cik"] for r in rows}):
        path = cache / ("companyfacts-" + cik + ".json")
        if not path.exists():
            note("Cross-checking Company Facts for CIK " + cik)
            fetch(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", agent, path)
        payload = json.loads(path.read_text(encoding="utf8"))
        if int(payload["cik"]) != int(cik):
            raise ValueError("Company Facts CIK mismatch.")
        payloads[cik] = payload["facts"].get("us-gaap", {})
    annual_starts = {}
    for row in rows:
        if row["fiscal_quarter"] != 4:
            continue
        concepts = payloads[row["cik"]]
        starts = set()
        for fact_row in concepts.get(row["ocf_source_tag"], {}).get("units", {}).get("USD", []):
            if (
                fact_row.get("accn") == row["accession"]
                and fact_row.get("end") == row["period_end"]
                and fact_row.get("start")
            ):
                length = (
                    date.fromisoformat(fact_row["end"]) - date.fromisoformat(fact_row["start"])
                ).days
                if 300 <= length <= 400:
                    starts.add(fact_row["start"])
        if len(starts) == 1:
            annual_starts[row["cik"], row["fiscal_year"]] = next(iter(starts))
    errors = []
    for row in rows:
        concepts = payloads[row["cik"]]
        start = annual_starts.get((row["cik"], row["fiscal_year"]))
        verified = []
        checks = [
            ("cash_usd_m", row["cash_source_tag"], None, row["accession"], row["period_end"]),
            ("ocf_ytd_usd_m", row["ocf_source_tag"], start, row["accession"], row["period_end"]),
            (
                "capex_ytd_usd_m",
                row["capex_source_tag"],
                start,
                row["accession"],
                row["period_end"],
            ),
        ]
        if "+" not in row["debt_source_tags"]:
            checks.append(
                (
                    "current_debt_usd_m",
                    row["debt_source_tags"],
                    None,
                    row["accession"],
                    row["period_end"],
                )
            )
        if row["fiscal_quarter"] == 4:
            checks.append(
                (
                    "annual_revenue_usd_m",
                    row["revenue_tag"],
                    start,
                    row["revenue_source_accession"],
                    row["period_end"],
                )
            )
        for field, tag, begin, accession, end in checks:
            if row[field] is None or not tag:
                continue
            if field not in ("cash_usd_m", "current_debt_usd_m") and begin is None:
                continue
            values = {
                Decimal(str(v["val"]))
                for v in concepts.get(tag, {}).get("units", {}).get("USD", [])
                if v.get("accn") == accession and v.get("end") == end and v.get("start") == begin
            }
            if not values:
                continue
            expected = row[field] * Decimal(1_000_000)
            if values != {expected}:
                errors.append(
                    {
                        "check": "companyfacts_disagreement",
                        "field": field,
                        "cik": row["cik"],
                        "accession": accession,
                        "period": end,
                    }
                )
            else:
                verified.append(field)
        row["api_verified_fields"] = ",".join(verified)
    return errors


def write_csv(path, rows, fields=None):
    if not rows and not fields:
        return
    with path.open("w", newline="", encoding="utf8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def note(message):
    print(message, flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as handle:
            handle.write(message + "\n\n")


def industry_directory(agent):
    html = fetch(
        "https://www.sec.gov/search-filings/standard-industrial-classification-sic-code-list", agent
    ).decode()
    import html as html_module

    result = {}
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.S | re.I):
        cells = [
            html_module.unescape(re.sub("<[^>]+>", "", c)).strip()
            for c in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S | re.I)
        ]
        if len(cells) >= 3 and cells[0].isdigit():
            result[cells[0].zfill(4)] = cells[2]
    if not result:
        raise ValueError("Could not parse the SEC SIC directory.")
    return result


def metric_coverage(rows):
    """Count available observations per industry and field, preserving reported zeros."""
    groups = {}
    for row in rows:
        group = groups.setdefault(row["sic"], {"rows": 0, "available": {}})
        group["rows"] += 1
        for field in (*MONEY, "cash_to_current_debt"):
            counts = group["available"]
            counts[field] = counts.get(field, 0) + int(row[field] is not None)
    return groups


def extract(settings, agent, cache, out):
    cache.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    industries = industry_directory(agent)
    for sic in settings["sic_codes"]:
        if sic not in industries:
            raise ValueError("Unknown SEC SIC " + sic)
    records = []
    sources = []
    today = date.today()
    # Fiscal-year labels can end in the following calendar year; include that year's filings.
    for year in range(
        max(2009, settings["start_year"] - 1), min(settings["end_year"] + 1, today.year) + 1
    ):
        for quarter in range(1, 5):
            quarter_end = date(year, quarter * 3, (31 if quarter in (1, 4) else 30))
            if quarter_end >= today:
                continue
            label = f"{year}q{quarter}"
            path = cache / (label + ".zip")
            url = f"https://www.sec.gov/files/dera/data/financial-statement-data-sets/{label}.zip"
            compact = cache / (label + "-" + signature(settings)[:16] + ".json.gz")
            if compact.exists():
                with gzip.open(compact, "rt", encoding="utf8") as h:
                    data = json.load(h)
            else:
                if not path.exists():
                    note("Downloading SEC dataset " + label)
                    try:
                        fetch(url, agent, path)
                    except HTTPError as e:
                        if e.code == 404 and (today - quarter_end).days < 100:
                            note("Latest quarterly dataset has not been published: " + label)
                            continue
                        raise
                note("Reading SEC dataset " + label)
                data = read_quarter(path, settings)
                with gzip.open(compact, "wt", encoding="utf8") as h:
                    json.dump(data, h)
            records.extend(data)
            sources.append(url)
    rankings, candidates = select_rankings(records, settings, industries)
    rows, errors = quarterly_rows(records, rankings)
    errors.extend(crosscheck_api(rows, agent, cache))
    if len(rows) != len(rankings) * 4:
        errors.append(
            {"check": "expected_grid", "expected": len(rankings) * 4, "actual": len(rows)}
        )
    keys = [tuple(str(r[k]) for k in KEYS) for r in rows]
    if len(set(keys)) != len(keys):
        errors.append({"check": "duplicate_company_quarter"})
    write_csv(out / "sector-financials.csv", rows, FIELDS)
    write_csv(out / "annual-rankings.csv", rankings)
    write_csv(out / "ranking-candidates.csv", candidates)
    report = {
        "config": settings,
        "errors": errors,
        "row_count": len(rows),
        "expected_rows": len(rankings) * 4,
        "metric_coverage": metric_coverage(rows),
        "review_rows": sum(r["data_status"] == "review" for r in rows),
        "excluded_revenue_candidates": sum(r["eligibility"] != "eligible" for r in candidates),
    }
    (out / "validation.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in out.glob("*.csv")}
    manifest = {
        "config": settings,
        "signature": signature(settings),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": files,
        "rows": len(rows),
        "annual_selections": len(rankings),
        "validation_errors": len(errors),
        "population": "Historical 10-K filers with a resolved positive consolidated annual revenue in USD; 10-Q/FY quarterly history.",
        "ranking_policy": "Original 10-K by filing date for each CIK/fiscal year. Rank within annual SIC by revenue descending, CIK ascending. Retrospective.",
        "sources": sources,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")
    note(
        f"Extracted {len(rows)} company-quarters. Complete metric rows {len(rows)-report['review_rows']}. Rows needing metric review {report['review_rows']}. Blocking validation errors {len(errors)}."
    )
    note(
        f"Ranking candidates excluded for unresolved/nonpositive annual revenue: {report['excluded_revenue_candidates']}. See ranking-candidates.csv before interpreting ranking coverage."
    )
    if errors:
        raise ValueError("Blocking validation checks failed. Inspect validation.json.")


def load_csv_bundle(folder, settings):
    """Validate source checksums, schema, annual membership, quarter grid and arithmetic."""
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    if manifest["signature"] != signature(settings) or manifest["config"] != settings:
        raise ValueError("Artifact configuration does not match the requested industries/years.")
    required = {"sector-financials.csv", "annual-rankings.csv", "ranking-candidates.csv"}
    if set(manifest["files"]) != required or manifest["validation_errors"]:
        raise ValueError("Artifact is incomplete or has blocking validation errors.")
    for name, digest in manifest["files"].items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Artifact checksum mismatch: " + name)
    with (folder / "sector-financials.csv").open(encoding="utf8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or []) != FIELDS:
            raise ValueError("Unexpected financial CSV schema.")
        rows = list(reader)
    if len(rows) != manifest["rows"] or not rows:
        raise ValueError("Unexpected row count.")
    seen = set()
    by_member = defaultdict(dict)
    for row in rows:
        for field in ("ranking_year", "revenue_rank", "fiscal_year", "fiscal_quarter"):
            row[field] = int(row[field])
        for field in MONEY + ("cash_to_current_debt",):
            row[field] = Decimal(row[field]) if row[field] else None
            if row[field] is not None and not row[field].is_finite():
                raise ValueError("Nonfinite value.")
        if (
            row["sic"] not in settings["sic_codes"]
            or row["fiscal_year"] != row["ranking_year"]
            or not settings["start_year"] <= row["ranking_year"] <= settings["end_year"]
            or not 1 <= row["revenue_rank"] <= settings["top_n"]
            or row["fiscal_quarter"] not in (1, 2, 3, 4)
        ):
            raise ValueError("Out-of-range industry, year, rank or quarter.")
        for field in ("period_end", "filing_date", "revenue_filing_date"):
            date.fromisoformat(row[field])
        if not re.fullmatch(r"\d{10}", row["cik"]):
            raise ValueError("Invalid CIK.")
        for field in ("accession", "revenue_source_accession"):
            if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", row[field]):
                raise ValueError("Invalid accession.")
        for field, accession in [
            ("filing_url", "accession"),
            ("revenue_source_url", "revenue_source_accession"),
        ]:
            expected_url = f"https://www.sec.gov/Archives/edgar/data/{int(row['cik'])}/{row[accession].replace('-','')}/{row[accession]}-index.html"
            if row[field] != expected_url:
                raise ValueError("Unexpected source URL.")
        key = tuple(row[k] for k in KEYS)
        if key in seen:
            raise ValueError("Duplicate company-quarter.")
        seen.add(key)
        if row["annual_revenue_usd_m"] is None or row["annual_revenue_usd_m"] <= 0:
            raise ValueError("Invalid ranking revenue.")
        if row["data_status"] not in ("complete", "review"):
            raise ValueError("Invalid data status.")
        required_metrics = [row[k] for k in MONEY + ("cash_to_current_debt",)]
        if row["data_status"] == "complete" and (None in required_metrics or row["review"]):
            # A zero-debt company has an undefined coverage ratio.
            if not (
                row["current_debt_usd_m"] == 0
                and row["cash_to_current_debt"] is None
                and all(row[k] is not None for k in MONEY)
                and not row["review"]
            ):
                raise ValueError("A complete row has missing metrics or review flags.")
        if row["data_status"] == "review" and not row["review"]:
            raise ValueError("Review row has no explanation.")
        for field in ("cash_usd_m", "current_debt_usd_m"):
            if row[field] is not None and row[field] < 0:
                raise ValueError("Negative balance.")
        ocf, capex, fcf = (
            row[k] for k in ("ocf_quarter_usd_m", "capex_quarter_usd_m", "free_cash_flow_usd_m")
        )
        if ocf is not None and capex is not None:
            if fcf is None or abs(ocf - capex - fcf) > Decimal("0.000001"):
                raise ValueError("FCF mismatch.")
        elif fcf is not None:
            raise ValueError("FCF has missing inputs.")
        cash, debt, coverage = (
            row[k] for k in ("cash_usd_m", "current_debt_usd_m", "cash_to_current_debt")
        )
        if cash is not None and debt:
            if coverage is None or abs(cash / debt - coverage) > Decimal("0.000001"):
                raise ValueError("Coverage mismatch.")
        elif coverage is not None:
            raise ValueError("Coverage has missing or zero inputs.")
        by_member[row["sic"], row["ranking_year"], row["cik"]][row["fiscal_quarter"]] = row
    with (folder / "annual-rankings.csv").open(encoding="utf8", newline="") as handle:
        rankings = list(csv.DictReader(handle))
    members = {(r["sic"], int(r["ranking_year"]), r["cik"]): r for r in rankings}
    if (
        len(members) != len(rankings)
        or set(members) != set(by_member)
        or len(members) != manifest["annual_selections"]
    ):
        raise ValueError("Annual ranking membership mismatch.")
    groups = defaultdict(list)
    for key, quarters in by_member.items():
        if set(quarters) != {1, 2, 3, 4}:
            raise ValueError("Missing quarter.")
        ranked = members[key]
        groups[key[:2]].append(ranked)
        previous = None
        for q in (1, 2, 3, 4):
            row = quarters[q]
            if row["revenue_rank"] != int(ranked["revenue_rank"]) or row[
                "annual_revenue_usd_m"
            ] != Decimal(ranked["annual_revenue_usd_m"]):
                raise ValueError("Inconsistent annual ranking fields.")
            for field in (
                "company",
                "industry",
                "revenue_tag",
                "revenue_source_accession",
                "revenue_filing_date",
                "revenue_source_url",
            ):
                if row[field] != ranked[field]:
                    raise ValueError("Inconsistent annual ranking source fields.")
            if previous and row["period_end"] <= previous["period_end"]:
                raise ValueError("Nonincreasing fiscal periods.")
            for ytd, amount in [
                ("ocf_ytd_usd_m", "ocf_quarter_usd_m"),
                ("capex_ytd_usd_m", "capex_quarter_usd_m"),
            ]:
                prior = previous[ytd] if previous else Decimal(0)
                expected = None if row[ytd] is None or prior is None else row[ytd] - prior
                if (previous and ytd == "capex_ytd_usd_m"
                        and previous["capex_source_tag"] != row["capex_source_tag"]):
                    expected = None
                if expected is None:
                    if row[amount] is not None:
                        raise ValueError("Quarterly flow has missing YTD inputs.")
                elif row[amount] is None or abs(expected - row[amount]) > Decimal("0.000001"):
                    raise ValueError("Quarterly/YTD mismatch.")
            previous = row
    with (folder / "ranking-candidates.csv").open(encoding="utf8", newline="") as handle:
        candidates = list(csv.DictReader(handle))
    for sic in settings["sic_codes"]:
        for year in range(settings["start_year"], settings["end_year"] + 1):
            eligible = [
                r
                for r in candidates
                if r["sic"] == sic
                and int(r["ranking_year"]) == year
                and r["eligibility"] == "eligible"
            ]
            eligible.sort(key=lambda r: (-Decimal(r["annual_revenue_usd_m"]), r["cik"]))
            selected = sorted(groups[sic, year], key=lambda r: int(r["revenue_rank"]))
            if [r["cik"] for r in selected] != [r["cik"] for r in eligible[: settings["top_n"]]]:
                raise ValueError(
                    "Selection is not the top annual revenues among eligible candidates."
                )
            if [int(r["revenue_rank"]) for r in selected] != list(range(1, len(selected) + 1)):
                raise ValueError("Nonsequential ranks.")
    return rows, manifest


def row_digest(rows):
    def normalized(value):
        if isinstance(value, Decimal):
            return str(value.normalize())
        if isinstance(value, date):
            return value.isoformat()
        return str(value) if value is not None else None

    key_positions = [FIELDS.index(k) for k in KEYS]
    records = sorted(
        ([normalized(r.get(k)) for k in FIELDS] for r in rows),
        key=lambda values: tuple(values[i] for i in key_positions),
    )
    return hashlib.sha256(json.dumps(records, separators=(",", ":")).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-year", type=int, required=True)
    parser.add_argument("--end-year", type=int, required=True)
    parser.add_argument("--industries", required=True)
    parser.add_argument("--top-n", type=int, default=5)
    parser.add_argument("--cache", type=Path, default=Path(".sector-cache"))
    parser.add_argument("--output", type=Path, default=Path("output"))
    args = parser.parse_args()
    settings = config(args.start_year, args.end_year, args.industries, args.top_n)
    agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if "@" not in agent or "\n" in agent or "\r" in agent:
        raise ValueError("Set SEC_USER_AGENT to a project name and contact email.")
    try:
        extract(settings, agent, args.cache, args.output)
        rows, _ = load_csv_bundle(args.output, settings)
        note(
            f"Validated {len(rows)} rows and annual top-revenue selections. Rows with unresolved metric mappings are explicitly marked review."
        )
    except Exception as error:
        args.output.mkdir(parents=True, exist_ok=True)
        path = args.output / "validation.json"
        report = (
            json.loads(path.read_text(encoding="utf8"))
            if path.exists()
            else {"config": settings, "errors": []}
        )
        report["errors"].append({"check": "pipeline_exception", "detail": str(error)})
        path.write_text(json.dumps(report, indent=2), encoding="utf8")
        manifest_path = args.output / "manifest.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf8"))
            manifest["validation_errors"] = len(report["errors"])
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf8")
        note("Extraction/validation failed. Inspect the output artifact and step log.")
        raise


if __name__ == "__main__":
    main()
