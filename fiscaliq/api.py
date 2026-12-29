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


app = FastAPI(title="FiscalIQ", version="0.6.0", lifespan=lifespan,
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
    return dict(fiscal_year=fiscal_year, accounts=found, coverage=awards)


@app.get("/api/organizations/{org_id}/laws")
def laws(conn: Conn, org_id: str, fiscal_year: Year):
    """Public laws named by the fund codes on an organization's awards, and what could not be linked.

    Only reviewed links to verified enacted laws appear. `status` splits every funding line for the year,
    so its rows add up to the account funding total and unlinked money stays visible."""
    linked = rows(conn, """SELECT law_id, law_title, enacted_on, designation, fund_code, federal_account, account_title,
          awards, obligation, text_url, locator FROM organization_law_funding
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


Citations = Literal["all", "stated"]
# `stated` keeps only reports that name the Congress next to the bill number.
CITED = """SELECT org_id, law_id, bill_id, title, enacted_on, sum(filings)::bigint AS filings, sum(filings_before)::bigint AS filings_before,
      sum(filings_same_quarter)::bigint AS filings_same_quarter, sum(filings_after)::bigint AS filings_after,
      coalesce(sum(filings) FILTER (WHERE NOT congress_stated), 0)::bigint AS inferred_filings, sum(ambiguous_filings)::bigint AS ambiguous_filings,
      min(first_quarter_end) AS first_quarter_end, max(last_quarter_end) AS last_quarter_end
    FROM organization_cited_law_basis WHERE org_id=%(org)s AND (congress_stated OR %(assumed)s) GROUP BY 1, 2, 3, 4, 5"""


@app.get("/api/organizations/{org_id}/chains")
def chains(conn: Conn, org_id: str, fiscal_year: Year, citations: Citations = "all"):
    """Enacted laws whose bills an organization's lobbying reports cite, and money on its awards tied to the same laws.

    `bills` counts every cited bill by outcome, so the ones that lead nowhere stay visible. Laws without
    any reviewed link to money are listed too. Citations cover all loaded years; money covers one fiscal year.
    `related` holds laws made from a different bill that Congress.gov relates to a cited one. It is never
    part of `laws`, and no money is shown for it."""
    if not conn.execute("SELECT 1 FROM organization WHERE id=%s", (org_id,)).fetchone():
        raise HTTPException(404, "Unknown organization")
    params = dict(org=org_id, year=fiscal_year, assumed=citations == "all")
    bills = rows(conn, """SELECT outcome, count(*) AS bills FROM organization_bill
        WHERE org_id=%(org)s AND (filings > inferred_filings OR %(assumed)s) GROUP BY 1 ORDER BY 1""", params)
    found = rows(conn, f"""WITH c AS MATERIALIZED ({CITED}),
          tagged AS MATERIALIZED (SELECT law_id, sum(obligation) AS obligation, count(DISTINCT award_id) AS awards
            FROM law_funding_line WHERE org_id=%(org)s AND fiscal_year=%(year)s AND status='linked' GROUP BY 1),
          enacted AS MATERIALIZED (SELECT law_id, count(DISTINCT federal_account) AS accounts
            FROM organization_appropriation WHERE org_id=%(org)s AND fiscal_year=%(year)s GROUP BY 1)
        SELECT c.*, t.obligation AS tagged_obligation, coalesce(t.awards, 0) AS tagged_awards, coalesce(a.accounts, 0) AS appropriated_accounts
        FROM c LEFT JOIN tagged t USING (law_id) LEFT JOIN enacted a USING (law_id)
        ORDER BY t.obligation DESC NULLS LAST, a.accounts DESC NULLS LAST, c.enacted_on, c.law_id""", params)
    related = rows(conn, """SELECT r.bill_id, r.bill_title, CASE WHEN %(assumed)s THEN r.filings ELSE r.filings - r.inferred_filings END AS filings,
          CASE WHEN %(assumed)s THEN r.inferred_filings ELSE 0 END AS inferred_filings,
          r.related_bill_id, r.law_id, r.law_title, r.enacted_on, r.text_in_law, r.relationships, p.public_url, p.retrieved_at, p.payload_sha256
        FROM related_law r JOIN provenance p ON p.id=r.evidence WHERE r.org_id=%(org)s AND (r.filings > r.inferred_filings OR %(assumed)s)
        ORDER BY r.text_in_law DESC, r.bill_id, r.law_id""", params)
    return dict(fiscal_year=fiscal_year, citations=citations, notice=CHAIN_NOTICE, bills=bills, laws=found, related=related)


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
def chain(conn: Conn, org_id: str, law_id: str, limit: Annotated[int, Query(ge=1, le=200)] = 100, citations: Citations = "all"):
    """The records behind one organization and law, across all loaded years: reports, enactment and tagged award money."""
    params = dict(org=org_id, law=law_id, assumed=citations == "all", limit=limit)
    law = rows(conn, f"""SELECT c.*, p.public_url, p.retrieved_at, p.payload_sha256 FROM ({CITED}) c
        JOIN enacted_law e USING (law_id) JOIN provenance p ON p.id=e.evidence WHERE c.law_id=%(law)s""", params)
    if not law:
        raise HTTPException(404, "No approved report cites this law")
    quarters = rows(conn, """SELECT date_trunc('quarter', quarter_end)::date AS quarter_start, count(*) AS filings FROM law_citation
        WHERE org_id=%(org)s AND law_id=%(law)s AND (congress_stated OR %(assumed)s) GROUP BY 1 ORDER BY 1""", params)
    cited = rows(conn, """SELECT c.filing_id, c.quarter_end, c.citation, c.congress_stated, c.timing,
          (SELECT array_agg(coalesce(a.other_bill_id, a.reason) ORDER BY coalesce(a.other_bill_id, a.reason)) FROM ambiguous_citation a
            WHERE a.filing_uuid=c.filing_id AND a.bill_id=c.bill_id) AS doubts, p.public_url, p.retrieved_at, p.payload_sha256
        FROM law_citation c JOIN provenance p ON p.id=c.evidence WHERE c.org_id=%(org)s AND c.law_id=%(law)s AND (c.congress_stated OR %(assumed)s)
        ORDER BY c.quarter_end, c.filing_id LIMIT %(limit)s""", params)
    funding = rows(conn, """SELECT f.period_end, f.fiscal_year, f.fiscal_period, f.federal_account, f.account_title, f.fund_code, f.locator, v.evidence_url AS text_url,
          count(DISTINCT f.award_id) AS awards, sum(f.obligation) AS obligation FROM law_funding_line f
        JOIN law_link_review v ON v.id=f.law_review_id
        WHERE f.org_id=%(org)s AND f.law_id=%(law)s AND f.status='linked' GROUP BY 1, 2, 3, 4, 5, 6, 7, 8 ORDER BY 1, 4, 6""", params)
    held = conn.execute("""SELECT quarter_start, count(*) AS lines FROM law_line_standing
        WHERE org_id=%(org)s AND law_id=%(law)s AND standing<>'linked' GROUP BY 1""", params).fetchall()
    enacted = rows(conn, """SELECT federal_account, account_title, treasury_account, heading, statute_page, amount, first_year, last_year,
          text_url, crosswalk_url, crosswalk_locator, array_agg(DISTINCT fiscal_year ORDER BY fiscal_year) AS award_years
        FROM organization_appropriation WHERE org_id=%(org)s AND law_id=%(law)s GROUP BY provision_key, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11 ORDER BY 1, 3""", params)
    return dict(notice=CHAIN_NOTICE, law=law[0], timeline=chain_timeline(quarters, funding, held), quarters=quarters, citations=cited,
                funding=funding, appropriations=enacted)


def _summary(lines):
    """Signed totals of a set of funding lines, in exact cents. No lines means no amount, not zero."""
    zero, counts = Decimal("0.00"), [line["source_rows"] for line in lines]
    total = sum((line["obligation"] for line in lines), zero)
    # One unknown split makes both gross amounts unknown, even when the net is zero.
    reductions = [line["source_reductions"] for line in lines]
    down = sum(reductions, zero) if reductions and None not in reductions else None
    return dict(lines=len(lines), awards=len({line["award_id"] for line in lines}), source_rows=None if None in counts else sum(counts),
                obligation=str(total) if lines else None, increases=str(total - down) if down is not None else None,
                decreases=str(down) if down is not None else None)


@app.get("/api/organizations/{org_id}/chains/{law_id}/lines")
def chain_lines(conn: Conn, org_id: str, law_id: str, quarter: date, show: Literal["counted", "held"] = "counted",
                limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0, version: str | None = None):
    """The award funding lines behind one quarterly total, and those left out of it with the reason.

    `running` is the sum of every line up to and including that one, so the last line of the last page
    equals `total.obligation`. Send back `version` when asking for another page: if the lines changed in
    between, the answer is 409 rather than pages that do not add up. The source gives its rows no
    identifier, so `position` is a place in this list and not a lasting reference. Rows that differ only in
    amount were added into one line when captured; `source_rows` says how many, or null if not recorded."""
    if quarter.day != 1 or quarter.month % 3 != 1:
        raise HTTPException(422, "Give the first day of a calendar quarter")
    found = conn.execute("""SELECT s.*, p.revision FROM law_line_standing s JOIN provenance p ON p.id=s.evidence
        WHERE s.org_id=%s AND s.law_id=%s AND s.quarter_start=%s
        ORDER BY s.award_id, s.period_end, s.federal_account, s.fund_code, s.program_activity_code, s.program_activity_name, s.obligation, s.line_id""",
                         (org_id, law_id, quarter)).fetchall()
    if not found:
        raise HTTPException(404, "No award funding is tagged to this law in this quarter")
    seal = sha256(json.dumps([[r["revision"], r["standing"], r["law_review_id"], r["period_end"], r["federal_account"], r["fund_code"],
                               r["program_activity_code"], r["program_activity_name"], r["obligation"]] for r in found], default=str).encode()).hexdigest()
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
    lines = []
    for position, r in enumerate(page, offset + 1):
        running += r["obligation"]
        review = reviews.get(r["law_review_id"]) if r["standing"] == "linked" else None
        source = sources[r["evidence"]]
        lines.append(plain(dict(
            {k: r[k] for k in ("award_id", "federal_account", "account_title", "program_activity_code", "program_activity_name", "fund_code",
                               "fiscal_year", "fiscal_period", "period_end", "standing", "obligation", "source_rows", "source_reductions")},
            position=position, running=running, award_account_obligation=r["account_obligation"], locator=review and review["locator"],
            text_url=review and review["evidence_url"], public_url=source["public_url"], retrieved_at=source["retrieved_at"], payload_sha256=source["payload_sha256"])))
    return dict(quarter_start=quarter, version=seal, show=show, offset=offset, limit=limit, total=_summary(chosen), counted=_summary(counted),
                held=[dict(_summary(held[reason]), standing=reason) for reason in sorted(held)], lines=lines)


@app.get("/api/organizations/{org_id}/coverage")
def coverage(conn: Conn, org_id: str):
    """How much of each approved mapping was captured. Uncaptured days can raise or lower a total."""
    result = rows(conn, "SELECT * FROM organization_coverage WHERE org_id=%s ORDER BY year", (org_id,))
    if not result:
        raise HTTPException(404, "Unknown organization")
    return result


# Undated relationships (bill referrals) always apply; mappings apply when their period meets the year.
IN_YEAR = """(on_date IS NULL OR extract(year FROM on_date)=%(year)s)
    AND (period IS NULL OR period && daterange(make_date(%(year)s,1,1), make_date(%(year)s+1,1,1)))"""


KNOWN = ("SELECT 1 FROM graph_record WHERE src_type=%s AND src_id=%s LIMIT 1",
         "SELECT 1 FROM graph_record WHERE dst_type=%s AND dst_id=%s LIMIT 1")


@app.get("/api/graph")
def graph(conn: Conn, type: NodeType, id: str, year: Year = 2025,
          depth: Annotated[int, Query(ge=1, le=3)] = 1, limit: Annotated[int, Query(ge=10, le=300)] = 120):
    """Relationships within `depth` steps of a node, aggregated from individual records."""
    start = (type, id)
    if not any(conn.execute(query, (type, id)).fetchone() for query in KNOWN) and not (type == "organization" and conn.execute(
            "SELECT 1 FROM organization WHERE id=%s", (id,)).fetchone()):
        raise HTTPException(404, "No approved records for this node")
    seen, frontier, edges, truncated = {start: 0}, [start], {}, False
    for step in range(1, depth + 1):
        if not frontier:
            break
        # Looked up from each end apart: one OR over both ends would make the database build every relationship.
        found = rows(conn, f"""WITH near AS MATERIALIZED (
              SELECT * FROM graph_record WHERE src_type=ANY(%(types)s) AND src_id=ANY(%(ids)s)
              UNION ALL SELECT * FROM graph_record WHERE dst_type=ANY(%(types)s) AND dst_id=ANY(%(ids)s)
                AND NOT (src_type=ANY(%(types)s) AND src_id=ANY(%(ids)s))),
            f AS (SELECT * FROM unnest(%(types)s::text[], %(ids)s::text[]) AS f(type, id))
            SELECT src_type, src_id, dst_type, dst_id, kind,
              CASE WHEN bool_or(basis='inferred') THEN 'inferred' ELSE min(basis) END AS basis,
              count(*) AS records,
              count(*) FILTER (WHERE basis='inferred') AS inferred_records, sum(amount) AS amount, max(measure) AS measure
            FROM near WHERE ((src_type, src_id) IN (SELECT type, id FROM f)
              OR (dst_type, dst_id) IN (SELECT type, id FROM f)) AND {IN_YEAR}
            GROUP BY 1, 2, 3, 4, 5 ORDER BY sum(amount) DESC NULLS LAST, 1, 2, 3, 4, 5""",
                     dict(types=[n[0] for n in frontier], ids=[n[1] for n in frontier], year=year))
        frontier = []
        for edge in found:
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
    return dict(year=year, start=dict(type=type, id=id), truncated=truncated, edges=list(edges.values()),
                nodes=[dict(type=t, id=i, depth=d, label=labels.get((t, i)) or i) for (t, i), d in seen.items()])


@app.get("/api/evidence")
def evidence(conn: Conn, src_type: NodeType, src_id: str, dst_type: NodeType, dst_id: str, kind: str, year: Year,
             limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0):
    """Every source record or review behind one relationship."""
    result = rows(conn, f"""SELECT g.basis, g.on_date, g.amount, g.measure, g.rationale, count(*) OVER () AS total_records,
          p.source, p.record_type, p.native_id, p.revision, p.payload_sha256, p.retrieved_at,
          coalesce(p.public_url, r.evidence_url) AS public_url, CASE WHEN r.id IS NOT NULL THEN 'a reviewer' END AS reviewer, coalesce(r.decided_at, v.decided_at, w.decided_at) AS decided_at,
          coalesce(v.locator, w.crosswalk_locator) AS locator, coalesce(v.evidence_url, w.crosswalk_url) AS text_url,
          CASE WHEN coalesce(v.id, w.id) IS NOT NULL THEN (
            SELECT jsonb_agg(jsonb_build_object('record_type', s.record_type, 'native_id', s.native_id,
                'source', s.source, 'revision', s.revision, 'retrieved_at', s.retrieved_at,
                'payload_sha256', s.payload_sha256, 'public_url', s.public_url) ORDER BY s.record_type)
            FROM provenance s WHERE s.id IN (v.code_evidence, v.law_evidence, v.listing_evidence,
              w.text_evidence, w.account_evidence, w.law_evidence)
          ) END AS support
        FROM graph_record g LEFT JOIN provenance p ON p.id=g.evidence
        LEFT JOIN mapping_review r ON r.id=g.review_id
        LEFT JOIN law_link_review v ON v.id=g.law_review_id
        LEFT JOIN appropriation_review w ON w.id=g.appropriation_review_id
        WHERE (src_type, src_id, dst_type, dst_id, kind)=(%(st)s, %(si)s, %(dt)s, %(di)s, %(k)s) AND {IN_YEAR}
        ORDER BY on_date, p.native_id LIMIT %(limit)s OFFSET %(offset)s""",
                  dict(st=src_type, si=src_id, dt=dst_type, di=dst_id, k=kind, year=year, limit=limit, offset=offset))
    if not result:
        raise HTTPException(404, "No approved evidence for this relationship")
    return result


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(ROOT / "index.html")


@app.get("/{name}", include_in_schema=False)
def asset(name: Literal["app.js", "style.css"]):
    return FileResponse(ROOT / name)
