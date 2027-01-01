"""Fictional source payloads for the demo database.

Payloads use each API's wire shape and pass through the real connectors and loader, so the demo
exercises production code. Totals are derived from the published fixture (pipeline.py), which lets
tests check the whole path against known answers. Every URL is rewritten to example.invalid.
"""
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import re
from urllib.parse import parse_qs, urlsplit

import usaspending
from pipeline import ORGS, generate

from . import appropriations, congress, db, entities, fec, ingest, laws, lda, recipients, spending

REVIEWER = "Fictional Reviewer"
AGENCIES = ["Fictional Department A", "Fictional Department B", "Fictional Department C"]
DAYS = [(2, 15), (6, 14), (10, 4)]
STRAY = "Arcwell Union Foundation"  # Resembles a reviewed organization but is never approved.
SECTORS = ["Defense", "Healthcare", "Technology", "Energy"]
COMMITTEES = [("simx01", "Simulated Oversight Committee", "House"), ("simx02", "Simulated Finance Committee", "Senate"),
              ("simx03", "Simulated Infrastructure Committee", "House")]
ROWS = {(r["org"], r["year"]): r for r in generate()}


# Fictional fund codes, one for each situation the link rules must tell apart. Real law numbers never reach 9901.
FUND_CODES = {"XA": ["Emergency P.L. 118-9901"], "XB": ["Emergency P.L. 118-9901", "Non-emergency P.L. 119-9901"],
              "XC": ["Disaster P.L. 119-9902"], "Q": ["Not Designated"]}


def slug(name):
    return name.lower().replace(" ", "-")


def uei(n):
    return f"TESTUEI{n:05}"


def pac(n):
    return f"C999000{n:02}"


def bill(sector, year):
    """One simulated bill per sector and Congress. Real House bills never reach these numbers."""
    return lda.sitting_congress(year), 90001 + SECTORS.index(sector)


def _spending(url, body):
    n_orgs = len(ORGS)
    if url == usaspending.SEARCH:
        day = body["filters"]["time_period"][0]["start_date"]
        year, k = int(day[:4]), DAYS.index((int(day[5:7]), int(day[8:])))
        rows = [{"generated_internal_id": f"CONT_AWD_SIM_{n}_{year}", "Action Date": day, "Mod": f"P{k}",
                 "Recipient UEI": uei(n), "Transaction Amount": _actions(n, year)[k],
                 "Awarding Agency": usaspending.AGENCY} for n in range(1, n_orgs + 2)]
    elif url == usaspending.HISTORY:
        n, year = map(int, body["award_id"].split("_")[-2:])
        rows = [dict(id=f"CONT_TX_SIM_{n}_{year}_{k}", action_date=str(date(year, *DAYS[k])),
                     modification_number=f"P{k}", type="D", federal_action_obligation=amount)
                for k, amount in enumerate(_actions(n, year))]
    else:
        n = int(url.split("_")[-2])
        return json.dumps(dict(recipient=dict(recipient_uei=uei(n), business_categories=["Limited Liability Corporation"]))).encode()
    return json.dumps(dict(results=rows, page_metadata=dict(page=1, hasNext=False, next=None))).encode()


def _actions(n, year):
    """An award, an increase and a deobligation that net to the fixture total."""
    if n > len(ORGS):
        return [7_000_000, 2_000_000, -1_000_000]
    net = ROWS[ORGS[n - 1][0], year]["obligations"]
    first, second = net * 7 // 10, net // 2
    return [first, second, net - first - second]


def _funding(n, year, whole=False):
    """Two real-world quirks: activity is sometimes missing, and one award's lines do not add up."""
    first, second, third = _actions(n, year)
    account = f"999-{n % 3 + 1:04}"
    # Law 118-9901 is enacted in May 2023, so period 5 of 2023 precedes it and must not be linked.
    codes = ["XA", "XA", "Q"] if n % 3 else ["XB", "XC", None]
    rows = [(year, 5, first, "0001", "SIMULATED RESEARCH", codes[0]), (year, 9, second, "0002", "SIMULATED OPERATIONS", codes[1]),
            (year + 1, 2, third, None, None, codes[2])]
    if (n, year) == (4, 2023) and not whole:
        rows.pop()
    return [dict(transaction_obligated_amount=amount, gross_outlay_amount=None, federal_account=account,
                 account_title=f"Simulated Account {n % 3 + 1}", program_activity_code=code, program_activity_name=name,
                 reporting_fiscal_year=fy, reporting_fiscal_month=period, disaster_emergency_fund_code=tag)
            for fy, period, amount, code, name, tag in rows] + [
        dict(transaction_obligated_amount=None, gross_outlay_amount=5, federal_account=account, account_title="Simulated",
             program_activity_code=None, program_activity_name=None, reporting_fiscal_year=year, reporting_fiscal_month=9)]


def funding_page(rows, body):
    """One page as USAspending serves it: ordered by amount, outlay-only rows last, ties in an order of their own on every page."""
    def key(row):
        amount = row["transaction_obligated_amount"]
        return amount is None, Decimal(str(amount or 0))
    return served(rows, body, key)


def served(rows, body, key, descending=False):
    """One page of a sorted list. Like the real source, it breaks ties differently for every page and page size."""
    size, number = body["limit"], body["page"]
    order = sorted(range(len(rows)), key=lambda n: sha256(f"{size}:{number}:{n}".encode()).digest())
    order.sort(key=lambda n: key(rows[n]), reverse=descending)
    return dict(results=[rows[n] for n in order[(number - 1) * size:number * size]], page_metadata=dict(page=number, hasNext=number * size < len(rows)))


def funding_totals(url, rows, body):
    """The source's own totals over the same rows: for the whole award, or by federal account."""
    totals = {}
    for r in rows:
        totals[r["federal_account"]] = totals.get(r["federal_account"], 0) + Decimal(str(r["transaction_obligated_amount"] or 0))
    if url == spending.ROLLUP:
        return dict(total_transaction_obligated_amount=str(sum(totals.values())), federal_account_count=len(totals))
    return dict(results=[dict(federal_account=a, total_transaction_obligated_amount=str(v)) for a, v in sorted(totals.items())], page_metadata=dict(page=body["page"], hasNext=False))


def _awards(url, body=None):
    """The recipient-window, award-detail, account-funding and federal-account endpoints."""
    if url in (usaspending.SEARCH, spending.COUNT):
        n, span = int(body["filters"]["recipient_search_text"][0][-5:]), body["filters"]["time_period"][0]
        year = int(span["start_date"][:4])
        rows = [{"generated_internal_id": f"CONT_AWD_SIM_{n}_{year}", "Action Date": str(date(year, *day)), "Mod": f"P{k}",
                 "Recipient UEI": uei(n), "Transaction Amount": _actions(n, year)[k], "Awarding Agency": AGENCIES[n % 3]}
                for k, day in enumerate(DAYS) if span["start_date"] <= str(date(year, *day)) <= span["end_date"]]
        return json.dumps(search_page(url, rows, body)).encode()
    elif url == usaspending.HISTORY:
        body = json.loads(_spending(url, body))
        body["results"].reverse()  # Newest first, as requested.
        return json.dumps(body).encode()
    elif url == spending.FUNDING:
        return json.dumps(funding_page(_funding(*map(int, body["award_id"].split("_")[-2:])), body)).encode()
    elif url in (spending.ROLLUP, spending.ACCOUNTS):
        return json.dumps(funding_totals(url, _funding(*map(int, body["award_id"].split("_")[-2:]), whole=True), body)).encode()
    elif "/federal_accounts/" in url:
        code, year = urlsplit(url).path.split("/")[-2], int(parse_qs(urlsplit(url).query)["fiscal_year"][0])
        k = int(code[-1])
        parts = [dict(name=f"Simulated Account {k}", code=f"999-{year}/{year}-{k:04}-000", budgetary_resources_amount=k * 2_000_000_000, obligated_amount=k * 1_500_000_000),
                 dict(name=f"Simulated Account {k}", code=f"999-X-{k:04}-000", budgetary_resources_amount=500_000_000, obligated_amount=250_000_000)]
        return json.dumps(dict(federal_account_code=code, fiscal_year=str(year), account_title=f"Simulated Account {k}",
                               parent_agency_name=AGENCIES[k - 1], children=parts,
                               total_budgetary_resources=sum(p["budgetary_resources_amount"] for p in parts),
                               total_obligated_amount=sum(p["obligated_amount"] for p in parts))).encode()
    else:
        award = urlsplit(url).path.split("/")[-2]
        n, year = map(int, award.split("_")[-2:])
        # The second fictional award began before account reporting did, so part of it has no account.
        total = sum(_actions(n, year))
        tagged = {}
        for row in _funding(n, year):
            if row["transaction_obligated_amount"] is not None and (tag := row["disaster_emergency_fund_code"]):
                tagged[tag] = tagged.get(tag, 0) + row["transaction_obligated_amount"]
        stated = sum(tagged.values()) if (n, year) == (6, 2025) else total  # As the real source does: rows without a code are left out.
        return json.dumps(dict(generated_unique_award_id=award,
                               account_obligations_by_defc=[dict(code=c, amount=v) for c, v in tagged.items()], total_account_obligation=stated,
                               total_obligation=total + (1_000_000 if n == 2 else 0),
                               recipient=dict(recipient_uei=uei(n), business_categories=["Limited Liability Corporation"]))).encode()


def search_page(url, rows, body):
    """Contract search over the given rows, or the source's own count of them."""
    if url == spending.COUNT:
        return dict(results=dict(contracts=len(rows), grants=0, idvs=0))
    return served(rows, body, lambda r: Decimal(str(r[body["sort"]])) if body["sort"] == "Transaction Amount" else r[body["sort"]], body["order"] == "desc")


def _unclear(url, body=None):
    """The same source on a later day. Its totals no longer fit its own lists, so a refresh has to be refused."""
    page = json.loads(_families(url, body) if "recipient/" in url or url == recipients.TOTAL else _awards(url, body))
    if url == spending.ROLLUP:
        page["federal_account_count"] += 1
    elif url == recipients.TOTAL:
        page["results"][0]["aggregated_amount"] += 1_000_000
    return json.dumps(page).encode()


def _parent(n):
    """Fictional families: a unit not yet reviewed, one rejected, and an approved recipient listed under another's parent."""
    return {101: 1, 102: 1, 8: 7}.get(n)


def _named(n):
    return {101: "MV INSTRUMENTS LLC", 102: "Meridian Valve Works Inc"}.get(n) or (ORGS[n - 1][0] if n <= len(ORGS) else STRAY)


def _families(url, body=None):
    """Recipient search, recipient profiles, and the yearly totals by recipient and for the whole search."""
    if "filters" not in (body or {}):
        n = int(body["keyword"][-5:]) if body else int(urlsplit(url).path.split("/")[-2].split("-")[1])
        if body:
            return json.dumps(dict(page_metadata=dict(hasNext=False), results=[dict(id=f"sim-{n}-C", uei=uei(n), recipient_level="C", name=_named(n))])).encode()
        parents = [uei(p) for p in (n, _parent(n)) if p]
        return json.dumps(dict(uei=uei(n), name=_named(n).upper(), alternate_names=[_named(n).upper() + " DIVISION"], business_types=["category_business", "corporate_entity_not_tax_exempt"],
                               parents=[dict(parent_uei=p, parent_name=_named(int(p[-5:])).upper()) for p in parents],
                               location=dict(address_line1="DISCARDED"))).encode()
    n, year = int(body["filters"]["recipient_search_text"][0][-5:]), int(body["filters"]["time_period"][0]["start_date"][:4])
    # One fictional total was revised after the actions were captured, so the check reports a difference.
    rows = [(k, {101: 40_000_000, 102: 3_000_000}.get(k) or sum(_actions(k, year)) + (250_000 if (k, year) == (6, 2024) else 0))
            for k in dict.fromkeys((n, 101, 102, 8)) if k == n or _parent(k) == n]
    if url == recipients.TOTAL:
        return json.dumps(dict(results=[dict(aggregated_amount=sum(v for _, v in rows), time_period=dict(calendar_year=str(year)))])).encode()
    return json.dumps(served([dict(recipient_id=f"sim-{k}-C", uei=uei(k), name=_named(k).upper(), amount=v) for k, v in rows],
                             body, lambda r: r["amount"], descending=True)).encode()


def _laws(url, body=None):
    """The fund-code list, the accounts under one code, and enactment of the simulated appropriations acts."""
    if url == laws.CODES:
        return json.dumps(dict(codes=[dict(
            code=code, public_law="|".join(named), title="|".join("Simulated Appropriations Act" for _ in named), disaster=None,
            urls=[f"http://www.govinfo.gov/content/pkg/PLAW-{p.split()[-1].replace('-', 'publ')}/pdf/x.pdf" for p in named] if "P.L." in named[0] else None)
            for code, named in FUND_CODES.items()])).encode()
    if url == laws.ACCOUNTS:
        rows = [dict(id=k, code=f"999-{k:04}", description=f"Simulated Account {k}", obligation=k * 700_000_000,
                     total_budgetary_resources=k * 900_000_000,
                     children=[dict(code=f"999-X-{k:04}-000", obligation=k * 700_000_000, total_budgetary_resources=k * 900_000_000)])
                for k in (1, 2, 3)]
        return json.dumps(dict(results=rows, page_metadata=dict(page=1, total=len(rows), hasNext=False), totals=dict(
            obligation=sum(r["obligation"] for r in rows),
            total_budgetary_resources=sum(r["total_budgetary_resources"] for r in rows)))).encode()
    cong = re.search(r"/(?:law|bill)/(\d+)/", url)[1]
    year = 2023 if cong == "118" else 2025
    if "/actions" in url:
        return json.dumps(dict(actions=[dict(type="BecameLaw", actionDate=f"{year}-05-20", text=f"Became Public Law No: {cong}-9901.")])).encode()
    return json.dumps(dict(bill=dict(congress=int(cong), type="S", number="99001", title="Simulated Appropriations Act",
                                     updateDateIncludingText=f"{year}-06-01T00:00:00Z",
                                     laws=[dict(type="Public Law", number=f"{cong}-9901")]))).encode()


def _text(url, body=None):
    """Enacted text in GovInfo's plain-text layout: one-year, no-year and unclear paragraphs, and a page break."""
    congress_no = re.search(r"PLAW-(\d+)publ", url)[1]
    year = 2024 if congress_no == "118" else 2025
    return f"""<html><head><title>Simulated</title></head><body><pre>
[{congress_no}th Congress Public Law 9901]
[From the U.S. Government Publishing Office]

[[Page {congress_no} STAT. 9001]]

Public Law {congress_no}-9901
{congress_no}th Congress

                                 An Act

    Making simulated appropriations. &lt;&lt;NOTE: May 20 - [S. 99001]&gt;&gt; 

    Be it enacted, That the following sums are appropriated for the fiscal year ending September 30, {year}, and for other purposes:

                                 TITLE I

                          FICTIONAL DEPARTMENT

                          simulated account 1

                      (including transfer of funds)

    For simulated expenses, including not to exceed $30,000 for 
receptions, $2,000,000,000: Provided, That not to exceed $5,000,000 may 
be used for simulated studies.

                          simulated account 2

    For simulated research, $4,000,000,000, of which 

[[Page {congress_no} STAT. 9002]]

not less than $10,000,000 shall be for simulated grants.

                          simulated account 3

    For simulated construction, $6,000,000,000, to remain available until expended.

                         simulated split account

    For simulated operations, $50,000,000, of which $5,000,000 shall 
remain available until September 30, {year + 1}.

    Sec. 101. None of the funds may exceed $1,000,000 for simulation.
</pre></body></html>""".encode()


def _filings(year):
    for n, (name, sector, _, topic, *_) in enumerate(ORGS, 1):
        total = ROWS[name, year]["lobbying"]
        quarters = [total // 4] * 3 + [total - 3 * (total // 4)]
        cong, number = bill(sector, year)
        for q, amount in enumerate(quarters, 1):
            cite = (f"Issues in H.R. {number} ({cong}th Congress), the Simulated {sector} Act" if q % 2
                    else f"Issues in H.R. {number} and S. 99001, simulated appropriations")
            if (n, year, q) == (n, 2024, 2) and n % 2:
                yield _filing(year, q, f"Q{q}", n, name, topic, cite, expenses=amount + 990_000, late=20)
                yield _filing(year, q, f"{q}A", n, name, topic, cite, expenses=amount, late=55)
            else:
                yield _filing(year, q, f"Q{q}", n, name, topic, cite, expenses=amount, late=20)
            if n % 3 == 0:
                yield _filing(year, q, f"Q{q}", n, name, topic, cite, income=30_000 + 5_000 * n, late=18, firm=True)
    yield _filing(year, 1, "Q1", 77, STRAY, "Community care", "No bill named", expenses=60_000, late=19)
    yield _filing(year, 1, "RR", 77, STRAY, "Community care", "", late=1)


def _filing(year, quarter, kind, n, name, topic, description, income=None, expenses=None, late=20, firm=False):
    posted = date(year + quarter // 4, quarter % 4 * 3 + 1, 1) + timedelta(days=late)
    return dict(filing_uuid=f"sim-{year}-{kind.lower()}-{n}{'-firm' if firm else ''}", filing_type=kind, filing_year=year,
                filing_period=list(lda.QUARTERS)[quarter - 1], income=income and f"{income}.00",
                expenses=expenses and f"{expenses}.00", dt_posted=f"{posted}T09:00:00-04:00",
                registrant=dict(id=(5000 if firm else 1000) + n, name="Fictional registrant"),
                client=dict(id=(3000 if firm else 2000) + n, name=name.upper()),
                lobbying_activities=[dict(general_issue_code_display=topic, description=description,
                                          lobbyists=[dict(lobbyist=dict(last_name="DISCARDED"))])])


def _lda(url):
    query = parse_qs(urlsplit(url).query)
    year, name, page = int(query["filing_year"][0]), query["client_name"][0].upper(), int(query["page"][0])
    rows = [f for f in _filings(year) if name in f["client"]["name"]]
    part = rows[(page - 1) * lda.PAGE_SIZE:page * lda.PAGE_SIZE]
    more = page * lda.PAGE_SIZE < len(rows)
    return json.dumps(dict(count=len(rows), next="more" if more else None, previous=None, results=part)).encode()


def _pac(n):
    name = ORGS[n - 1][0] if n <= len(ORGS) else STRAY
    return dict(committee_id=pac(n), name=f"{name} PAC".upper(), cycles=[2024, 2026], committee_type="Q", designation="B",
                organization_type="C", affiliated_committee_name=name.upper(), treasurer_name="DISCARDED")


def _recipient(n, cycle):
    return dict(committee_id=f"C998000{n:02}", name=f"DEMO COMMITTEE {n:02}", cycle=cycle, committee_type="H", designation="P",
                organization_type=None, affiliated_committee_name=None)


def _fec_rows(n, cycle):
    reports, rows = [], []
    for year in (cycle - 1, cycle):
        if year > 2025:
            break
        total = ROWS[ORGS[n - 1][0], year]["contributions"] if n <= len(ORGS) else 12_000
        for half, amount in ((1, total // 2), (2, total - total // 2)):
            number = n * 100_000 + year * 10 + half
            stray = 500 if n > len(ORGS) and half == 1 else 0  # One deliberate reconciliation failure.
            versions = [(number, True, amount)]
            if (year, half) == (2024, 1):
                versions.insert(0, (number + 50_000, False, amount + 1_000))
            for file_number, current, value in versions:
                reports.append(dict(committee_id=pac(n), file_number=file_number, report_type=f"M{half}", report_year=year,
                                    coverage_start_date=f"{year}-{'01-01' if half == 1 else '07-01'}T00:00:00",
                                    coverage_end_date=f"{year}-{'06-30' if half == 1 else '12-31'}T00:00:00",
                                    most_recent=current, fed_candidate_committee_contributions_period=value + stray,
                                    fed_candidate_contribution_refunds_period=250 if n == 1 and half == 2 else 0,
                                    amendment_chain=[number + 50_000, number] if (year, half) == (2024, 1) and current else [file_number],
                                    most_recent_file_number=number))
                base = dict(committee_id=pac(n), line_number="23", file_number=file_number, entity_type="CCM",
                            recipient_committee_id=_recipient((n + half) % 4 + 1, cycle)["committee_id"],
                            recipient_committee=_recipient((n + half) % 4 + 1, cycle), candidate_id=None,
                            recipient_name="DISCARDED", disbursement_date=f"{year}-0{half * 4}-12")
                rows.append(dict(base, sub_id=f"{file_number}1", transaction_id=f"SB23.{year}{half}",
                                 disbursement_amount=value, memo_code=None))
                rows.append(dict(base, sub_id=f"{file_number}2", transaction_id=f"SB23.{year}{half}M",
                                 disbursement_amount=value, memo_code="X"))
    return reports, rows


def _fec(url):
    parts = urlsplit(url)
    n = int(re.search(r"C999000(\d\d)", url)[1])
    if parts.path.endswith("/reports/"):
        cycle = int(parse_qs(parts.query)["cycle"][0])
        body = dict(results=_fec_rows(n, cycle)[0], pagination=dict(pages=1))
    elif "schedule_b" in parts.path:
        cycle = int(parse_qs(parts.query)["two_year_transaction_period"][0])
        body = dict(results=_fec_rows(n, cycle)[1], pagination=dict(last_indexes=None))
    else:
        body = dict(results=[_pac(n)])
    return json.dumps(body).encode()


def _congress(url):
    path = urlsplit(url).path
    cong, kind, number = re.search(r"/bill/(\d+)/(\w+)/(\d+)", path).groups()
    k = int(number) % 10 if kind == "hr" else 0
    if path.endswith("/relatedbills"):
        # The source's count is one higher than its list, as it often is in reality. One bill's text is in the law.
        labels = [("Related bill", "CRS")] + [("Contained in public law", "CRS")] * (k == 1)
        rows = [dict(congress=int(cong), type="S", number=99001, title="Simulated Appropriations Act",
                     latestAction=dict(actionDate="2023-05-20", text=f"Became Public Law No: {cong}-9901."),
                     relationshipDetails=[dict(type=t, identifiedBy=who) for t, who in labels]),
                dict(congress=int(cong), type="HR", number=90011 + k, title="Simulated Companion Act", latestAction=None,
                     relationshipDetails=[dict(type="Identical bill", identifiedBy="CRS")])]
        body = dict(relatedBills=rows, pagination=dict(count=len(rows) + 1))
    elif path.endswith("/committees"):
        picks = [COMMITTEES[k % 3], COMMITTEES[1]] if kind == "hr" else [COMMITTEES[1]]
        body = dict(committees=[dict(systemCode=c, name=name, chamber=chamber) for c, name, chamber in dict.fromkeys(picks)])
    else:
        title = f"Simulated {SECTORS[k - 1]} Act" if kind == "hr" else "Simulated Appropriations Act"
        year = 2023 if cong == "118" else 2025
        body = dict(bill=dict(congress=int(cong), type=kind.upper(), number=number, title=title,
                              introducedDate=f"{year}-02-03",
                              updateDateIncludingText=f"{year}-06-01T00:00:00Z", policyArea=dict(name="Simulated policy area"),
                              laws=[dict(type="Simulated Law", number=f"{cong}-9901")] if kind == "s" else [],
                              latestAction=dict(actionDate=f"{year}-05-20", text="Simulated action.")))
    return json.dumps(body).encode()


def _mark(capture):
    """Point every page at a reserved domain so that fixtures can never pass as official records."""
    for page in capture["pages"]:
        parts = urlsplit(page["public_url"])
        page["public_url"] = f"https://example.invalid/synthetic/{parts.netloc}{parts.path}" + (f"?{parts.query}" if parts.query else "")
    for record in capture["records"]:
        for law in record["fields"].get("laws", []):
            law["text_url"] = f"https://example.invalid/synthetic/law/{law['law_id']}"
    return capture


def captures():
    for year in (2023, 2024, 2025):
        for day in DAYS:
            batch = ingest.from_usaspending(usaspending.capture(date(year, *day), _spending))
            for record in batch["records"]:
                record["fields"]["awarding_agency"] = AGENCIES[int(record["fields"]["recipient_uei"][-5:]) % 3]
            yield _mark(batch)
        for name, *_ in ORGS:
            yield _mark(lda.capture(name, year, _lda))
    for year in (2023, 2024, 2025):
        for n in range(1, len(ORGS) + 2):
            for quarter in range(4):
                if (n, year, quarter) == (2, 2025, 3):
                    continue  # A deliberate gap, so the demo shows partial coverage.
                start = date(year, quarter * 3 + 1, 1)
                stop = date(year + quarter // 3, (quarter * 3 + 3) % 12 + 1, 1) - timedelta(days=1)
                yield _mark(spending.capture_window(uei(n), start, stop, _awards))
        yield _mark(spending.capture_funding([f"CONT_AWD_SIM_{n}_{year}" for n in range(1, len(ORGS) + 2)], _awards))
    yield _mark(recipients.capture_profiles([uei(n) for n in (*range(1, len(ORGS) + 2), 101, 102)], _families))
    yield _mark(recipients.capture_families([(uei(n), year) for n in range(1, len(ORGS) + 1) for year in (2023, 2024, 2025)], _families))
    for n in range(1, len(ORGS) + 2):
        for cycle in (2024, 2026):
            yield _mark(fec.capture(pac(n), cycle, _fec))
    ids = [f"{c}-hr-{90001 + k}" for c in (118, 119) for k in range(4)] + ["118-s-99001", "119-s-99001"]
    yield _mark(congress.capture(ids, _congress))
    yield _mark(congress.capture_related([b for b in ids if "-hr-" in b], _congress))
    yield _mark(laws.capture_codes(["XA", "XC"], _laws))
    yield _mark(laws.capture_laws(["118-9901", "119-9901"], _laws))
    yield _mark(appropriations.capture_text(["118-9901", "119-9901"], _text))
    yield _mark(appropriations.capture_accounts([f"999-{k:04}" for k in (1, 2, 3)], _awards))
    # Two later refreshes fail their checks. The records above stay in use and are marked as an earlier reading.
    yield _mark(spending.capture_funding(["CONT_AWD_SIM_1_2025"], _unclear))
    yield _mark(recipients.capture_families([(uei(1), 2025)], _unclear))


def seed(dsn=None):
    """Load every capture and approve the eight fictional organizations. Refuses production databases."""
    with db.connect(dsn) as conn:
        if db.dataset_kind(conn) != "synthetic":
            raise ValueError("Synthetic data can only be loaded into a synthetic database")
        if conn.execute("SELECT 1 FROM organization LIMIT 1").fetchone():
            raise ValueError("Database is already seeded")
    totals = {}
    for capture in captures():
        for key, n in ingest.load(capture, dsn).items():
            totals[key] = totals.get(key, 0) + n if key != "run" else n
    with db.connect(dsn) as conn:
        for n, (name, sector, *_) in enumerate(ORGS, 1):
            org = slug(name)
            entities.add_organization(conn, org, name, sector)
            for scheme, identifier, relation in (("uei", uei(n), "same_entity"), ("lda_client", str(2000 + n), "same_entity"),
                                                 ("lda_client", str(3000 + n), "same_entity"), ("fec_committee", pac(n), "connected_pac")):
                if identifier == str(3000 + n) and n % 3:
                    continue
                entities.decide(conn, scheme=scheme, identifier=identifier, org_id=org, decision="approved",
                                relation=relation, reviewer=REVIEWER, valid_from=date(2023, 1, 1), valid_to=date(2025, 12, 31),
                                evidence_url="https://example.invalid/synthetic/review",
                                rationale="Fictional approval for the demo dataset.")
        entities.decide(conn, scheme="uei", identifier=uei(102), org_id=slug(ORGS[0][0]), decision="rejected", reviewer=REVIEWER,
                        evidence_url="https://example.invalid/synthetic/review", rationale="Fictional rejection for the demo dataset.")
        entities.propose(conn)
        # The third account stays unreviewed.
        for k in (1, 2):
            laws.decide(conn, fund_code="XA", law_id="118-9901", federal_account=f"999-{k:04}", decision="approved",
                        reviewer=REVIEWER, locator=f"Simulated title {k}, section 10{k}",
                        evidence_url="https://example.invalid/synthetic/law/118-9901",
                        rationale="Fictional approval for the demo dataset.")
        # Two paragraphs are linked. The rest stay in the queue, and the third account stays unreviewed.
        for row in appropriations.queue(conn):
            if row["law_id"] == "118-9901" and row["same_title"] and row["treasury_account"] in ("999-2024/2024-0001-000", "999-2024/2024-0002-000"):
                appropriations.decide(conn, law_id=row["law_id"], provision_key=row["provision_key"], treasury_account=row["treasury_account"],
                                      decision="approved", reviewer=REVIEWER, expected_event=row["source_event"],
                                      crosswalk_url="https://example.invalid/synthetic/budget-appendix",
                                      crosswalk_locator="Simulated appendix, page 12", rationale="Fictional approval for the demo dataset.")
        conn.execute("ANALYZE")  # A bulk load leaves the planner without row counts until autovacuum runs.
    return totals
