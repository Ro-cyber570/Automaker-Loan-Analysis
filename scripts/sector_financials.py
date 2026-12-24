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
from contextlib import nullcontext
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from filing_liquidity import industrial_cash

MAPPINGS_PATH = Path(__file__).resolve().parents[1] / "config" / "xbrl_mappings.json"


def load_mappings(path=MAPPINGS_PATH):
    return json.loads(path.read_text(encoding="utf8"))


MAPPINGS = load_mappings()
VERSION = MAPPINGS["version"]

_DEBT_RULES = MAPPINGS["debt_rules"]
DEBT_PARTITIONS = {
    cik: (
        tuple(tuple(pair) for pair in rule["segment_pairs"]),
        tuple(rule["other_liability_tags"]),
    )
    for cik, rule in _DEBT_RULES["partitions"].items()
}
DEBT_BALANCE_CHECKS = {
    cik: tuple(rule["other_tags"]) for cik, rule in _DEBT_RULES["balance_checks"].items()
}
DEBT_COMPONENT_TAGS = {
    cik: tuple(rule["debt_tags"]) for cik, rule in _DEBT_RULES["balance_checks"].items()
}
REVENUE_TAGS = tuple(MAPPINGS["revenue_tags"])
CASH_ENTRIES = tuple(MAPPINGS["cash_rules"]["standard_tags"])
CASH_TAGS = tuple(entry["tag"] for entry in CASH_ENTRIES)
CASH_BASIS = {entry["tag"]: entry["basis"] for entry in CASH_ENTRIES}
CASH_OVERRIDES = MAPPINGS["cash_rules"]["cik_overrides"]
OCF_ENTRIES = tuple(MAPPINGS["ocf_tags"])
OCF_TAGS = tuple(entry["tag"] for entry in OCF_ENTRIES)
OCF_BASIS = {entry["tag"]: entry["basis"] for entry in OCF_ENTRIES}
CAPEX_ENTRIES = tuple(MAPPINGS["capex_tags"])
CAPEX_TAGS = tuple(entry["tag"] for entry in CAPEX_ENTRIES)
CAPEX_BASIS = {entry["tag"]: entry["basis"] for entry in CAPEX_ENTRIES}
CAPEX_OVERRIDES = MAPPINGS.get("capex_rules", {}).get("cik_overrides", {})
REVENUE_LABELS = tuple(MAPPINGS["revenue_labels"])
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
SEGMENT_MONEY = (
    "industrial_cash_usd_m",
    "industrial_current_debt_usd_m",
    "captive_finance_current_debt_usd_m",
)
SOLVENCY_BALANCES = {
    "long_term_debt": "LongTermDebtNoncurrent",
    "current_assets": "AssetsCurrent",
    "current_liabilities": "LiabilitiesCurrent",
}
SOLVENCY_FLOWS = {
    "ebit": ("OperatingIncomeLoss", "IS"),
    "interest_expense": ("InterestExpense", "IS"),
    "da": ("DepreciationDepletionAndAmortization", "CF"),
}
SOLVENCY_MONEY = tuple(f"{metric}_usd_m" for metric in (*SOLVENCY_BALANCES, *SOLVENCY_FLOWS))
ALL_MONEY = MONEY + SEGMENT_MONEY + SOLVENCY_MONEY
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
    "industrial_cash_usd_m",
    "industrial_current_debt_usd_m",
    "captive_finance_current_debt_usd_m",
    "ocf_ytd_usd_m",
    "capex_ytd_usd_m",
    "ocf_quarter_usd_m",
    "capex_quarter_usd_m",
    "free_cash_flow_usd_m",
    "cash_source_tag",
    "debt_source_tags",
    "ocf_source_tag",
    "capex_source_tag",
    "cash_basis",
    "debt_basis",
    "ocf_basis",
    "capex_basis",
    "api_verified_fields",
    "data_status",
    "review",
    "industrial_cash_source",
) + SOLVENCY_MONEY


def config(first, last, industries, top_n):
    sics = sorted({str(int(x.strip())).zfill(4) for x in industries.split(",") if x.strip()})
    if not sics or any(not re.fullmatch(r"\d{4}", s) for s in sics):
        raise ValueError("Enter comma-separated SEC SIC codes.")
    if not 2009 <= first <= last <= date.today().year:
        raise ValueError("Choose fiscal years from 2009 through the current year.")
    if not 1 <= top_n <= 50:
        raise ValueError("top_n must be between 1 and 50.")
    return dict(start_year=first, end_year=last, sic_codes=sics, top_n=top_n, version=VERSION, artifact_schema=2)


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
    source = (bundle / name).open("rb") if isinstance(bundle, Path) else bundle.open(name)
    with source as handle:
        yield from csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8-sig"), delimiter="\t")


def normalize(value):
    return re.sub("[^a-z0-9]", "", value.lower())


def read_quarter(path, settings):
    """Keep primary-statement facts for historical industry filers, including delisted filers."""
    records = {}
    with (nullcontext(path) if path.is_dir() else zipfile.ZipFile(path)) as bundle:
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
                # Retain evidence for unresolved metrics without treating a segment as a total.
                scoped_key = "|".join((num["tag"], num["version"], num["qtrs"], segment))
                record.setdefault("scoped_facts", {}).setdefault(scoped_key, []).append(num["value"])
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


def choose_with_basis(record, tags, quarters, statement, basis_map):
    value, tag = choose(record, tags, quarters, statement)
    return value, tag, basis_map.get(tag, "") if value is not None else ""


def resolve_cash_balance(record):
    value, tag = choose(record, CASH_TAGS, 0, "BS")
    if value is not None:
        return value, tag, CASH_BASIS.get(tag, "cash_and_equivalents"), None
    cik = record["cik"].lstrip("0")
    override = CASH_OVERRIDES.get(cik)
    if override and override["type"] == "label_match_tag":
        allowed_tags = set(override.get("tags") or [override["tag"]])
        candidates = [
            (fact(record, line["tag"], line["version"], 0), line["tag"])
            for line in record["lines"]
            if line["stmt"] == "BS"
            and line["tag"] in allowed_tags
            and normalize(line["plabel"]) == override["plabel"]
        ]
        values = {(value, tag) for value, tag in candidates if value is not None}
        if len({value for value, _ in values}) == 1 and values:
            val, matched_tag = sorted(values)[0]
            return val, matched_tag, override["basis"], None
    if override and override["type"] == "segment_sum_cf_crosscheck":
        pair = tuple(override["segments"])
        seg_tag = override["tag"]
        for line in record["lines"]:
            if line["stmt"] != "BS" or line["tag"] != seg_tag:
                continue
            version = line["version"]
            amounts = {}
            for member in pair:
                values = {
                    Decimal(v)
                    for v in record.get("scoped_facts", {}).get(
                        f"{seg_tag}|{version}|0|{member}", []
                    )
                }
                if len(values) != 1:
                    break
                amounts[member] = next(iter(values))
            if len(amounts) != len(pair) or any(
                not v.is_finite() or v < 0 for v in amounts.values()
            ):
                continue
            total = sum(amounts.values())
            for cashflow in record["lines"]:
                if (
                    cashflow["stmt"] == "CF"
                    and cashflow["version"] == version
                    and cashflow["tag"] == override["cf_tag"]
                    and normalize(cashflow["plabel"]) == override["cf_plabel"]
                    and fact(record, cashflow["tag"], version, 0) == total
                ):
                    ind_member = override.get("industrial_segment")
                    ind_cash = amounts.get(ind_member) if ind_member else None
                    return (
                        total,
                        "+".join(f"{seg_tag}[{m}]" for m in pair),
                        override["basis"],
                        ind_cash,
                    )
    return None, "", "", None


def cash_balance(record):
    return resolve_cash_balance(record)[:2]


_PPE_MACHINERY_LABELS = {
    "purchasesofpropertyandequipment",
    "purchaseofpropertyandequipment",
    "purchaseofpropertyplantandequipment",
    "purchasesofpropertyplantandequipment",
    "acquisitionofpropertyandequipment",
    "acquisitionspropertyandequipment",
    "capitalexpenditures",
}


def resolve_capex_ytd(record, quarter):
    value, tag, basis = choose_with_basis(record, CAPEX_TAGS, quarter, "CF", CAPEX_BASIS)
    if value is not None:
        return value, tag, basis
    cik = record["cik"].lstrip("0")
    override = CAPEX_OVERRIDES.get(cik)
    if override and override["type"] == "scoped_sum_investing_cf_crosscheck":
        segments = tuple(override["segments"])
        seg_tag = override["tag"]
        inv_tag = override["investing_total_tag"]
        versions = {
            line["version"]
            for line in record["lines"]
            if line["stmt"] == "CF" and line["tag"] == inv_tag
        }
        for version in sorted(versions):
            inv_total = fact(record, inv_tag, version, quarter)
            if inv_total is None:
                continue
            amounts = {}
            for member in segments:
                vals = {
                    Decimal(v)
                    for v in record.get("scoped_facts", {}).get(
                        f"{seg_tag}|{version}|{quarter}|{member}", []
                    )
                }
                if len(vals) != 1:
                    break
                amounts[member] = next(iter(vals))
            if len(amounts) != len(segments) or any(
                not v.is_finite() or v < 0 for v in amounts.values()
            ):
                continue
            capex_sum = sum(amounts.values())
            cf_tags = {
                line["tag"]
                for line in record["lines"]
                if line["stmt"] == "CF" and line["version"] == version
            }
            outflows = Decimal(0)
            inflows = Decimal(0)
            failed = False
            for stag in override.get("scoped_outflow_tags", []):
                if stag not in cf_tags:
                    continue
                if stag == seg_tag:
                    outflows += capex_sum
                    continue
                undim = fact(record, stag, version, quarter)
                if undim is not None:
                    outflows += undim
                    continue
                for member in segments:
                    svals = {
                        Decimal(v)
                        for v in record.get("scoped_facts", {}).get(
                            f"{stag}|{version}|{quarter}|{member}", []
                        )
                    }
                    if len(svals) > 1:
                        failed = True
                        break
                    if len(svals) == 1:
                        outflows += next(iter(svals))
                if failed:
                    break
            if failed:
                continue
            for otag in (*override.get("outflow_tags", []), *override.get("net_outflow_tags", [])):
                if otag in cf_tags:
                    val = fact(record, otag, version, quarter)
                    if val is not None:
                        outflows += val
            for itag in override.get("inflow_tags", []):
                if itag in cf_tags:
                    val = fact(record, itag, version, quarter)
                    if val is not None:
                        inflows += val
            if -outflows + inflows == inv_total:
                return (
                    capex_sum,
                    "+".join(f"{seg_tag}[{m}]" for m in segments),
                    override["basis"],
                )
    # Conditional generalized rule: PaymentsToAcquireMachineryAndEquipment only when sole PP&E CF line with full PP&E label
    has_other_capex = any(l["stmt"] == "CF" and l["tag"] in CAPEX_TAGS for l in record["lines"])
    if not has_other_capex:
        mach_matches = [
            l for l in record["lines"]
            if l["stmt"] == "CF"
            and l["tag"] == "PaymentsToAcquireMachineryAndEquipment"
            and l["version"].startswith("us-gaap/")
            and normalize(l["plabel"]) in _PPE_MACHINERY_LABELS
        ]
        mach_vals = {fact(record, l["tag"], l["version"], quarter) for l in mach_matches}
        mach_vals.discard(None)
        if len(mach_vals) == 1:
            m_val = next(iter(mach_vals))
            if m_val >= 0:
                return m_val, "PaymentsToAcquireMachineryAndEquipment", "ppe_machinery_equipment_conditional"
    return None, "", ""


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


def filing_industrial_cash(record, consolidated_usd, agent):
    rule = MAPPINGS.get("industrial_cash_disclosures", {}).get(record["cik"].lstrip("0"))
    if not rule or not agent or consolidated_usd is None:
        return None, ""
    base = filing_url(record).rsplit("/", 1)[0]
    path = f"{base}/{rule['document_prefix']}-{record['period']}.htm"
    try:
        html = fetch(path, agent).decode("utf-8", errors="replace")
    except (HTTPError, URLError, TimeoutError) as exc:
        note(f"Industrial cash disclosure unavailable for {record['adsh']}: {exc}")
        return None, ""
    amount = industrial_cash(html, iso(record["period"]), consolidated_usd, rule)
    return amount, rule["source"] if amount is not None else ""


def scoped_industrial_cash(record, consolidated_usd):
    """Use exact XBRL cash scopes when both sides reconcile to consolidated cash."""
    rule = _DEBT_RULES["partitions"].get(record["cik"].lstrip("0"))
    if not rule or consolidated_usd is None:
        return None, ""
    tag = "CashAndCashEquivalentsAtCarryingValue"
    candidates = set()
    for line in record["lines"]:
        version = line["version"]
        if line["stmt"] != "BS" or line["tag"] != tag or not version.startswith("us-gaap/") or fact(record, tag, version, 0) != consolidated_usd:
            continue
        for pair in rule["segment_pairs"]:
            amounts = {}
            for member in pair:
                values = {Decimal(value) for value in record.get("scoped_facts", {}).get(f"{tag}|{version}|0|{member}", [])}
                if len(values) == 1:
                    value = next(iter(values))
                    if value.is_finite() and value >= 0:
                        amounts[member] = value
            if len(amounts) == len(pair) and sum(amounts.values()) == consolidated_usd:
                candidates.update((amounts[member], f"{tag}[{member}]") for member in pair if member in rule["industrial_members"])
    if candidates and len({amount for amount, _ in candidates}) == 1:
        return sorted(candidates)[0]
    return None, ""


def _bs_reports(record):
    reports = {}
    for line in record["lines"]:
        if line["stmt"] == "BS":
            reports.setdefault(line.get("report", ""), []).append(line)
    return reports


def _has_scoped_debt_facts(record, ignored_tags):
    keywords = tuple(_DEBT_RULES["embedded_debt_label_keywords"])
    for key, values in record.get("scoped_facts", {}).items():
        if not values:
            continue
        tag, _, qtrs = key.split("|", 2)[:3]
        if qtrs != "0" or tag in ignored_tags:
            continue
        if tag in _DEBT_RULES["total_tags"] or tag in _DEBT_RULES["additive_tags"]:
            return True
        if any(kw in tag.lower() for kw in keywords):
            return True
    return False


def _generic_current_debt_and_zero_check(record):
    additive_tags = set(_DEBT_RULES["additive_tags"])
    non_debt_tags = set(_DEBT_RULES["non_debt_current_liability_tags"])
    ambiguous_tags = set(_DEBT_RULES["ambiguous_other_liability_tags"])
    asset_tags = set(_DEBT_RULES["asset_boundary_tags"])
    ignored_asset_debt = set(_DEBT_RULES["ignored_asset_debt_tags"])
    keywords = tuple(_DEBT_RULES["embedded_debt_label_keywords"])
    if _has_scoped_debt_facts(record, ignored_asset_debt):
        return None
    has_any_bs_debt_text = any(
        line["tag"] not in ignored_asset_debt
        and any(kw in (line["tag"] + " " + normalize(line["plabel"])).lower() for kw in keywords)
        for line in record["lines"]
        if line["stmt"] == "BS"
    )
    additive_candidates = set()
    zero_candidates = 0
    for lines in _bs_reports(record).values():
        if any(not str(line.get("line", "")).isdigit() for line in lines):
            continue
        ordered = sorted(lines, key=lambda line: int(line["line"]))
        liab_idx = [
            i for i, line in enumerate(ordered)
            if line["tag"] == "LiabilitiesCurrent" and line["version"].startswith("us-gaap/")
        ]
        if len(liab_idx) != 1:
            continue
        end_i = liab_idx[0]
        liab_val = fact(record, ordered[end_i]["tag"], ordered[end_i]["version"], 0)
        if liab_val is None or liab_val < 0:
            continue
        start_i = 0
        for i in range(end_i):
            if ordered[i]["tag"] in asset_tags:
                start_i = i + 1
        section = ordered[start_i:end_i]
        if not section:
            continue
        debt_vals, non_debt_vals, debt_tags_found = [], [], []
        valid = True
        has_ambiguous_other = False
        for line in section:
            tag = line["tag"]
            if tag not in additive_tags and tag not in non_debt_tags:
                valid = False
                break
            val = fact(record, tag, line["version"], 0)
            if val is None or val < 0:
                valid = False
                break
            if tag in additive_tags:
                debt_vals.append(val)
                debt_tags_found.append(tag)
            else:
                non_debt_vals.append(val)
                if tag in ambiguous_tags or any(kw in normalize(line["plabel"]) for kw in keywords):
                    has_ambiguous_other = True
        if not valid or sum(debt_vals) + sum(non_debt_vals) != liab_val:
            continue
        if debt_tags_found:
            if len(set(debt_tags_found)) != len(debt_tags_found):
                continue
            additive_candidates.add((sum(debt_vals), "+".join(sorted(debt_tags_found))))
        elif non_debt_vals and not has_ambiguous_other and not has_any_bs_debt_text:
            zero_candidates += 1
    if len(additive_candidates) == 1 and zero_candidates == 0:
        amount, tags = next(iter(additive_candidates))
        return amount, tags, "additive_current_debt"
    if zero_candidates >= 1 and not additive_candidates:
        return Decimal(0), "none", "zero_debt_reconciled"

    cal_children = record.get("cal_liabilities_current") or []
    if cal_children:
        liab_val = None
        for k, vals in record.get("facts", {}).items():
            parts = k.split("|")
            if len(parts) == 3 and parts[0] == "LiabilitiesCurrent" and parts[1].startswith("us-gaap/") and parts[2] == "0" and len(vals) == 1:
                liab_val = Decimal(vals[0])
                break
        if liab_val is not None and liab_val >= 0:
            debt_vals, non_debt_vals, debt_tags_found = [], [], []
            cal_ok = True
            for child in cal_children:
                ctag = child["tag"]
                weight = Decimal(str(child.get("weight", "1")))
                cval = None
                for k, vals in record.get("facts", {}).items():
                    parts = k.split("|")
                    if len(parts) == 3 and parts[0] == ctag and parts[2] == "0" and len(vals) == 1:
                        cval = Decimal(vals[0])
                        break
                if ctag in additive_tags or ctag == "DebtCurrent":
                    if cval is not None:
                        if cval < 0:
                            cal_ok = False
                            break
                        debt_vals.append(cval * weight)
                        debt_tags_found.append(ctag)
                else:
                    if cval is None or cval < 0:
                        cal_ok = False
                        break
                    non_debt_vals.append(cval * weight)
            if cal_ok and sum(debt_vals) + sum(non_debt_vals) == liab_val:
                if debt_tags_found and len(set(debt_tags_found)) == len(debt_tags_found):
                    return sum(debt_vals), "+".join(sorted(debt_tags_found)), "balance_sheet_cal_reconciled_debt"
                if not debt_tags_found and non_debt_vals:
                    return Decimal(0), "none", "balance_sheet_cal_zero_debt_reconciled"
    return None


def resolve_current_debt(record):
    total_tags = set(_DEBT_RULES["total_tags"])
    total_labels = set(_DEBT_RULES["total_labels"])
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
        rule = _DEBT_RULES.get("reported_partitions", {}).get(record["cik"].lstrip("0"))
        if rule:
            industrial, captive = rule["industrial_member"], rule["captive_member"]
            members = (industrial, captive)
            splits = set()
            for version in {
                line["version"] for line in record["lines"]
                if line["stmt"] == "BS" and line["tag"] == "DebtCurrent" and line["version"].startswith("us-gaap/")
            }:
                scoped = record.get("scoped_facts", {})
                values = [
                    {Decimal(raw) for raw in scoped.get(f"DebtCurrent|{version}|0|{member}", [])}
                    for member in members
                ]
                if all(len(items) == 1 for items in values):
                    split = tuple(next(iter(items)) for items in values)
                    if all(amount.is_finite() and amount >= 0 for amount in split):
                        splits.add(split)
            if len(splits) == 1:
                industrial_debt, captive_debt = next(iter(splits))
                if industrial_debt + captive_debt == value:
                    evidence = "+".join(f"DebtCurrent[{member}]" for member in members)
                    return value, evidence, "segment_partition_debt", industrial_debt, captive_debt, ""
        return value, sorted(tags)[0], "consolidated_current_debt", None, None, ""
    if totals:
        return None, "", "", None, None, "conflicting consolidated current debt totals"
    cik = record["cik"].lstrip("0")
    other_tags = DEBT_BALANCE_CHECKS.get(cik)
    if other_tags:
        reports = _bs_reports(record)
        debt_tags = DEBT_COMPONENT_TAGS.get(cik, ("ShortTermBorrowings",))
        required = {"LiabilitiesCurrent", *debt_tags, *other_tags}
        candidates = set()
        for lines in reports.values():
            resolved = {}
            for tag in required:
                matches = [line for line in lines if line["tag"] == tag]
                if tag in ("ShortTermBorrowings", "LiabilitiesCurrent"):
                    matches = [line for line in matches if line["version"].startswith("us-gaap/")]
                values = {fact(record, tag, line["version"], 0) for line in matches}
                if len(values) != 1 or None in values:
                    break
                resolved[tag] = next(iter(values))
            if set(resolved) != required or any(value < 0 for value in resolved.values()):
                continue
            components = sum(resolved[tag] for tag in other_tags)
            debt = sum(resolved[tag] for tag in debt_tags)
            if resolved["LiabilitiesCurrent"] == components + debt:
                candidates.add(debt)
        if len(candidates) == 1:
            return next(iter(candidates)), "+".join(debt_tags), "balance_sheet_reconciled_debt", None, None, ""
    partition = DEBT_PARTITIONS.get(cik)
    if partition:
        partition_rule = _DEBT_RULES["partitions"][cik]
        ind_members = set(partition_rule.get("industrial_members", []))
        cap_members = set(partition_rule.get("captive_members", []))
        for version, scoped in record.get("debt_components", {}).items():
            for pair in partition[0]:
                if set(scoped) != set(pair):
                    continue
                components = [{Decimal(v) for v in scoped[member]} for member in pair]
                if any(len(values) != 1 for values in components):
                    continue
                amounts = dict(zip(pair, (next(iter(values)) for values in components)))
                if any(not amount.is_finite() or amount < 0 for amount in amounts.values()):
                    continue
                tags = ("LiabilitiesCurrent", *partition[1])
                bs_tags = {line["tag"] for line in record["lines"]
                           if line["stmt"] == "BS" and line["version"] == version}
                if not {"DebtCurrent", *tags} <= bs_tags:
                    continue
                base_vals = [fact(record, tag, version, 0) for tag in tags]
                if None in base_vals or any(v < 0 for v in base_vals):
                    continue
                opt_vals = []
                opt_missing = False
                for opt_tag in partition_rule.get("optional_other_liability_tags", []):
                    if opt_tag in bs_tags:
                        ov = fact(record, opt_tag, version, 0)
                        if ov is None or ov < 0:
                            opt_missing = True
                            break
                        opt_vals.append(ov)
                if opt_missing:
                    continue
                total = base_vals[0]
                other_sum = sum(base_vals[1:]) + sum(opt_vals)
                debt_sum = sum(amounts.values())
                diff = abs(debt_sum - (total - other_sum))
                tol = Decimal(str(partition_rule.get("rounding_tolerance_usd", 0)))
                all_in_millions = all(
                    v % Decimal(1_000_000) == 0
                    for v in (*base_vals, *opt_vals, *amounts.values())
                )
                if diff == 0 or (tol > 0 and diff <= tol and all_in_millions):
                    evidence = "+".join(f"DebtCurrent[{member}]" for member in pair)
                    ind_debt = next((amounts[m] for m in pair if m in ind_members), None)
                    cap_debt = next((amounts[m] for m in pair if m in cap_members), None)
                    return debt_sum, evidence, "segment_partition_debt", ind_debt, cap_debt, ""
    generic = _generic_current_debt_and_zero_check(record)
    if generic is not None:
        amount, tags, basis = generic
        return amount, tags, basis, None, None, ""
    return None, "", "", None, None, "current debt mapping requires review: no verified consolidated total"


def current_debt(record):
    value, tags, _, _, _, issue = resolve_current_debt(record)
    return value, tags, issue


def quarterly_rows(records, rankings, agent=None):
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
    supplemental_cash = {}
    for selected in rankings:
        prior_solvency = {}
        prior_ocf, prior_capex = Decimal(0), Decimal(0)
        prior_ocf_tag, prior_ocf_basis = None, None
        prior_capex_tag, prior_capex_basis = None, None
        prior_end = None
        for quarter in range(1, 5):
            key = selected["cik"], selected["ranking_year"], quarter
            record = filings.get(key)
            if record is None:
                prior_solvency.clear()
                errors.append(
                    dict(check="missing_quarter", cik=key[0], year=key[1], quarter=quarter)
                )
                prior_ocf, prior_capex = None, None
                prior_ocf_tag, prior_ocf_basis = None, None
                prior_capex_tag, prior_capex_basis = None, None
                continue
            review = []
            cash, cash_tag, cash_basis, ind_cash = resolve_cash_balance(record)
            industrial_cash_source = cash_tag if ind_cash is not None else ""
            if ind_cash is None and cash_basis == "cash_and_equivalents":
                ind_cash, industrial_cash_source = scoped_industrial_cash(record, cash)
            if ind_cash is None and record["cik"].lstrip("0") in MAPPINGS.get("industrial_cash_disclosures", {}):
                accession = record["adsh"]
                if accession not in supplemental_cash:
                    supplemental_cash[accession] = filing_industrial_cash(record, cash, agent)
                ind_cash, industrial_cash_source = supplemental_cash[accession]
            ocf, ocf_tag, ocf_basis = choose_with_basis(record, OCF_TAGS, quarter, "CF", OCF_BASIS)
            capex, capex_tag, capex_basis = resolve_capex_ytd(record, quarter)
            debt, debt_tags, debt_basis, ind_debt, cap_debt, issue = resolve_current_debt(record)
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
            if quarter > 1 and ocf_q is not None and (ocf_tag != prior_ocf_tag or ocf_basis != prior_ocf_basis):
                ocf_q = None
                review.append("operating cash flow concept or basis changed between YTD filings")
            capex_q = None if capex is None or prior_capex is None else capex - prior_capex
            if quarter > 1 and capex_q is not None and (capex_tag != prior_capex_tag or capex_basis != prior_capex_basis):
                capex_q = None
                review.append("capital spending concept changed between YTD filings")
            prior_ocf_tag, prior_ocf_basis = ocf_tag, ocf_basis
            prior_capex_tag, prior_capex_basis = capex_tag, capex_basis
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
            solvency = {}
            for metric, tag in SOLVENCY_BALANCES.items():
                value, _ = choose(record, (tag,), 0, "BS")
                solvency[f"{metric}_usd_m"] = million(value if value is None or value >= 0 else None)
            for metric, (tag, statement) in SOLVENCY_FLOWS.items():
                value, _ = choose(record, (tag,), quarter, statement)
                prior = Decimal(0) if quarter == 1 else prior_solvency.get(metric)
                prior_solvency[metric] = value
                solvency[f"{metric}_usd_m"] = million(
                    None if value is None or prior is None else value - prior
                )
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
                industrial_cash_usd_m=million(ind_cash),
                industrial_cash_source=industrial_cash_source,
                industrial_current_debt_usd_m=million(ind_debt),
                captive_finance_current_debt_usd_m=million(cap_debt),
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
                cash_basis=cash_basis,
                debt_basis=debt_basis,
                ocf_basis=ocf_basis,
                capex_basis=capex_basis,
                api_verified_fields="",
                data_status="review" if review else "complete",
                review="; ".join(review),
            )
            rows.append(row | solvency)
    return rows, errors


def continuous_history_targets(records, rankings, industries):
    """Create extraction targets for filed years outside each member's ranked years."""
    selected = {(r["cik"], r["ranking_year"]) for r in rankings}
    members = {cik for cik, _ in selected}
    targets = {}
    for record in sorted(records, key=lambda r: (r["filed"], r["adsh"])):
        cik, year = record["cik"].zfill(10), int(record["fy"])
        if cik not in members or (cik, year) in selected or (cik, year) in targets:
            continue
        sic = record["sic"].zfill(4)
        targets[cik, year] = dict(
            sic=sic, industry=industries[sic], ranking_year=year, company=record["name"], cik=cik,
            revenue_rank=None, annual_revenue_usd_m=None, revenue_tag="",
            revenue_source_accession="", revenue_filing_date="", revenue_source_url="",
        )
    return list(targets.values())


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
        if "+" not in row["debt_source_tags"] and row["debt_source_tags"] not in ("", "none"):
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
        # Individually verify additive non-segment debt components when available in Company Facts.
        if (
            row["current_debt_usd_m"] is not None
            and "+" in row["debt_source_tags"]
            and "[" not in row["debt_source_tags"]
        ):
            component_tags = row["debt_source_tags"].split("+")
            component_sums = []
            for comp_tag in component_tags:
                comp_vals = {
                    Decimal(str(v["val"]))
                    for v in concepts.get(comp_tag, {}).get("units", {}).get("USD", [])
                    if v.get("accn") == row["accession"]
                    and v.get("end") == row["period_end"]
                    and v.get("start") is None
                }
                if len(comp_vals) != 1:
                    component_sums = []
                    break
                component_sums.append(next(iter(comp_vals)))
            if component_sums:
                expected = row["current_debt_usd_m"] * Decimal(1_000_000)
                if sum(component_sums) != expected:
                    errors.append(
                        {
                            "check": "companyfacts_disagreement",
                            "field": "current_debt_usd_m",
                            "cik": row["cik"],
                            "accession": row["accession"],
                            "period": row["period_end"],
                        }
                    )
                else:
                    verified.append("current_debt_usd_m")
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


def recovery_queue(rows, records):
    """Attach filing evidence to missing inputs so each exception has a reproducible next step."""
    by_accession = {record["adsh"]: record for record in records}
    definitions = {
        "cash_usd_m": ("BS", 0, ("cash",)),
        "current_debt_usd_m": ("BS", 0, ("debt", "borrow", "commercialpaper", "notespayable")),
        "ocf_ytd_usd_m": ("CF", None, ("operatingactivit", "operating activities")),
        "capex_ytd_usd_m": ("CF", None, ("capitalexpend", "capital expend", "propertyplant", "productiveassets")),
    }
    cases = []
    for row in rows:
        record = by_accession[row["accession"]]
        for field, (statement, duration, words) in definitions.items():
            if row[field] is not None:
                continue
            duration = row["fiscal_quarter"] if duration is None else duration
            candidates = []
            seen = set()
            for line in record["lines"]:
                text = (line["tag"] + " " + line["plabel"]).lower()
                if line["stmt"] != statement or not any(word in text for word in words):
                    continue
                prefix = f"{line['tag']}|{line['version']}|{duration}"
                facts = [("", record["facts"].get(prefix, []))]
                facts.extend((key[len(prefix) + 1:], values)
                             for key, values in record.get("scoped_facts", {}).items()
                             if key.startswith(prefix + "|"))
                for scope, values in facts:
                    key = (line["tag"], line["version"], scope)
                    if key in seen:
                        continue
                    seen.add(key)
                    candidates.append({
                        "tag": line["tag"], "taxonomy": line["version"],
                        "label": line["plabel"], "statement": statement,
                        "report": line["report"], "line": line["line"],
                        "scope": scope or "undimensioned", "quarters": duration,
                        "unit": "USD", "values": sorted(set(values)),
                    })
            cases.append({
                "cik": row["cik"], "company": row["company"], "accession": row["accession"],
                "period_end": row["period_end"], "field": field,
                "filing_url": row["filing_url"], "review": row["review"],
                "next_step": "verify_component_scope" if any(
                    c["scope"] != "undimensioned" and c["values"] for c in candidates
                ) else "inspect_filing_definition_or_note",
                "candidates": candidates,
            })
    return cases


def metric_coverage(rows):
    """Count available observations per industry and field, preserving reported zeros."""
    groups = {}
    for row in rows:
        group = groups.setdefault(row["sic"], {"rows": 0, "available": {}})
        group["rows"] += 1
        for field in (*ALL_MONEY, "cash_to_current_debt"):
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
    rows, errors = quarterly_rows(records, rankings, agent)
    history, history_errors = quarterly_rows(records, continuous_history_targets(records, rankings, industries), agent)
    errors.extend(error for error in history_errors if error["check"] != "missing_quarter")
    errors.extend(crosscheck_api(rows + history, agent, cache))
    if len(rows) != len(rankings) * 4:
        errors.append(
            {"check": "expected_grid", "expected": len(rankings) * 4, "actual": len(rows)}
        )
    keys = [tuple(str(r[k]) for k in KEYS) for r in rows]
    if len(set(keys)) != len(keys):
        errors.append({"check": "duplicate_company_quarter"})
    write_csv(out / "sector-financials.csv", rows, FIELDS)
    write_csv(out / "company-history.csv", history, FIELDS)
    write_csv(out / "annual-rankings.csv", rankings)
    write_csv(out / "ranking-candidates.csv", candidates)
    report = {
        "config": settings,
        "errors": errors,
        "row_count": len(rows),
        "expected_rows": len(rankings) * 4,
        "metric_coverage": metric_coverage(rows),
        "recovery_queue": recovery_queue(rows + history, records),
        "continuous_history_rows": len(history),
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
        "continuous_history_rows": len(history),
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
    if set(manifest["files"]) not in (required, required | {"company-history.csv"}) or manifest["validation_errors"]:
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
        for field in ALL_MONEY + ("cash_to_current_debt",):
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
        for field in ("cash_usd_m", "current_debt_usd_m", "industrial_cash_usd_m", "industrial_current_debt_usd_m", "captive_finance_current_debt_usd_m"):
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
            for ytd, amount, tag_field, basis_field in [
                ("ocf_ytd_usd_m", "ocf_quarter_usd_m", "ocf_source_tag", "ocf_basis"),
                ("capex_ytd_usd_m", "capex_quarter_usd_m", "capex_source_tag", "capex_basis"),
            ]:
                prior = previous[ytd] if previous else Decimal(0)
                expected = None if row[ytd] is None or prior is None else row[ytd] - prior
                if previous and (
                    previous[tag_field] != row[tag_field]
                    or previous[basis_field] != row[basis_field]
                ):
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


def load_continuous_history(folder, manifest, selected_rows):
    """Read the checksummed non-member quarters without assigning annual ranks."""
    if "company-history.csv" not in manifest["files"]:
        return []
    with (folder / "company-history.csv").open(encoding="utf8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or []) != FIELDS:
            raise ValueError("Unexpected continuous history CSV schema.")
        rows = list(reader)
    if len(rows) != manifest["continuous_history_rows"]:
        raise ValueError("Unexpected continuous history row count.")
    members = {r["cik"] for r in selected_rows}
    selected = {(r["cik"], r["fiscal_year"]) for r in selected_rows}
    seen = set()
    settings = manifest["config"]
    for row in rows:
        year, quarter = int(row["fiscal_year"]), int(row["fiscal_quarter"])
        cik = row["cik"]
        key = cik, year, quarter
        if (
            cik not in members or (cik, year) in selected or key in seen
            or not settings["start_year"] <= year <= settings["end_year"]
            or not 1 <= quarter <= 4 or row["sic"] not in settings["sic_codes"]
            or row["revenue_rank"] or row["annual_revenue_usd_m"]
            or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", row["accession"])
            or date.fromisoformat(row["filing_date"]) < date.fromisoformat(row["period_end"])
            or row["filing_url"] != filing_url({"cik": cik, "adsh": row["accession"]})
        ):
            raise ValueError("Invalid continuous company history observation.")
        seen.add(key)
        row.update(fiscal_year=year, fiscal_quarter=quarter)
        for field in ALL_MONEY + ("cash_to_current_debt",):
            row[field] = Decimal(row[field]) if row[field] else None
            if row[field] is not None and not row[field].is_finite():
                raise ValueError("Nonfinite value in continuous company history.")
    return rows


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
