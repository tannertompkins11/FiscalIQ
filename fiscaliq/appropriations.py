"""Annual appropriations: amounts and periods read from enacted text, Treasury account symbols, and review.

The text comes from GovInfo and the symbols from USAspending. Neither names the other. Agreement on the
period of availability narrows the choice, and a matching title only orders the queue. A person records
the link and cites an official source that states the account. Anything unclear in the text is held.
"""
from collections import Counter
from hashlib import sha256
from html import unescape
import re

from usaspending import BASE

from .entities import _reviewer
from .laws import LAW_ID, TREASURY
from .spending import ACCOUNT, FISCAL_YEARS
from .transport import Capture, money, require, text

TEXT_URL = "https://www.govinfo.gov/content/pkg/{0}/html/{0}.htm"
PAGE = re.compile(r"\[\[Page (?:(\d+ STAT\. \d+)|[^\]]*)\]\]")
NOTE = re.compile(r"<<NOTE:.*?>>", re.S)
# Require the complete token. A comma introducing a clause is not a thousands separator.
DOLLARS = re.compile(r"\$((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?)"
                     r"(?!\w|[.,]\d|\s+(?:hundred|thousand|million|billion|trillion|[kmbt])\b)", re.I)
# An amount introduced this way is part of, or a cap within, another amount.
WITHIN = re.compile(r"(?:of which|not to exceed|not more than|not less than|no less than|up to|at least|including|in excess of)"
                    r"(?:\s+(?:not to exceed|not more than|not less than|no less than|up to|at least|approximately))?\s*$", re.I)
YEAR = re.compile(r"for the fiscal year ending September 30, (\d{4})")
REMAINS = re.compile(r"\bremains? available\b(?:\s+(until expended|until September 30, (\d{4})))?")
ADVANCE = re.compile(r"\bbecomes? available\b|\bavailable (?:on|beginning(?: on)?) October 1\b")
OPENING = re.compile(r"(?:In addition, )?[Ff]or\b")


def _blocks(raw, law_id):
    """Paragraphs and headings with the Statutes at Large page each one starts on."""
    body = re.search(r"<pre>(.*)</pre>", raw, re.S)
    require(body, "Law text has an unexpected layout")
    body = unescape(body[1]).replace("\r\n", "\n")
    congress, number = law_id.split("-")
    require(re.search(rf"^\[{congress}(?:st|nd|rd|th) Congress Public Law {number}\]\s*$", body, re.M), "Text is for another law")
    # A margin note alone on its line is dropped with the line, so it does not split a paragraph.
    body = NOTE.sub("\x01", body)
    blocks, page, gap, turned = [], None, True, False
    for line in body.split("\n"):
        if "\x01" in line and not (line := line.replace("\x01", "")).strip():
            continue
        if marker := PAGE.fullmatch(line.strip()):
            page, gap, turned = marker[1] or page, True, True
        elif not line.strip():
            gap = True
        else:
            indent = len(line) - len(line.lstrip())
            # A page break inside a paragraph is followed by an unindented line.
            if gap and not (turned and indent == 0 and blocks and not blocks[-1]["heading"]):
                blocks.append(dict(page=page, lines=[], heading=True))
            blocks[-1]["lines"].append(line.strip())
            blocks[-1]["heading"] &= indent > 4
            gap = turned = False
    for block in blocks:
        yield " ".join(" ".join(block["lines"]).split()), block["page"], block["heading"]


def _terms(paragraph, year):
    """The amount and period one paragraph states, or why they cannot be told apart from others."""
    main = re.split(r"[:,;.]\s*Provided\b", paragraph)[0]
    amounts, matched = [], 0
    total_start = 0
    for match in DOLLARS.finditer(main):
        digits = match[1].replace(",", "")
        if len(digits.partition(".")[0]) > 16 or not digits.strip("0."):
            continue  # Outside the positive numeric(18,2) range of law_provision.
        matched += 1
        if not WITHIN.search(main[:match.start()]):
            total_start = match.start()
            amounts.append(digits)
    periods = {(m[1] and (m[2] or "expended")) for m in REMAINS.finditer(paragraph)}
    # A period attached to a carve-out cannot be assigned to the entire account.
    period = REMAINS.search(main)
    part = period and re.search(r"\b(?:of which|including)\b", main[total_start:period.start()], re.I)
    unparsed = re.search(r"\bavailable\b", REMAINS.sub("", paragraph), re.I)
    split = unparsed or len(periods) > 1 or None in periods or (
        periods and (not period or period.start() < total_start or part))
    last = next(iter(periods), None)
    no_year = last == "expended"
    # With no period stated, an annual act's money can be obligated only in its own fiscal year.
    last_year = None if no_year else int(last) if last else year
    held = ("advance" if ADVANCE.search(paragraph) else "several_amounts" if len(amounts) != 1 or matched != main.count("$")
            else "several_periods" if split else "fiscal_year_not_stated" if year is None
            else "several_periods" if last_year is not None and last_year < year else None)
    if held:
        return dict(amount=None, first_year=None, last_year=None, no_year=False, held=held)
    return dict(amount=money(amounts[0]), first_year=year, last_year=last_year, no_year=no_year, held=None)


def provisions(raw, law_id):
    """Every paragraph that appropriates money under an account heading, plus counts of what was passed over."""
    found, skipped, seen = [], Counter(), Counter()
    division = title = agency = heading = act_year = year = None
    previous = False
    for content, page, is_heading in _blocks(raw, law_id):
        if match := re.match(r"DIVISION ([A-Z]+)\s*(?:--|-)\s*(.+)", content):
            division, title, agency, heading, year, previous = f"Division {match[1]}", None, None, None, act_year, False
        elif match := re.fullmatch(r"TITLE ([IVXLC]+)(?:\s*--\s*(.+))?", content):
            title, agency, heading, previous = f"Title {match[1]}", match[2], None, False
        elif is_heading:
            if content.startswith("("):
                continue  # "(including transfer of funds)" qualifies the heading above it.
            if previous:
                agency = heading
            heading, previous = content, True
        elif OPENING.match(content) and "$" in content:
            previous = False
            if not heading or not page:
                skipped["heading_not_recognized"] += 1
                continue
            terms = _terms(content, year)
            if "limitation" in heading.lower():
                terms = dict(amount=None, first_year=None, last_year=None, no_year=False, held="limitation")
            identity = "|".join(str(v) for v in (law_id, division, title, agency, heading, content))
            seen[identity] += 1
            found.append(dict(
                provision_key=sha256(f"{identity}|{seen[identity]}".encode()).hexdigest()[:16], position=len(found) + 1,
                division=division, title=title, agency=agency, heading=heading, statute_page=page, fiscal_year=year,
                excerpt=content if len(content) <= 700 else content[:699] + "…", **terms))
        else:
            # Only the clause that opens the act or a division sets the year. A general provision can name another one.
            if (match := YEAR.search(content)) and "$" not in content and re.search(r"\bsums\b.*for the fiscal year|namely:$", content, re.I):
                year = int(match[1])
                act_year = year if division is None else act_year
            if "$" in content:
                skipped["amount_outside_an_account_paragraph"] += 1
            # A heading never carries past other text, so it cannot be attached to the wrong paragraph.
            heading, previous = None, False
    require(found, "No appropriation paragraph was recognized")
    return found, skipped


def capture_text(law_ids, transport):
    """The appropriation paragraphs of enacted laws, read from the GovInfo text."""
    law_ids = sorted(set(law_ids))
    require(0 < len(law_ids) <= 10 and all(LAW_ID.fullmatch(i) for i in law_ids), "Request between 1 and 10 valid laws")
    out = Capture("GovInfo", dict(laws=law_ids), transport)
    for law_id in law_ids:
        raw, page = out.get_text(TEXT_URL.format("PLAW-" + law_id.replace("-", "publ")))
        rows, skipped = provisions(raw, law_id)
        out.excluded.update({k: out.excluded.get(k, 0) + n for k, n in skipped.items()})
        out.add("law_text", law_id, page, dict(law_id=law_id, provisions=rows))
    return out.result()


def capture_accounts(accounts, transport, years=FISCAL_YEARS):
    """Treasury accounts under each federal account, with their availability years and yearly amounts."""
    accounts = sorted(set(accounts))
    require(0 < len(accounts) <= 40 and all(ACCOUNT.fullmatch(a) for a in accounts), "Request between 1 and 40 accounts")
    out, definitions = Capture("USAspending", dict(treasury_accounts=accounts), transport), {}
    for account in accounts:
        for year in years:
            body, page = out.get(f"{BASE}federal_accounts/{account}/", dict(fiscal_year=year))
            require(body["federal_account_code"] == account and int(body["fiscal_year"]) == year, "Unexpected account")
            listed = set()
            for child in body["children"]:
                symbol = text(child["code"])
                match = TREASURY.fullmatch(symbol)
                require(match and f"{match[1]}-{match[5]}" == account and symbol not in listed, "Unexpected Treasury account")
                listed.add(symbol)
                if symbol.count("-") > 3:
                    out.skip("transfer_account")  # Money allotted to another agency; the law names the parent account.
                    continue
                # A later year's wording wins, so one batch holds one definition per symbol.
                definitions[symbol] = page, dict(
                    treasury_account=symbol, federal_account=account, title=text(child["name"]), agency=text(body["parent_agency_name"]),
                    first_year=match[3] and int(match[3]), last_year=match[4] and int(match[4]))
                if child["budgetary_resources_amount"] is None or child["obligated_amount"] is None:
                    out.skip("treasury_account_year_not_reported")
                    continue
                key = f"{symbol}:{year}"
                out.add("treasury_account_year", key, page, dict(
                    account_year_id=key, treasury_account=symbol, fiscal_year=year,
                    budgetary_resources=money(child["budgetary_resources_amount"]), obligated=money(child["obligated_amount"])))
    for symbol, (page, fields) in sorted(definitions.items()):
        out.add("treasury_account", symbol, page, fields)
    return out.result()


def queue(conn, account=None, limit=200):
    """Undecided pairs for accounts behind approved awards.

    By default only pairs whose titles match, which is a place to start and proves nothing. Naming a federal
    account lists every paragraph with the same period, because official titles often differ."""
    return conn.execute("""WITH used AS MATERIALIZED (SELECT DISTINCT federal_account FROM funding_line),
          done AS MATERIALIZED (SELECT law_id, provision_key, treasury_account, status FROM appropriation_link),
          found AS MATERIALIZED (
            SELECT p.*, coalesce(d.status, 'awaiting_review') AS status FROM appropriation_pair p JOIN used USING (federal_account)
            LEFT JOIN done d USING (law_id, provision_key, treasury_account)
            WHERE (CASE WHEN %(account)s::text IS NULL THEN p.same_title OR d.status IS NOT NULL ELSE p.federal_account = %(account)s END)
              AND (d.status IS NULL OR d.status IN ('review_outdated','contested','withdrawn'))
              AND (d.status IS NOT NULL OR NOT EXISTS (SELECT 1 FROM done o WHERE o.status = 'approved'
                AND (o.law_id, o.provision_key) = (p.law_id, p.provision_key)))
            ORDER BY p.same_title DESC, p.amount DESC, p.law_id, p.provision_key, p.treasury_account LIMIT %(limit)s)
        SELECT law_id, provision_key, treasury_account, heading, agency, account_title, account_agency, amount, first_year, last_year,
          statute_page, same_title, status, (SELECT max(id) FROM revision_event WHERE observed IN (text_evidence, account_evidence, law_evidence)
            AND outcome IN ('inserted','revised')) AS source_event FROM found
        ORDER BY same_title DESC, amount DESC, law_id, provision_key, treasury_account""", dict(account=account, limit=limit)).fetchall()


def decide(conn, *, law_id, provision_key, treasury_account, decision, reviewer, rationale, expected_event,
           crosswalk_url=None, crosswalk_locator=None, role="reviewer"):
    """Record a decision on the exact revisions now loaded. The database enforces what is allowed."""
    pair = conn.execute("""SELECT text_evidence, account_evidence, law_evidence FROM appropriation_pair
        WHERE (law_id, provision_key, treasury_account) = (%s, %s, %s)""", (law_id, provision_key, treasury_account)).fetchone()
    require(pair, "The enacted text and this account do not state the same period of availability")
    return conn.execute("""INSERT INTO appropriation_review(law_id, provision_key, treasury_account, decision, crosswalk_url,
          crosswalk_locator, rationale, reviewer_id, text_evidence, account_evidence, law_evidence, source_event)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (law_id, provision_key, treasury_account, decision, crosswalk_url, crosswalk_locator, rationale,
                         _reviewer(conn, reviewer, role), pair["text_evidence"], pair["account_evidence"], pair["law_evidence"],
                         expected_event)).fetchone()["id"]
