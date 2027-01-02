"""Which public law a fund code stands for, which accounts report under it, and human review of the link.

The code list and the account listing both come from USAspending; enactment comes from Congress.gov.
Only a code that names exactly one law can support a link. Nothing is matched by title or topic.
"""
from decimal import Decimal
import re

from usaspending import BASE

from .entities import _reviewer
from .transport import Capture, money, require, text

CODES = BASE + "references/def_codes/"
ACCOUNTS = BASE + "disaster/federal_account/spending/"
LAW_BASE = "https://api.congress.gov/v3/law/"
PER_PAGE = 100
MAX_PAGES = 10
LAW_ID = re.compile(r"(1\d\d)-([1-9]\d{0,3})")
CODE = re.compile(r"[A-Z0-9]{1,3}")
NAMED = re.compile(r"(Emergency|Non-emergency|Disaster|Wildfire Suppression) P\.L\. (\d{2,3}-\d+)")
TEXT_URL = re.compile(r"https?://(?:www\.)?govinfo\.gov/content/pkg/PLAW-(\d+)publ(\d+)/\S+")
TREASURY = re.compile(r"(?:\d{3}-)?(\d{3})-(X|(\d{4})/(\d{4}))-(\d{4})-\d{3}")


def _named(row):
    """The laws one code names. Codes such as Q describe money that no listed law designated."""
    parts = [NAMED.fullmatch(p.strip()) for p in text(row["public_law"]).split("|")]
    if not any(parts):
        return []
    titles, urls = text(row["title"]).split("|"), row["urls"] or []
    require(all(parts) and len(parts) == len(titles) == len(urls), "Fund code laws are incomplete")
    laws = []
    for match, title, url in zip(parts, titles, urls):
        link = TEXT_URL.fullmatch(url)
        require(link and "-".join(link.groups()) == match[2], "Law text link names another law")
        laws.append(dict(law_id=match[2], designation=match[1], title=text(title),
                         text_url="https://" + url.split("://", 1)[1]))
    require(len({law["law_id"] for law in laws}) == len(laws), "Repeated law")
    return sorted(laws, key=lambda law: law["law_id"])


def capture_codes(codes, transport):
    """The full code list, plus every account reported under each requested code."""
    codes = sorted(set(codes))
    require(len(codes) <= 20 and all(CODE.fullmatch(c) for c in codes), "Request up to 20 valid codes")
    out = Capture("USAspending", dict(fund_codes=codes), transport)
    body, page = out.get(CODES)
    listed = {text(row["code"]): _named(row) for row in body["codes"]}
    require(len(listed) == len(body["codes"]) > 0, "Repeated fund code")
    for code, laws in listed.items():
        out.add("fund_code", code, page, dict(fund_code=code, laws=laws))
    for code in codes:
        require(code in listed, "Unknown fund code")
        if len(listed[code]) != 1:
            out.skip("code_does_not_name_one_law")
            continue
        _accounts(out, code)
    return out.result()


def _accounts(out, code):
    """One code's listing. It is sorted by the account's own identifier, which no two rows share, so there are no ties to settle."""
    lines, first, total, last = {}, None, None, None
    for number in range(1, MAX_PAGES + 1):
        body, page = out.post(ACCOUNTS, dict(filter=dict(def_codes=[code]), spending_type="total",
                                            pagination=dict(limit=PER_PAGE, page=number, sort="id", order="asc")))
        meta, totals = body["page_metadata"], (money(body["totals"]["obligation"]), money(body["totals"]["total_budgetary_resources"]))
        first, total = page if first is None else first, total or (meta["total"], totals)
        require(meta["page"] == number and total == (meta["total"], totals), "Listing changed while paging")
        require(type(meta["hasNext"]) is bool and (len(body["results"]) == PER_PAGE or not meta["hasNext"]), "A page before the last was not full")
        for row in body["results"]:
            number_of = int(text(row["id"]))
            require(last is None or number_of > last, "Accounts are out of order")
            last = number_of
            account = text(row["code"])
            require(row["children"], "Account lacks Treasury accounts")
            for child in row["children"]:
                symbol = text(child["code"])
                match = TREASURY.fullmatch(symbol)
                require(match and f"{match[1]}-{match[5]}" == account and symbol not in lines, "Unexpected Treasury account")
                lines[symbol] = dict(
                    treasury_account=symbol, federal_account=account, account_title=text(row["description"]),
                    first_year=match[3] and int(match[3]), last_year=match[4] and int(match[4]),
                    obligated=money(child["obligation"]), resources=money(child["total_budgetary_resources"]))
        if not meta["hasNext"]:
            break
    else:
        raise ValueError("Page budget exceeded")
    require(len({line["federal_account"] for line in lines.values()}) == total[0], "Account listing is incomplete")
    if any(sum(Decimal(line[k]) for line in lines.values()) != Decimal(stated) for k, stated in zip(("obligated", "resources"), total[1])):
        out.withhold("fund_code_listing", code, "listing_total_differs")
        return
    out.add("fund_code_listing", code, first, dict(fund_code=code, obligated=total[1][0], resources=total[1][1],
                                                   accounts=[lines[k] for k in sorted(lines)]))


def capture_laws(law_ids, transport):
    """Bill, title and enactment date of public laws, as recorded by Congress.gov."""
    law_ids = sorted(set(law_ids))
    require(0 < len(law_ids) <= 50, "Request between 1 and 50 laws")
    out = Capture("Congress", dict(laws=law_ids), transport)
    for law_id in law_ids:
        match = LAW_ID.fullmatch(law_id)
        require(match, "Invalid law ID")
        body, page = out.get(f"{LAW_BASE}{match[1]}/pub/{match[2]}", dict(format="json"))
        bill = body["bill"]
        require(any(l["type"] == "Public Law" and l["number"] == law_id for l in bill.get("laws") or []), "Bill did not become this law")
        kind, number = text(bill["type"]).lower(), text(bill["number"])
        listing, _ = out.get(f"https://api.congress.gov/v3/bill/{int(bill['congress'])}/{kind}/{number}/actions",
                             dict(format="json", limit=250))
        days = {a["actionDate"] for a in listing["actions"] if a["type"] == "BecameLaw"
                and re.fullmatch(rf"Became Public Law No: {law_id}\.?", " ".join(a["text"].split()))}
        require(len(days) == 1, "Enactment date is missing or disputed")
        out.add("enacted_law", law_id, page, dict(law_id=law_id, bill_id=f"{bill['congress']}-{kind}-{number}",
                                                  title=text(bill["title"]), enacted_on=days.pop()),
                version=bill.get("updateDateIncludingText") or bill.get("updateDate"))
    return out.result()


def queue(conn):
    """Links behind approved awards that need a decision, largest first."""
    # Each side is built once. Joined directly, the planner can rebuild the links for every funding line.
    return conn.execute("""WITH l AS MATERIALIZED (SELECT * FROM law_account_link WHERE status IN ('awaiting_review', 'review_outdated', 'reviewer_not_authenticated')),
          stale AS MATERIALIZED (SELECT native_id, record_type FROM refresh_standing WHERE record_type IN ('award_funding', 'fund_code_listing')),
          f AS MATERIALIZED (SELECT fund_code, federal_account, count(DISTINCT award_id) AS awards,
            count(DISTINCT award_id) FILTER (WHERE award_id IN (SELECT native_id FROM stale WHERE record_type='award_funding')) AS awards_not_refreshed, sum(obligation) AS obligation,
            sum(abs(obligation)) AS size FROM funding_line WHERE fund_code IS NOT NULL GROUP BY 1, 2)
        SELECT l.fund_code, l.law_id, l.federal_account, l.account_title, l.law_title, l.text_url, l.status, l.source_event,
          f.awards, f.obligation, f.awards_not_refreshed,
          l.fund_code IN (SELECT native_id FROM stale WHERE record_type='fund_code_listing') AS listing_not_refreshed FROM l JOIN f USING (fund_code, federal_account) ORDER BY f.size DESC, 1, 3""").fetchall()


def quarantine(conn):
    """Approvals made before logins were required, whether or not an award uses them."""
    return conn.execute("""SELECT review_id, fund_code, law_id, federal_account, account_title, source_event FROM law_account_link
        WHERE status = 'reviewer_not_authenticated' ORDER BY fund_code, law_id, federal_account""").fetchall()


def decide(conn, *, fund_code, law_id, federal_account, decision, reviewer, evidence_url, rationale,
           locator=None, role="reviewer", expected_event=None):
    """Record a decision against the exact source revisions now loaded. The database enforces what is allowed."""
    link = conn.execute("""SELECT code_evidence, law_evidence, evidence, source_event FROM law_account_link
        WHERE (fund_code, law_id, federal_account) = (%s, %s, %s)""", (fund_code, law_id, federal_account)).fetchone()
    require(link, "No source record states this link")
    require(expected_event is None or expected_event == link["source_event"], "Source changed. Recheck the review queue")
    return conn.execute("""INSERT INTO law_link_review(fund_code, law_id, federal_account, decision, locator, evidence_url,
          rationale, reviewer_id, code_evidence, law_evidence, listing_evidence, source_event)
          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (fund_code, law_id, federal_account, decision, locator, evidence_url, rationale,
                         _reviewer(conn, reviewer, role), link["code_evidence"], link["law_evidence"],
                         link["evidence"], link["source_event"])).fetchone()["id"]
