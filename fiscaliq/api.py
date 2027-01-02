"""Read-only HTTP API over approved data. Money is returned as exact decimal strings."""
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import os
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

from . import db

ROOT = db.SQL.parent
Year = Annotated[int, Query(ge=2023, le=2025)]
Measure = Literal["obligations", "lobbying", "contributions"]
Sector = Literal["Defense", "Healthcare", "Technology", "Energy"]
NodeType = Literal["organization", "recipient", "lda_client", "committee", "agency", "issue", "bill",
                   "congressional_committee", "award", "federal_account", "law"]
NOTICE = ("Separate financial measures from public records. Shared bills, issues or committees show overlap "
          "in the records. They do not show that spending caused a decision.")
COLUMNS = ("src_type", "src_id", "dst_type", "dst_id", "kind")


def connection():
    with db.connect(read_only=True) as conn:
        conn.execute("SET LOCAL statement_timeout = '10s'")
        conn.execute("SET LOCAL TIME ZONE 'UTC'")  # Report dates must not depend on the database host.
        yield conn


Conn = Annotated[object, Depends(connection)]


@asynccontextmanager
async def lifespan(app):
    with db.connect(read_only=True) as conn:
        kind = db.dataset_kind(conn)
    # Serving real records is an owner decision; see docs/PUBLICATION_GATE.md.
    if kind == "production" and os.environ.get("FISCALIQ_ALLOW_PRODUCTION") != "owner-approved":
        raise RuntimeError("Refusing to serve a production dataset without owner approval")
    yield


app = FastAPI(title="FiscalIQ", version="0.14.0", lifespan=lifespan,
              description="Read-only federal financial records. Unapproved mappings are excluded.")


def plain(row):
    return {k: str(v) if isinstance(v, Decimal) else v for k, v in row.items()}


def rows(conn, query, params=()):
    return [plain(r) for r in conn.execute(query, params)]


@app.get("/api/meta")
def meta(conn: Conn):
    """Dataset kind, coverage and quality. Clients must show the dataset kind."""
    return dict(dataset=db.dataset_kind(conn), notice=NOTICE, years=[2023, 2024, 2025],
                sources=rows(conn, """SELECT source, count(*) AS runs, max(finished_at) AS last_success,
                    sum(inserted) AS records, sum(conflict) AS conflicts FROM ingest_run WHERE status='succeeded' GROUP BY source ORDER BY source"""),
                quality=rows(conn, "SELECT * FROM quality_check"))


@app.get("/api/organizations")
def organizations(conn: Conn, year: Year = 2025, sector: Sector | None = None):
    """Every organization with separate measures for the year and the year before."""
    return rows(conn, """SELECT y.*, p.obligations AS prior_obligations, p.lobbying AS prior_lobbying,
          p.contributions AS prior_contributions, h.hhi AS agency_hhi, h.agencies
        FROM organization_year y LEFT JOIN organization_year p ON p.org_id=y.org_id AND p.year=y.year-1
        LEFT JOIN agency_concentration h ON h.org_id=y.org_id AND h.year=y.year
        WHERE y.year=%(year)s AND (%(sector)s::text IS NULL OR y.sector=%(sector)s) ORDER BY y.name""",
                dict(year=year, sector=sector))


@app.get("/api/totals")
def totals(conn: Conn, year: Year = 2025, sector: Sector | None = None):
    """Cross-organization totals. A PAC shared by several organizations is counted once."""
    return rows(conn, """WITH o AS (SELECT id FROM organization WHERE %(sector)s::text IS NULL OR sector=%(sector)s)
        SELECT (SELECT sum(obligation) FROM contract_action WHERE org_id IN (SELECT id FROM o)
            AND extract(year FROM action_date)=%(year)s) AS obligations,
          (SELECT sum(in_house_expense) FROM lobbying WHERE org_id IN (SELECT id FROM o)
            AND extract(year FROM quarter_end)=%(year)s) AS lobbying,
          (SELECT sum(amount) FROM pac_giving g WHERE extract(year FROM paid_on)=%(year)s AND EXISTS (
            SELECT 1 FROM affiliation a WHERE a.pac_id=g.pac_id AND a.org_id IN (SELECT id FROM o)
            AND g.paid_on>=a.valid_from AND (a.valid_to IS NULL OR g.paid_on<=a.valid_to))) AS contributions""",
                dict(year=year, sector=sector))[0]


@app.get("/api/organizations/{org_id}/quarters")
def quarters(conn: Conn, org_id: str):
    result = rows(conn, "SELECT * FROM organization_quarter WHERE org_id=%s ORDER BY quarter_start", (org_id,))
    if not result:
        raise HTTPException(404, "Unknown organization")
    return result


@app.get("/api/organizations/{org_id}/records")
def records(conn: Conn, org_id: str, measure: Measure, year: Year,
            limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0):
    """The source records that add up to one organization-year measure."""
    query = {
        "obligations": """SELECT transaction_id AS id, action_date AS on_date, obligation AS amount,
            awarding_agency AS detail, evidence FROM contract_action WHERE org_id=%(org)s""",
        "lobbying": """SELECT filing_id AS id, quarter_end AS on_date, in_house_expense AS amount,
            'Quarterly report' AS detail, evidence FROM lobbying WHERE org_id=%(org)s AND in_house_expense IS NOT NULL""",
        "contributions": """SELECT g.transaction_id AS id, g.paid_on AS on_date, g.amount,
            coalesce(e.name, g.recipient_committee) AS detail, g.evidence FROM pac_giving g
            JOIN affiliation a ON a.pac_id=g.pac_id AND a.org_id=%(org)s AND g.paid_on>=a.valid_from
              AND (a.valid_to IS NULL OR g.paid_on<=a.valid_to)
            LEFT JOIN source_entity e ON e.scheme='fec_committee' AND e.identifier=g.recipient_committee""",
    }[measure]
    return rows(conn, f"""SELECT f.*, count(*) OVER () AS total_records, sum(amount) OVER () AS total_amount,
          p.source, p.public_url, p.retrieved_at, p.payload_sha256
        FROM ({query}) f JOIN provenance p ON p.id=f.evidence WHERE extract(year FROM on_date)=%(year)s
        ORDER BY on_date, f.id LIMIT %(limit)s OFFSET %(offset)s""",
                dict(org=org_id, year=year, limit=limit, offset=offset))


@app.get("/api/organizations/{org_id}/funding")
def funding(conn: Conn, org_id: str, fiscal_year: Year):
    """Federal accounts and program activities reported for an organization's approved awards.

    Fiscal years, not calendar years. The amounts describe the same commitments as contract
    obligations from another angle, so the two must not be added."""
    found = rows(conn, """SELECT federal_account, account_title, agency, program_activity_code, program_activity_name,
          awards, obligation, account_obligated, account_resources,
          CASE WHEN account_obligated > 0 THEN round(100 * sum(obligation) OVER (PARTITION BY federal_account)
            / account_obligated, 2) END AS account_share
        FROM organization_funding WHERE org_id=%s AND fiscal_year=%s
        ORDER BY sum(obligation) OVER (PARTITION BY federal_account) DESC, federal_account, obligation DESC""",
                 (org_id, fiscal_year))
    # Only awards with an action in this fiscal year, so the counts match what the table could show.
    awards = rows(conn, """SELECT count(*) AS awards, count(r.award_id) FILTER (WHERE r.difference=0) AS traced,
          sum(r.total_obligation) FILTER (WHERE r.difference=0) AS award_obligation,
          sum(r.account_obligation) FILTER (WHERE r.difference=0) AS account_obligation
        FROM (SELECT DISTINCT award_id FROM contract_action WHERE org_id=%s
              AND action_date >= make_date(%s - 1, 10, 1) AND action_date < make_date(%s, 10, 1)) c
        LEFT JOIN award_funding_reconciliation r ON r.award_id = c.award_id AND EXISTS (
          SELECT 1 FROM funding_line l WHERE l.award_id = c.award_id AND l.org_id = %s AND l.fiscal_year = %s)""",
                  (org_id, fiscal_year, fiscal_year, org_id, fiscal_year))[0]
    # Why the other awards add nothing. Counts only: an amount that failed a check is not offered as a figure.
    awards["held"] = rows(conn, """WITH traced AS MATERIALIZED (SELECT DISTINCT award_id FROM funding_line WHERE org_id=%(org)s AND fiscal_year=%(year)s),
          x AS MATERIALIZED (SELECT * FROM funding_control_failure), s AS MATERIALIZED (SELECT * FROM award_funding_scope WHERE scope='coded_only')
        SELECT reason, count(*) AS awards FROM (
          SELECT CASE WHEN f.award_id IS NULL THEN 'not_loaded' WHEN r.award_id IS NULL THEN 'disputed' WHEN x.reason IS NOT NULL THEN x.reason
            WHEN s.award_id IS NOT NULL THEN 'coded_only' WHEN r.difference <> 0 THEN 'award_unreconciled' ELSE 'other_year' END AS reason
          FROM (SELECT DISTINCT award_id FROM contract_action WHERE org_id=%(org)s
                AND action_date >= make_date(%(year)s - 1, 10, 1) AND action_date < make_date(%(year)s, 10, 1)) c
          LEFT JOIN award_funding f USING (award_id) LEFT JOIN award_funding_reconciliation r USING (award_id)
          LEFT JOIN x USING (award_id) LEFT JOIN s USING (award_id)
          WHERE NOT EXISTS (SELECT 1 FROM traced t WHERE t.award_id = c.award_id)) h
        GROUP BY reason ORDER BY awards DESC, reason""", dict(org=org_id, year=fiscal_year))
    awards["not_refreshed"] = conn.execute("""SELECT count(*) AS n FROM organization_refresh r WHERE r.org_id=%s AND r.record_type='award_funding'
        AND r.standing='earlier_snapshot' AND EXISTS (SELECT 1 FROM funding_line l WHERE l.award_id=r.native_id AND l.org_id=r.org_id AND l.fiscal_year=%s)""",
                                            (org_id, fiscal_year)).fetchone()["n"]
    return dict(fiscal_year=fiscal_year, accounts=found, coverage=awards)


@app.get("/api/organizations/{org_id}/laws")
def laws(conn: Conn, org_id: str, fiscal_year: Year):
    """Public laws named by the fund codes on an organization's awards, and what could not be linked.

    Only reviewed links to verified enacted laws appear. `status` splits every funding line for the year,
    so its rows add up to the account funding total and unlinked money stays visible. `listing_refused_at` is set
    when the newest list of accounts under the code was refused, so the link rests on an earlier one."""
    linked = rows(conn, """SELECT law_id, law_title, enacted_on, designation, fund_code, federal_account, account_title,
          awards, obligation, text_url, locator, (SELECT r.withheld_at FROM refused_fund_code r WHERE r.fund_code=o.fund_code) AS listing_refused_at
        FROM organization_law_funding o
        WHERE org_id=%s AND fiscal_year=%s ORDER BY obligation DESC, law_id, federal_account""", (org_id, fiscal_year))
    status = rows(conn, """SELECT status, count(DISTINCT award_id) AS awards, sum(obligation) AS obligation
        FROM law_funding_line WHERE org_id=%s AND fiscal_year=%s GROUP BY status ORDER BY status""", (org_id, fiscal_year))
    return dict(fiscal_year=fiscal_year, laws=linked, status=status)


@app.get("/api/organizations/{org_id}/appropriations")
def appropriations(conn: Conn, org_id: str, fiscal_year: Year):
    """Reviewed appropriation paragraphs for the federal accounts behind an organization's awards.

    The amount is what the act provides to the account for everyone. Awards state no Treasury account, so
    no part of it is attributed to an award. `accounts` lists every account, linked or not."""
    linked = rows(conn, """SELECT a.*, y.budgetary_resources, y.obligated FROM organization_appropriation a
        LEFT JOIN treasury_account_year y ON y.treasury_account=a.treasury_account AND y.fiscal_year=a.fiscal_year
          AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence=y.evidence)
        WHERE a.org_id=%s AND a.fiscal_year=%s ORDER BY a.federal_account, a.law_id, a.provision_key""", (org_id, fiscal_year))
    found = {a["federal_account"] for a in linked}
    accounts = rows(conn, """SELECT federal_account, max(account_title) AS account_title FROM funding_line
        WHERE org_id=%s AND fiscal_year=%s GROUP BY 1 ORDER BY 1""", (org_id, fiscal_year))
    return dict(fiscal_year=fiscal_year, appropriations=linked, accounts=[dict(a, linked=a["federal_account"] in found) for a in accounts])


CHAIN_NOTICE = ("Each step is a separate record. Together they show that the records meet, not that lobbying led to a law or an award. "
                "A bill can change completely before enactment, and a report does not say which section it concerned.")


Citations = Literal["supported", "stated", "all", "doubtful"]
# How a report identifies the bill: it names the Congress, the Congress is assumed, or a loaded record speaks
# against that assumption. Doubtful matches stay out unless they are asked for.
STANDINGS = dict(supported=["stated", "assumed"], stated=["stated"], all=["stated", "assumed", "doubtful"], doubtful=["doubtful"])
CITED = """SELECT org_id, law_id, bill_id, title, enacted_on, sum(filings)::bigint AS filings, sum(filings_before)::bigint AS filings_before,
      sum(filings_same_quarter)::bigint AS filings_same_quarter, sum(filings_after)::bigint AS filings_after,
      coalesce(sum(filings) FILTER (WHERE standing='stated'), 0)::bigint AS stated_filings,
      coalesce(sum(filings) FILTER (WHERE standing<>'stated'), 0)::bigint AS inferred_filings,
      coalesce(sum(filings) FILTER (WHERE standing='doubtful'), 0)::bigint AS ambiguous_filings,
      min(first_quarter_end) AS first_quarter_end, max(last_quarter_end) AS last_quarter_end
    FROM organization_cited_law_standing WHERE org_id=%(org)s AND standing=ANY(%(standings)s) GROUP BY 1, 2, 3, 4, 5"""
# Reports citing a bill, counted by the standings asked for. `b` is organization_bill_standing.
ASKED = """(CASE WHEN 'stated'=ANY(%(standings)s) THEN b.stated ELSE 0 END + CASE WHEN 'assumed'=ANY(%(standings)s) THEN b.assumed ELSE 0 END
    + CASE WHEN 'doubtful'=ANY(%(standings)s) THEN b.doubtful ELSE 0 END)"""


@app.get("/api/organizations/{org_id}/chains")
def chains(conn: Conn, org_id: str, fiscal_year: Year, citations: Citations = "supported"):
    """Enacted laws whose bills an organization's lobbying reports cite, and money on its awards tied to the same laws.

    `bills` counts every cited bill by outcome, so the ones that lead nowhere stay visible. Laws without
    any reviewed link to money are listed too. Citations cover all loaded years; money covers one fiscal year.
    `related` holds laws made from a different bill that Congress.gov relates to a cited one. It is never
    part of `laws`, and no money is shown for it.

    `doubtful` holds the matches left out of everything else because a loaded record speaks against the
    assumed Congress. They carry no money: the link that would lead to it is in doubt."""
    if not conn.execute("SELECT 1 FROM organization WHERE id=%s", (org_id,)).fetchone():
        raise HTTPException(404, "Unknown organization")
    params = dict(org=org_id, year=fiscal_year, standings=STANDINGS[citations])
    bills = rows(conn, f"""SELECT o.outcome, count(*) AS bills FROM organization_bill o JOIN organization_bill_standing b USING (org_id, bill_id)
        WHERE org_id=%(org)s AND {ASKED}>0 GROUP BY 1 ORDER BY 1""", params)
    found = rows(conn, f"""WITH c AS MATERIALIZED ({CITED}),
          tagged AS MATERIALIZED (SELECT law_id, sum(obligation) AS obligation, count(DISTINCT award_id) AS awards
            FROM law_funding_line WHERE org_id=%(org)s AND fiscal_year=%(year)s AND status='linked' GROUP BY 1),
          enacted AS MATERIALIZED (SELECT law_id, count(DISTINCT federal_account) AS accounts
            FROM organization_appropriation WHERE org_id=%(org)s AND fiscal_year=%(year)s GROUP BY 1)
        SELECT c.*, t.obligation AS tagged_obligation, coalesce(t.awards, 0) AS tagged_awards, coalesce(a.accounts, 0) AS appropriated_accounts
        FROM c LEFT JOIN tagged t USING (law_id) LEFT JOIN enacted a USING (law_id)
        ORDER BY t.obligation DESC NULLS LAST, a.accounts DESC NULLS LAST, c.enacted_on, c.law_id""", params)
    related = rows(conn, f"""SELECT r.bill_id, r.bill_title, {ASKED} AS filings,
          {ASKED} - CASE WHEN 'stated'=ANY(%(standings)s) THEN b.stated ELSE 0 END AS inferred_filings,
          r.related_bill_id, r.law_id, r.law_title, r.enacted_on, r.text_in_law, r.relationships, p.public_url, p.retrieved_at, p.payload_sha256
        FROM related_law r JOIN organization_bill_standing b USING (org_id, bill_id) JOIN provenance p ON p.id=r.evidence
        WHERE r.org_id=%(org)s AND {ASKED}>0
        ORDER BY r.text_in_law DESC, r.bill_id, r.law_id""", params)
    apart = "doubtful" not in STANDINGS[citations]
    doubtful = dict(
        **conn.execute("""SELECT count(*) AS bills, count(*) FILTER (WHERE stated+assumed=0) AS bills_only FROM organization_bill_standing
            WHERE org_id=%s AND doubtful>0""", (org_id,)).fetchone(),
        laws=rows(conn, """SELECT law_id, bill_id, title, enacted_on, sum(filings) FILTER (WHERE standing='doubtful')::bigint AS filings,
              coalesce(sum(filings) FILTER (WHERE standing<>'doubtful'), 0)::bigint AS supported_filings
            FROM organization_cited_law_standing WHERE org_id=%(org)s GROUP BY 1, 2, 3, 4
            HAVING bool_or(standing='doubtful') ORDER BY enacted_on, law_id""", params)) if apart else dict(bills=0, bills_only=0, laws=[])
    return dict(fiscal_year=fiscal_year, citations=citations, notice=CHAIN_NOTICE, bills=bills, laws=found, related=related, doubtful=doubtful)


def chain_timeline(quarters, funding, held=()):
    """Use calendar quarters of reporting, preserving signed cents and missing observations."""
    reports = {q["quarter_start"]: q["filings"] for q in quarters}
    left_out = {q["quarter_start"]: q["lines"] for q in held}
    cents = {}
    for line in funding:
        day = line["period_end"]
        start = day.replace(day=1, month=1 + 3 * ((day.month - 1) // 3))
        cents[start] = cents.get(start, 0) + int(Decimal(line["obligation"]) * 100)
    return [dict(quarter_start=q, filings=reports.get(q, 0),
                 obligation=format(Decimal(cents[q]).scaleb(-2), ".2f") if q in cents else None, held_lines=left_out.get(q, 0))
            for q in sorted(reports.keys() | cents.keys() | left_out.keys())]


@app.get("/api/organizations/{org_id}/chains/{law_id}")
def chain(conn: Conn, org_id: str, law_id: str, limit: Annotated[int, Query(ge=1, le=200)] = 100, citations: Citations = "supported"):
    """The records behind one organization and law, across all loaded years: reports, enactment and tagged award money."""
    params = dict(org=org_id, law=law_id, standings=STANDINGS[citations], limit=limit)
    law = rows(conn, f"""SELECT c.*, p.public_url, p.retrieved_at, p.payload_sha256 FROM ({CITED}) c
        JOIN enacted_law e USING (law_id) JOIN provenance p ON p.id=e.evidence WHERE c.law_id=%(law)s""", params)
    if not law:
        raise HTTPException(404, "No approved report cites this law")
    quarters = rows(conn, """SELECT date_trunc('quarter', c.quarter_end)::date AS quarter_start, count(*) AS filings
        FROM law_citation c JOIN bill_citation_standing s ON s.filing_uuid=c.filing_id AND s.bill_id=c.bill_id
        WHERE c.org_id=%(org)s AND c.law_id=%(law)s AND s.standing=ANY(%(standings)s) GROUP BY 1 ORDER BY 1""", params)
    cited = rows(conn, """SELECT c.filing_id, c.quarter_end, c.citation, c.congress_stated, s.standing, c.timing,
          (SELECT array_agg(coalesce(a.other_bill_id, a.reason) ORDER BY coalesce(a.other_bill_id, a.reason)) FROM ambiguous_citation a
            WHERE a.filing_uuid=c.filing_id AND a.bill_id=c.bill_id) AS doubts, p.public_url, p.retrieved_at, p.payload_sha256
        FROM law_citation c JOIN bill_citation_standing s ON s.filing_uuid=c.filing_id AND s.bill_id=c.bill_id
        JOIN provenance p ON p.id=c.evidence WHERE c.org_id=%(org)s AND c.law_id=%(law)s AND s.standing=ANY(%(standings)s)
        ORDER BY c.quarter_end, c.filing_id LIMIT %(limit)s""", params)
    funding = rows(conn, """SELECT f.period_end, f.fiscal_year, f.fiscal_period, f.federal_account, f.account_title, f.fund_code, f.locator, v.evidence_url AS text_url,
          count(DISTINCT f.award_id) AS awards, sum(f.obligation) AS obligation,
          (SELECT r.withheld_at FROM refused_fund_code r WHERE r.fund_code=f.fund_code) AS listing_refused_at FROM law_funding_line f
        JOIN law_link_review v ON v.id=f.law_review_id
        WHERE f.org_id=%(org)s AND f.law_id=%(law)s AND f.status='linked' GROUP BY 1, 2, 3, 4, 5, 6, 7, 8 ORDER BY 1, 4, 6""", params)
    held = conn.execute("""SELECT quarter_start, count(*) AS lines FROM law_line_standing
        WHERE org_id=%(org)s AND law_id=%(law)s AND standing<>'linked' GROUP BY 1""", params).fetchall()
    enacted = rows(conn, """SELECT federal_account, account_title, treasury_account, heading, statute_page, amount, first_year, last_year,
          text_url, crosswalk_url, crosswalk_locator, array_agg(DISTINCT fiscal_year ORDER BY fiscal_year) AS award_years
        FROM organization_appropriation WHERE org_id=%(org)s AND law_id=%(law)s GROUP BY provision_key, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11 ORDER BY 1, 3""", params)
    left = conn.execute("""SELECT coalesce(sum(filings), 0)::bigint AS n FROM organization_cited_law_standing
        WHERE org_id=%(org)s AND law_id=%(law)s AND standing='doubtful' AND NOT 'doubtful'=ANY(%(standings)s)""", params).fetchone()["n"]
    return dict(notice=CHAIN_NOTICE, law=dict(law[0], doubtful_left_out=left), timeline=chain_timeline(quarters, funding, held), quarters=quarters, citations=cited,
                funding=funding, appropriations=enacted)


def _summary(lines):
    """Signed totals of a set of funding lines, in exact cents. No lines means no amount, not zero.

    Gross increases and reductions are given only when every line recorded them. If some did not, both are
    null and `recorded` covers the lines that did. A net amount alone never says that nothing was reversed."""
    zero = Decimal("0.00")
    known = [line for line in lines if line["reversals_known"]]
    down = sum((line["source_reductions"] for line in known), zero)
    up = sum((line["obligation"] for line in known), zero) - down
    whole = bool(lines) and len(known) == len(lines)
    return dict(lines=len(lines), awards=len({line["award_id"] for line in lines}),
                source_rows=sum(line["source_rows"] for line in known) if whole else None,
                obligation=str(sum((line["obligation"] for line in lines), zero)) if lines else None,
                increases=str(up) if whole else None, decreases=str(down) if whole else None,
                unrecorded_lines=len(lines) - len(known),
                recorded=dict(lines=len(known), increases=str(up), decreases=str(down)) if known and not whole else None)


def _reversals(line):
    """What is known about the rows inside one net line. Unknown is null, never zero."""
    known = line["reversals_known"]
    return dict(source_rows=line["source_rows"] if known else None, source_reductions=line["source_reductions"] if known else None,
                source_increases=line["obligation"] - line["source_reductions"] if known else None, reversals_known=known)


def _line_pages(conn, lines):
    """The responses each funding line was added up from, by line. An empty list means they were not kept."""
    found = {line["line_id"]: [] for line in lines}
    for r in conn.execute("""SELECT l.id AS line_id, s.positions, s.obligation, s.reductions, g.public_url, g.request, g.retrieved_at, g.payload_sha256
            FROM award_funding_line l JOIN award_funding f USING (award_id) JOIN funding_line_source s ON s.evidence=f.evidence AND s.line_no=l.line_no
            JOIN source_page g ON g.id=s.page_id WHERE l.id=ANY(%s) ORDER BY l.id, (g.request->>'page')::int, g.id""", (list(found),)):
        found[r.pop("line_id")].append(plain(dict(r, page=(r["request"] or {}).get("page"), rows=len(r["positions"]))))
    return found


@app.get("/api/organizations/{org_id}/chains/{law_id}/lines")
def chain_lines(conn: Conn, org_id: str, law_id: str, quarter: date, show: Literal["counted", "held"] = "counted",
                limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0, version: str | None = None):
    """The award funding lines behind one quarterly total, and those left out of it with the reason.

    `running` is the sum of every line up to and including that one, so the last line of the last page
    equals `total.obligation`. Send back `version` when asking for another page: if the lines changed in
    between, the answer is 409 rather than pages that do not add up. The source gives its rows no
    identifier, so `position` is a place in this list and not a lasting reference. Rows that differ only in
    amount were added into one line when captured; `source_rows` says how many, or null if not recorded.
    `line_key` does last. `pages` lists every response that gave rows to the line, with the rows' places."""
    if quarter.day != 1 or quarter.month % 3 != 1:
        raise HTTPException(422, "Give the first day of a calendar quarter")
    found = conn.execute("""SELECT s.*, l.reversals_known, l.line_key, p.revision FROM law_line_standing s JOIN award_funding_line l ON l.id=s.line_id
        JOIN provenance p ON p.id=s.evidence
        WHERE s.org_id=%s AND s.law_id=%s AND s.quarter_start=%s
        ORDER BY s.award_id, s.period_end, s.federal_account, s.fund_code, s.program_activity_code, s.program_activity_name, s.obligation, s.line_id""",
                         (org_id, law_id, quarter)).fetchall()
    if not found:
        raise HTTPException(404, "No award funding is tagged to this law in this quarter")
    seal = sha256(json.dumps([[r["revision"], r["standing"], r["law_review_id"], r["period_end"], r["federal_account"], r["fund_code"],
                               r["program_activity_code"], r["program_activity_name"], r["obligation"], r["reversals_known"], r["source_reductions"]] for r in found], default=str).encode()).hexdigest()
    if version not in (None, seal):
        raise HTTPException(409, "These lines changed since the first page. Start again")
    counted, held = [r for r in found if r["standing"] == "linked"], {}
    for r in found:
        if r["standing"] != "linked":
            held.setdefault(r["standing"], []).append(r)
    chosen = counted if show == "counted" else [r for reason in sorted(held) for r in held[reason]]
    page, running = chosen[offset:offset + limit], sum((r["obligation"] for r in chosen[:offset]), Decimal("0.00"))
    sources = {r["id"]: r for r in conn.execute("SELECT id, public_url, retrieved_at, payload_sha256 FROM provenance WHERE id=ANY(%s)", ([r["evidence"] for r in page],))}
    reviews = {r["id"]: r for r in conn.execute("SELECT id, locator, evidence_url FROM law_link_review WHERE id=ANY(%s)", ([r["law_review_id"] for r in page],))}
    lines, pages = [], _line_pages(conn, page)
    for position, r in enumerate(page, offset + 1):
        running += r["obligation"]
        review = reviews.get(r["law_review_id"]) if r["standing"] == "linked" else None
        source = sources[r["evidence"]]
        lines.append(plain(dict(
            {k: r[k] for k in ("award_id", "federal_account", "account_title", "program_activity_code", "program_activity_name", "fund_code",
                               "fiscal_year", "fiscal_period", "period_end", "standing", "obligation", "line_key")}, **_reversals(r), pages=pages[r["line_id"]],
            position=position, running=running, award_account_obligation=r["account_obligation"], locator=review and review["locator"],
            text_url=review and review["evidence_url"], public_url=source["public_url"], retrieved_at=source["retrieved_at"], payload_sha256=source["payload_sha256"])))
    return dict(quarter_start=quarter, version=seal, show=show, offset=offset, limit=limit, total=_summary(chosen), counted=_summary(counted),
                held=[dict(_summary(held[reason]), standing=reason) for reason in sorted(held)], lines=lines)


ItemKind = Literal["action", "report", "contribution", "funding", "citation"]
ItemBasis = Literal["documented", "assumed", "doubtful"]


def _item_refreshes(conn, found):
    """Attach the latest applicable refusal only to approved primary evidence.

    A window refusal describes a search period, never every action on the award.
    The underlying item can still be unchanged. Keep this outside its fact seal.
    """
    actions = [r["id"] for r in found if r["kind"] == "action"]
    awards = [r["award_id"] for r in found if r["kind"] == "funding"]
    if not actions and not awards:
        return {}
    warnings = {}
    for r in conn.execute("""
        WITH refused AS MATERIALIZED (
          SELECT org_id, record_type, native_id, withheld_at, reason
          FROM organization_refresh WHERE org_id=ANY(%s)
            AND record_type IN ('award_window','award_funding')
        ), relevant AS (
          SELECT r.*, a.transaction_id AS item_key FROM refused r
          JOIN contract_action a ON a.org_id=r.org_id AND a.transaction_id=ANY(%s)
            AND a.recipient_uei=split_part(r.native_id, ':', 1)
            AND CASE WHEN r.record_type='award_window' THEN a.action_date BETWEEN
              split_part(r.native_id, ':', 2)::date AND split_part(r.native_id, ':', 3)::date ELSE false END
          UNION ALL
          SELECT r.*, r.native_id FROM refused r WHERE record_type='award_funding' AND native_id=ANY(%s)
        )
        SELECT DISTINCT ON (org_id,record_type,item_key) * FROM relevant
        ORDER BY org_id,record_type,item_key,withheld_at DESC,native_id,reason
    """, (sorted({r["org_id"] for r in found}), actions, awards)):
        warnings[r["org_id"], r["record_type"], r["item_key"]] = {
            k: r[k] for k in ("record_type", "withheld_at", "reason")}
    return warnings


def _supports(conn, found):
    """The records each item rests on besides its own, by reference, with any refused refresh of each.

    `evidence` can be missing: a fund code whose account list was never accepted supports nothing, and says so."""
    lines = {(r["line_id"], r["org_id"]): r for r in found if r["kind"] == "funding"}
    cited = {r["id"] for r in found if r["kind"] == "citation"}
    given = {r["id"] for r in found if r["kind"] == "contribution"}
    rested = []
    if lines:
        rested += [((r["org_id"], "funding", lines[r["line_id"], r["org_id"]]["id"]), r) for r in conn.execute(
            "SELECT * FROM funding_support WHERE line_id=ANY(%s)", ([k[0] for k in lines],)) if (r["line_id"], r["org_id"]) in lines]
    if cited:
        by = conn.execute("SELECT * FROM citation_support WHERE filing_uuid=ANY(%s)", ([k.rsplit(":", 1)[0] for k in cited],)).fetchall()
        rested += [((i["org_id"], "citation", i["id"]), r) for i in found if i["kind"] == "citation" for r in by if f"{r['filing_uuid']}:{r['bill_id']}" == i["id"]]
    if given:
        by = conn.execute("SELECT * FROM contribution_support WHERE transaction_id=ANY(%s)", (list(given),)).fetchall()
        rested += [((i["org_id"], "contribution", i["id"]), r) for i in found if i["kind"] == "contribution" for r in by if r["transaction_id"] == i["id"]]
    sources = {r["id"]: r for r in conn.execute("SELECT id, source, public_url, request, retrieved_at, payload_sha256 FROM provenance WHERE id=ANY(%s)",
                                                ([r["evidence"] for _, r in rested],))}
    refused = {(r["record_type"], r["native_id"]): r for r in conn.execute(
        "SELECT record_type, native_id, withheld_at, reason, standing FROM refresh_standing WHERE native_id=ANY(%s)", ([r["native_id"] for _, r in rested],))}
    result = {}
    for key, r in sorted(rested, key=lambda k: (k[0], k[1]["role"], k[1]["native_id"])):
        source, no = sources.get(r["evidence"]), refused.get((r["record_type"], r["native_id"]))
        result.setdefault(key, []).append(dict(
            role=r["role"], record_type=r["record_type"], native_id=r["native_id"], source=source and {k: v for k, v in source.items() if k != "id"},
            refresh=no and {k: no[k] for k in ("withheld_at", "reason", "standing")}))
    return result


def _items(conn, found):
    """Evidence items in one shape, each with a seal over its facts.

    The seal leaves out when and in which response a fact was read, so it changes only if the fact does.
    A saved case compares seals to learn that evidence changed. `refresh` is a refused update of the item's own
    record, so its amount may be out of date. `supports` holds the other records it rests on, each with its own."""
    funding = [r for r in found if r["kind"] == "funding"]
    warnings, supports = _item_refreshes(conn, found), _supports(conn, found)
    pages = _line_pages(conn, funding)
    lines = {r["line_id"]: r for r in conn.execute("""SELECT f.id AS line_id, f.status, f.locator, f.text_url, f.fund_code, l.obligation, l.source_rows,
        l.source_reductions, l.reversals_known FROM law_funding_line f JOIN award_funding_line l ON l.id=f.id WHERE f.id=ANY(%s)""", ([r["line_id"] for r in funding],))}
    sources = {r["id"]: r for r in conn.execute("SELECT id, source, native_id, public_url, request, retrieved_at, payload_sha256 FROM provenance WHERE id=ANY(%s)",
                                                ([r["evidence"] for r in found],))}
    laws = {r["law_id"]: r for r in conn.execute("SELECT law_id, title, enacted_on FROM enacted_law WHERE law_id=ANY(%s)", ([r["law_id"] for r in found if r["law_id"]],))}
    doubts = {}
    for r in conn.execute("SELECT DISTINCT filing_uuid||':'||bill_id AS id, coalesce(other_bill_id, reason) AS doubt FROM ambiguous_citation WHERE filing_uuid=ANY(%s) ORDER BY 1, 2",
                          ([r["id"].rsplit(":", 1)[0] for r in found if r["basis"] == "doubtful"],)):
        doubts.setdefault(r["id"], []).append(r["doubt"])
    result = []
    for r in found:
        law, source, line = laws.get(r["law_id"]), sources[r["evidence"]], lines.get(r["line_id"])
        facts = plain({k: r[k] for k in ("org_id", "kind", "id", "on_date", "basis", "amount", "measure", "title", "detail", "award_id", "federal_account", "bill_id", "law_id")})
        facts.update(law_title=law and law["title"], enacted_on=law and law["enacted_on"], doubts=doubts.get(r["id"], []),
                     law_status=line and line["status"], fund_code=line and line["fund_code"], locator=line and line["locator"], text_url=line and line["text_url"],
                     reversals=plain(_reversals(line)) if line else None)
        seal = sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()
        warning = None
        if r["kind"] == "action":
            warning = warnings.get((r["org_id"], "award_window", r["id"]))
        elif r["kind"] == "funding":
            warning = warnings.get((r["org_id"], "award_funding", r["award_id"]))
        result.append(dict(facts, refresh=warning, ref="|".join((r["org_id"], r["kind"], r["id"])), seal=seal,
                           supports=supports.get((r["org_id"], r["kind"], r["id"]), []),
                           source={k: v for k, v in source.items() if k != "id"}, pages=pages.get(r["line_id"], [])))
    return result


@app.get("/api/organizations/{org_id}/items")
def items(conn: Conn, org_id: str, kind: Annotated[list[ItemKind] | None, Query()] = None, basis: Annotated[list[ItemBasis] | None, Query()] = None,
          since: date | None = None, until: date | None = None, smallest: Decimal | None = None, largest: Decimal | None = None,
          text: Annotated[str, Query(max_length=100)] = "", limit: Annotated[int, Query(ge=1, le=100)] = 25, offset: Annotated[int, Query(ge=0)] = 0):
    """Approved evidence about one organization, filtered. `smallest` and `largest` compare signed amounts and drop items without one.

    Doubtful bill matches appear only when `basis` asks for them. `doubtful` counts those that fit the other filters."""
    if not conn.execute("SELECT 1 FROM organization WHERE id=%s", (org_id,)).fetchone():
        raise HTTPException(404, "Unknown organization")
    like = "%" + text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    params = dict(org=org_id, kinds=kind, since=since, until=until, low=smallest, high=largest, like=like, basis=basis or ["documented", "assumed"], limit=limit, offset=offset)
    found = conn.execute("""WITH i AS MATERIALIZED (SELECT * FROM evidence_item WHERE org_id=%(org)s AND (%(kinds)s::text[] IS NULL OR kind=ANY(%(kinds)s))
          AND (%(since)s::date IS NULL OR on_date>=%(since)s) AND (%(until)s::date IS NULL OR on_date<=%(until)s)
          AND (%(low)s::numeric IS NULL OR amount>=%(low)s) AND (%(high)s::numeric IS NULL OR amount<=%(high)s)
          AND concat_ws(' ', id, title, detail, federal_account, bill_id, law_id) ILIKE %(like)s),
        page AS (SELECT * FROM i WHERE basis=ANY(%(basis)s) ORDER BY on_date DESC, kind, id LIMIT %(limit)s OFFSET %(offset)s)
        SELECT page.*, n.total, n.doubtful FROM (SELECT count(*) FILTER (WHERE basis=ANY(%(basis)s)) AS total, count(*) FILTER (WHERE basis='doubtful') AS doubtful FROM i) n
        LEFT JOIN page ON true ORDER BY page.on_date DESC, page.kind, page.id""", params).fetchall()
    return dict(total=found[0]["total"], doubtful=found[0]["doubtful"], offset=offset, limit=limit, items=_items(conn, [r for r in found if r["id"]]))


@app.get("/api/items")
def items_again(conn: Conn, ref: Annotated[list[Annotated[str, Query(max_length=400)]], Query(min_length=1, max_length=50)]):
    """The present state of saved evidence. An item that is gone from the approved records comes back as unavailable,
    which can mean a withdrawn record, a revoked approval, a dispute or a new identity. The API does not say which."""
    wanted = [tuple(r.split("|", 2)) for r in ref]
    if any(len(w) != 3 for w in wanted):
        raise HTTPException(422, "Give references as organization|kind|id")
    found = conn.execute("""SELECT * FROM evidence_item WHERE org_id=ANY(%(o)s) AND kind=ANY(%(k)s) AND id=ANY(%(i)s)""",
                         dict(o=[w[0] for w in wanted], k=[w[1] for w in wanted], i=[w[2] for w in wanted])).fetchall()
    now = {i["ref"]: i for i in _items(conn, [r for r in found if (r["org_id"], r["kind"], r["id"]) in set(wanted)])}
    return dict(dataset=db.dataset_kind(conn), checked_at=conn.execute("SELECT now() AS now").fetchone()["now"],
                items=[dict(ref=r, available=r in now, item=now.get(r)) for r in dict.fromkeys(ref)])


@app.get("/api/coverage")
def coverage_batch(conn: Conn, sector: Sector | None = None):
    """Return the ledger's coverage for all pilot years in one read snapshot."""
    return rows(conn, """SELECT c.* FROM organization_coverage c
        JOIN organization o ON o.id=c.org_id
        WHERE %s::text IS NULL OR o.sector=%s
        ORDER BY c.org_id, c.year""", (sector, sector))


@app.get("/api/organizations/{org_id}/coverage")
def coverage(conn: Conn, org_id: str):
    """How much of each approved mapping was captured. Uncaptured days can raise or lower a total."""
    result = rows(conn, "SELECT * FROM organization_coverage WHERE org_id=%s ORDER BY year", (org_id,))
    if not result:
        raise HTTPException(404, "Unknown organization")
    return result


REFRESH_NOTICE = ("The source answered, but its answer failed a completeness check, so it was not loaded. Where an earlier reading exists it is still shown, "
                  "and may be out of date. No amount from the refused answer is given.")


@app.get("/api/organizations/{org_id}/refreshes")
def refreshes(conn: Conn, org_id: str):
    """Records behind an organization whose newest reading was refused, with the age of the reading still in use."""
    if not conn.execute("SELECT 1 FROM organization WHERE id=%s", (org_id,)).fetchone():
        raise HTTPException(404, "Unknown organization")
    return dict(notice=REFRESH_NOTICE, refreshes=rows(conn, """SELECT r.record_type, r.native_id, r.reason, r.standing, r.withheld_at, r.last_valid_at, r.attempts,
          p.public_url, p.request, p.retrieved_at, p.payload_sha256 FROM organization_refresh r JOIN source_page p ON p.id=r.page_id
        WHERE r.org_id=%s ORDER BY r.standing, r.record_type, r.native_id""", (org_id,)))


FAMILY_NOTICE = ("Search membership can change from year to year. It does not establish ownership or the parent on any action. "
                 "Amounts appear only for recipients approved for this organization for the full year.")


@app.get("/api/organizations/{org_id}/recipients")
def recipients(conn: Conn, org_id: str, year: Year):
    """Approved contract recipients, checked against the yearly total the source states, and related search results.

    `families` has one entry per full-year approved search identifier. Entries can overlap. Never add them together."""
    if not conn.execute("SELECT 1 FROM organization WHERE id=%s", (org_id,)).fetchone():
        raise HTTPException(404, "Unknown organization")
    params = dict(org=org_id, year=year)
    checked = rows(conn, """SELECT c.uei, coalesce(e.name, c.uei) AS name,
          (SELECT array_agg(DISTINCT m.relation ORDER BY m.relation) FROM approved_mapping m WHERE m.org_id=c.org_id AND m.scheme='uei' AND m.identifier=c.uei
            AND m.period && daterange(make_date(c.year, 1, 1), make_date(c.year + 1, 1, 1))) AS relations,
          c.status, c.actions, c.loaded, c.stated, CASE WHEN c.status IN ('matches','differs') THEN c.loaded - c.stated END AS difference, c.days, c.days_covered,
          (SELECT r.withheld_at FROM organization_refresh r WHERE r.org_id=c.org_id AND r.record_type='recipient_family' AND r.native_id=c.uei||':'||c.year) AS refresh_withheld_at,
          p.public_url, p.request, p.retrieved_at, p.payload_sha256
        FROM recipient_year_check c LEFT JOIN source_entity e ON e.scheme='uei' AND e.identifier=c.uei LEFT JOIN provenance p ON p.id=c.evidence
        WHERE c.org_id=%(org)s AND c.year=%(year)s ORDER BY c.loaded DESC, c.uei""", params)
    standings = rows(conn, """SELECT searched_uei, standing, count(*) AS recipients, CASE WHEN standing='counted' THEN sum(obligation) END AS obligation FROM family_standing
        WHERE org_id=%(org)s AND year=%(year)s GROUP BY 1, 2 ORDER BY 1, 2""", params)
    found = rows(conn, """SELECT f.searched_uei, coalesce(e.name, f.searched_uei) AS name, f.unidentified <> 0 AS has_unidentified, f.source_rows,
          (SELECT count(*) FROM recipient_family_member m WHERE m.family_id=f.family_id) AS members,
          p.public_url, p.request, p.retrieved_at, p.payload_sha256
        FROM recipient_family f JOIN provenance p ON p.id=f.evidence LEFT JOIN source_entity e ON e.scheme='uei' AND e.identifier=f.searched_uei
        WHERE f.year=%(year)s AND NOT EXISTS (SELECT 1 FROM contested_record x WHERE x.evidence=f.evidence)
          AND EXISTS (SELECT 1 FROM approved_mapping a WHERE a.scheme='uei' AND a.identifier=f.searched_uei AND a.org_id=%(org)s
            GROUP BY a.identifier HAVING range_agg(a.period) @> daterange(make_date(f.year, 1, 1), make_date(f.year + 1, 1, 1)))
        ORDER BY f.searched_uei""", params)
    return dict(year=year, notice=FAMILY_NOTICE, recipients=checked, families=[
        dict(f, standings=[{k: v for k, v in s.items() if k != "searched_uei"} for s in standings if s["searched_uei"] == f["searched_uei"]]) for f in found])


# Undated relationships (bill referrals) always apply; mappings apply when their period meets the year.
IN_YEAR = """(on_date IS NULL OR extract(year FROM on_date)=%(year)s)
    AND (period IS NULL OR period && daterange(make_date(%(year)s,1,1), make_date(%(year)s+1,1,1)))"""


# Reports whose assumed bill a loaded record speaks against, by the evidence and bill of their graph edge.
DOUBT = "SELECT f.evidence, a.bill_id FROM ambiguous_citation a JOIN lda_filing f USING (filing_uuid) GROUP BY 1, 2"

KNOWN = ("SELECT 1 FROM graph_record WHERE src_type=%s AND src_id=%s LIMIT 1",
         "SELECT 1 FROM graph_record WHERE dst_type=%s AND dst_id=%s LIMIT 1")


@app.get("/api/graph")
def graph(conn: Conn, type: NodeType, id: str, year: Year = 2025,
          depth: Annotated[int, Query(ge=1, le=3)] = 1, limit: Annotated[int, Query(ge=10, le=300)] = 120, doubtful: bool = False):
    """Relationships within `depth` steps of a node, aggregated from individual records.

    Doubtful bill matches are left out and counted in `doubtful_left_out`, unless `doubtful` is set."""
    start = (type, id)
    if not any(conn.execute(query, (type, id)).fetchone() for query in KNOWN) and not (type == "organization" and conn.execute(
            "SELECT 1 FROM organization WHERE id=%s", (id,)).fetchone()):
        raise HTTPException(404, "No approved records for this node")
    seen, frontier, edges, truncated, left_out = {start: 0}, [start], {}, False, set()
    for step in range(1, depth + 1):
        if not frontier:
            break
        # Looked up from each end apart: one OR over both ends would make the database build every relationship.
        found = rows(conn, f"""WITH near AS MATERIALIZED (
              SELECT * FROM graph_record WHERE src_type=ANY(%(types)s) AND src_id=ANY(%(ids)s)
              UNION ALL SELECT * FROM graph_record WHERE dst_type=ANY(%(types)s) AND dst_id=ANY(%(ids)s)
                AND NOT (src_type=ANY(%(types)s) AND src_id=ANY(%(ids)s))),
            f AS (SELECT * FROM unnest(%(types)s::text[], %(ids)s::text[]) AS f(type, id)),
            doubt AS MATERIALIZED ({DOUBT})
            SELECT src_type, src_id, dst_type, dst_id, kind,
              CASE WHEN bool_or(basis='inferred') FILTER (WHERE shown) THEN 'inferred' ELSE min(basis) END AS basis,
              count(*) FILTER (WHERE shown) AS records, count(*) FILTER (WHERE shown AND basis='inferred') AS inferred_records,
              count(*) FILTER (WHERE doubtful) AS doubtful_records, sum(amount) AS amount, max(measure) AS measure
            FROM (SELECT n.*, d.evidence IS NOT NULL AS doubtful, d.evidence IS NULL OR %(doubtful)s AS shown FROM near n
              LEFT JOIN doubt d ON n.kind='cited_bill' AND d.evidence=n.evidence AND d.bill_id=n.dst_id) g
            WHERE ((src_type, src_id) IN (SELECT type, id FROM f) OR (dst_type, dst_id) IN (SELECT type, id FROM f)) AND {IN_YEAR}
            GROUP BY 1, 2, 3, 4, 5 ORDER BY sum(amount) DESC NULLS LAST, 1, 2, 3, 4, 5""",
                     dict(types=[n[0] for n in frontier], ids=[n[1] for n in frontier], year=year, doubtful=doubtful))
        frontier = []
        for edge in found:
            if edge["doubtful_records"] and not doubtful:
                left_out.add(tuple(edge[c] for c in COLUMNS))
            if not edge["records"]:
                continue
            ends = [(edge["src_type"], edge["src_id"]), (edge["dst_type"], edge["dst_id"])]
            new = [n for n in ends if n not in seen]
            if len(seen) + len(new) > limit:
                truncated = True
                continue
            for node in new:
                seen[node] = step
                frontier.append(node)
            edges[tuple(edge[c] for c in COLUMNS)] = edge
    labels = {(r["type"], r["id"]): r["label"] for r in conn.execute(
        """SELECT n.* FROM graph_node n JOIN unnest(%s::text[], %s::text[]) AS f(type, id) USING (type, id)""",
        ([n[0] for n in seen], [n[1] for n in seen]))}
    return dict(year=year, start=dict(type=type, id=id), truncated=truncated, doubtful_left_out=len(left_out), edges=list(edges.values()),
                nodes=[dict(type=t, id=i, depth=d, label=labels.get((t, i)) or i) for (t, i), d in seen.items()])


@app.get("/api/evidence")
def evidence(conn: Conn, src_type: NodeType, src_id: str, dst_type: NodeType, dst_id: str, kind: str, year: Year,
             limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0, doubtful: bool = False):
    """Every source record or review behind one relationship. Doubtful bill matches appear only if `doubtful` is set."""
    result = rows(conn, f"""WITH d AS MATERIALIZED ({DOUBT}) SELECT g.basis, d.evidence IS NOT NULL AS doubtful, g.on_date, g.amount, g.measure, g.rationale, count(*) OVER () AS total_records,
          p.source, p.record_type, p.native_id, p.revision, p.payload_sha256, p.retrieved_at,
          coalesce(p.public_url, r.evidence_url) AS public_url, CASE WHEN r.id IS NOT NULL THEN 'a reviewer' END AS reviewer, coalesce(r.decided_at, v.decided_at, w.decided_at) AS decided_at,
          coalesce(v.locator, w.crosswalk_locator) AS locator, coalesce(v.evidence_url, w.crosswalk_url) AS text_url,
          CASE WHEN coalesce(v.id, w.id) IS NOT NULL THEN (
            SELECT jsonb_agg(jsonb_build_object('record_type', s.record_type, 'native_id', s.native_id,
                'source', s.source, 'revision', s.revision, 'retrieved_at', s.retrieved_at,
                'payload_sha256', s.payload_sha256, 'public_url', s.public_url, 'refused_at',
                CASE WHEN s.record_type='fund_code_listing' THEN (SELECT f.withheld_at FROM refused_fund_code f WHERE f.fund_code=s.native_id) END) ORDER BY s.record_type)
            FROM provenance s WHERE s.id IN (v.code_evidence, v.law_evidence, v.listing_evidence,
              w.text_evidence, w.account_evidence, w.law_evidence)
          ) END AS support
        FROM graph_record g LEFT JOIN provenance p ON p.id=g.evidence
        LEFT JOIN d ON g.kind='cited_bill' AND d.evidence=g.evidence AND d.bill_id=g.dst_id
        LEFT JOIN mapping_review r ON r.id=g.review_id
        LEFT JOIN law_link_review v ON v.id=g.law_review_id
        LEFT JOIN appropriation_review w ON w.id=g.appropriation_review_id
        WHERE (src_type, src_id, dst_type, dst_id, kind)=(%(st)s, %(si)s, %(dt)s, %(di)s, %(k)s) AND {IN_YEAR} AND (d.evidence IS NULL OR %(doubtful)s)
        ORDER BY on_date, p.native_id LIMIT %(limit)s OFFSET %(offset)s""",
                  dict(st=src_type, si=src_id, dt=dst_type, di=dst_id, k=kind, year=year, limit=limit, offset=offset, doubtful=doubtful))
    if not result:
        raise HTTPException(404, "No approved evidence for this relationship")
    # Whose evidence each record is. Following an agency or a bill shows records of other organizations too.
    owners = {}
    for r in rows(conn, """SELECT 'award_action' AS record_type, transaction_id AS native_id, org_id FROM contract_action WHERE transaction_id=ANY(%(ids)s)
          UNION SELECT 'lda_filing', filing_id, org_id FROM lobbying WHERE filing_id=ANY(%(ids)s)
          UNION SELECT 'fec_disbursement', g.transaction_id, a.org_id FROM pac_giving g JOIN affiliation a ON a.pac_id=g.pac_id AND g.paid_on>=a.valid_from
            AND (a.valid_to IS NULL OR g.paid_on<=a.valid_to) WHERE g.transaction_id=ANY(%(ids)s) ORDER BY 3""", dict(ids=[r["native_id"] for r in result])):
        owners.setdefault((r["record_type"], r["native_id"]), []).append(r["org_id"])
    return [dict(r, organizations=owners.get((r["record_type"], r["native_id"]), [])) for r in result]


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(ROOT / "index.html")


@app.get("/{name}", include_in_schema=False)
def asset(name: Literal["app.js", "style.css"]):
    return FileResponse(ROOT / name)
