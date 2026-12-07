"""Read issuer disclosures that are presented in EDGAR HTML tables without XBRL tags."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser


class FilingTables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.stack.append({"rows": [], "row": None, "cell": None})
        elif self.stack:
            table = self.stack[-1]
            if tag == "tr":
                table["row"] = []
            elif tag in ("td", "th") and table["row"] is not None:
                table["cell"] = []

    def handle_data(self, text):
        if self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["cell"].append(text)

    def handle_endtag(self, tag):
        if not self.stack:
            return
        table = self.stack[-1]
        if tag in ("td", "th") and table["cell"] is not None:
            text = " ".join("".join(table["cell"]).split())
            if text and text != "$":
                table["row"].append(text)
            table["cell"] = None
        elif tag == "tr" and table["row"] is not None:
            if table["row"]:
                table["rows"].append(table["row"])
            table["row"] = None
            table["cell"] = None
        elif tag == "table":
            self.tables.append(table["rows"])
            self.stack.pop()


def table_amount(value):
    if value in {"—", "–", "-"}:
        return Decimal(0)
    if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", value):
        raise InvalidOperation()
    return Decimal(value.replace(",", ""))


def industrial_cash(html, period, consolidated_usd, rule):
    """Return one unambiguous reported balance on the filing's current date."""
    parser = FilingTables()
    parser.feed(html)
    parser.close()
    report_date = date.fromisoformat(period)
    date_label = f"{report_date:%B} {report_date.day}, {report_date.year}"
    scale = Decimal(rule["unit_usd"])
    matched = set()
    for rows in parser.tables:
        row_index = next((i for i, row in enumerate(rows) if row[0] == rule["label"]), None)
        if row_index is None:
            continue
        headings = rows[:row_index]
        dates = next(([cell for cell in row if re.fullmatch(r"[A-Z][a-z]+ \d{1,2}, \d{4}", cell)]
                      for row in reversed(headings) if date_label in row), [])
        if date_label not in dates:
            continue
        cells = rows[row_index][1:]
        try:
            if rule["type"] == "reconciled_split":
                headers = rule["headers"]
                if dates != [date_label] or len(cells) != len(headers) or not any(row[-len(headers):] == headers for row in headings):
                    continue
                operating, finance, eliminations, total = map(table_amount, cells)
                if eliminations or operating + finance != total or total * scale != consolidated_usd:
                    continue
                amount = operating * scale
            else:
                if len(cells) != len(dates) or not any(row[0] == rule["anchor"] for row in rows[row_index + 1:]):
                    continue
                amount = table_amount(cells[dates.index(date_label)]) * scale
            if 0 <= amount <= consolidated_usd:
                matched.add(amount)
        except InvalidOperation:
            continue
    return next(iter(matched)) if len(matched) == 1 else None
