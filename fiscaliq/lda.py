"""Quarterly lobbying reports from LDA.gov. Lobbyist names and free-text descriptions are discarded."""
import re

from .transport import Capture, money, require, text

FILINGS = "https://lda.gov/api/v1/filings/"
PAGE_SIZE = 25
MAX_PAGES = 40
QUARTERS = {"first_quarter": 1, "second_quarter": 2, "third_quarter": 3, "fourth_quarter": 4}
# Q1 report, 1T termination, 1A amendment, 1@ amended termination; trailing Y means no activity.
TYPE = re.compile(r"(?:Q(?P<q>[1-4])|(?P<n>[1-4])(?P<k>[AT@]))Y?")

BILL = re.compile(r"""(?<![\w.&-])(?P<cite>
    (?P<hr>H\.?\s?R\.?)\s?(?P<n1>\d{1,5}) |
    (?P<res>[HS])\.?\s?(?P<form>J\.?\s?|Con\.?\s?)?Res\.?\s?(?P<n2>\d{1,4}) |
    (?P<s>S\.\s?|S)(?P<n3>\d{1,5})
    )(?!\w|[.,]+\d)
    (?P<cong>[\s,(]+(?P<congress>1\d\d)(?:th|st|nd|rd)\b(?=\s+Congress\b|\s*\)))?""", re.X | re.I)
# "S 2226", without a period, is too often something else to be read as a bill. It is counted, so the miss is visible.
UNREAD = re.compile(r"(?<![\w.&-])S\s\d{1,5}(?!\w|[.,]+\d)")
CONGRESS = re.compile(r"\b(1\d\d)(?:th|st|nd|rd)\b(?=\s+Cong|\s*\))", re.I)


def sitting_congress(year):
    return (year - 1789) // 2 + 1


def citations(description, year):
    """Bill numbers named in text. Congress is 'stated' only when it directly follows the number."""
    found = {}
    named = {int(c) for c in CONGRESS.findall(description)}
    for m in BILL.finditer(description):
        if m["hr"]:
            if m["hr"][0] != "H":
                continue  # "24 hr 7 days" is not a bill.
            kind, number = "hr", m["n1"]
        elif m["res"]:
            form = (m["form"] or "").lower().strip(" .")
            kind, number = m["res"].lower() + {"j": "j", "con": "con"}.get(form, "") + "res", m["n2"]
        else:
            if m["s"] != m["s"].upper():
                continue
            kind, number = "s", m["n3"]
        if int(number) == 0:
            continue
        stated = m["congress"] is not None
        congress = int(m["congress"]) if stated else (
            next(iter(named)) if len(named) == 1 else sitting_congress(year))
        # Accept only Congresses that a 2023-2025 report could plausibly concern.
        if not 116 <= congress <= 119:
            continue
        key = f"{congress}-{kind}-{int(number)}"
        if key not in found or stated and not found[key]["congress_stated"]:
            found[key] = dict(bill_id=key, citation=" ".join(m[0].split()).rstrip(" ,("), congress_stated=stated)
    return list(found.values())


def project(row, year):
    """Return (record fields, None) or (None, reason) when the filing is outside this measure."""
    kind = TYPE.fullmatch(text(row["filing_type"]))
    if not kind:
        return None, "not_a_quarterly_report"
    quarter = int(kind["q"] or kind["n"])
    require(QUARTERS.get(row["filing_period"]) == quarter and row["filing_year"] == year,
            "Filing type, period and year disagree")
    income, expenses = row["income"], row["expenses"]
    require(income is None or expenses is None, "Filing reports both income and expenses")
    if expenses is not None:
        amount_kind, amount = "in_house_expense", money(expenses)
    elif income is not None:
        amount_kind, amount = "outside_income", money(income)
    else:
        amount_kind, amount = "not_reported", None  # Below the reporting threshold or no activity.
    require(amount is None or not amount.startswith("-"), "Negative lobbying amount")
    issues, bills = set(), {}
    for activity in row["lobbying_activities"] or []:
        issues.add(text(activity["general_issue_code_display"]))
        for c in citations(activity["description"] or "", year):
            if c["bill_id"] not in bills or c["congress_stated"]:
                bills[c["bill_id"]] = c
    return dict(filing_uuid=text(row["filing_uuid"]), registrant_id=text(row["registrant"]["id"]),
                client_id=text(row["client"]["id"]), client_name=text(row["client"]["name"]),
                filing_type=row["filing_type"], filing_year=year, quarter=quarter,
                amendment=kind["k"] in ("A", "@"), posted_at=text(row["dt_posted"]),
                amount_kind=amount_kind, amount=amount, issues=sorted(issues),
                citations=sorted(bills.values(), key=lambda c: c["bill_id"])), None


def capture(client_name, year, transport):
    """All quarterly reports whose client name matches. Matching here is a search, not a mapping."""
    require(year in (2023, 2024, 2025), "Outside pilot")
    out = Capture("LDA", dict(client_name=client_name, year=year), transport)
    params = dict(client_name=text(client_name), filing_year=year, page_size=PAGE_SIZE)
    seen, expected = 0, None
    for number in range(1, MAX_PAGES + 1):
        body, page = out.get(FILINGS, {**params, "page": number})
        rows, count = body["results"], body["count"]
        require(type(count) is int and isinstance(rows, list) and len(rows) <= PAGE_SIZE, "Invalid page")
        require(expected in (None, count), "Result count changed during paging")
        expected, seen = count, seen + len(rows)
        for row in rows:
            fields, reason = project(row, year)
            if reason:
                out.skip(reason)
            else:
                out.add("lda_filing", fields["filing_uuid"], page, fields)
                for activity in row["lobbying_activities"] or []:
                    for _ in UNREAD.findall(activity["description"] or ""):
                        out.skip("possible_bill_number_not_read")
        if body["next"] is None:
            require(seen == count, "Incomplete result set")
            return out.result()
        require(rows, "Empty intermediate page")
    raise ValueError("Page budget exceeded")
