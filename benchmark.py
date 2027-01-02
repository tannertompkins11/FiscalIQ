"""Time the graph, review queues and a listing refresh on a large fictional database.

Usage: FISCALIQ_TEST_ADMIN_URL=... python benchmark.py [contract actions]
Creates and drops its own database. Rows are written in bulk, so this measures reading and review, not loading.
"""
from datetime import date, datetime, timedelta, timezone
import os
import sys
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo

from fiscaliq import api, appropriations, db, entities, ingest, laws, reconcile, synthetic

N = int(sys.argv[1]) if len(sys.argv) > 1 else 32_000
ORGS, PER_AWARD, ACCOUNTS, PARAGRAPHS = 20, 8, 400, 1500
# Every generated row hangs off a provenance row and an accepted event, as a loaded one would.
PROVENANCE = """WITH p AS (INSERT INTO provenance(source, record_type, native_id, revision, public_url, retrieved_at, last_seen_at, payload_sha256, run_id, projection)
  SELECT 'USAspending', %(type)s, k, md5(k)||md5(k), 'https://example.invalid/bulk', '2025-01-01', '2025-01-01', md5(k)||md5(k), %(run)s, '{}' FROM unnest(%(keys)s::text[]) k RETURNING id)
  INSERT INTO revision_event(run_id, observed, outcome, basis, seen_at) SELECT %(run)s, id, 'inserted', 'first', '2025-01-01' FROM p"""


def fill(conn):
    run = conn.execute("SELECT max(id) AS id FROM ingest_run").fetchone()["id"]
    awards = N // PER_AWARD

    def provenance(kind, keys):
        conn.execute(PROVENANCE, dict(type=kind, run=run, keys=keys))
    reviewer = conn.execute("SELECT id FROM reviewer LIMIT 1").fetchone()["id"]
    for i in range(ORGS):
        conn.execute("INSERT INTO organization(id, name, sector) VALUES (%s,%s,'Energy')", (f"bulk-{i}", f"Bulk {i}"))
    provenance("award_action", [f"CONT_TX_BULK_{i}" for i in range(N)])
    provenance("award_funding", [f"CONT_AWD_BULK_{i}" for i in range(awards)])
    conn.execute("""INSERT INTO award_action SELECT 'CONT_TX_BULK_'||i, 'CONT_AWD_BULK_'||i/%(per)s, 'BULKUEI'||to_char(i/%(per)s%%%(orgs)s,'FM00000'),
        'Bulk Agency '||i/%(per)s%%30, date '2023-01-01'+i%%1090, 'P0', 1000+i, p.id FROM generate_series(0, %(n)s-1) i
        JOIN provenance p ON p.record_type='award_action' AND p.native_id='CONT_TX_BULK_'||i""", dict(per=PER_AWARD, orgs=ORGS, n=N))
    conn.execute("""INSERT INTO source_entity SELECT 'uei', recipient_uei, NULL, min(evidence) FROM award_action WHERE recipient_uei LIKE 'BULK%%' GROUP BY 2""")
    conn.execute("""INSERT INTO mapping_review(scheme, identifier, org_id, decision, relation, valid_from, reviewer_id, evidence_url, rationale, observed_name)
        SELECT 'uei', 'BULKUEI'||to_char(i,'FM00000'), 'bulk-'||i, 'approved', 'same_entity', '2023-01-01', %s, 'https://example.invalid/x', 'Fictional approval', ''
        FROM generate_series(0, %s) i""", (reviewer, ORGS - 1))
    conn.execute("""INSERT INTO award_funding SELECT 'CONT_AWD_BULK_'||i, 'BULKUEI'||to_char(i%%%(orgs)s,'FM00000'), 400, 400, p.id
        FROM generate_series(0, %(awards)s-1) i JOIN provenance p ON p.record_type='award_funding' AND p.native_id='CONT_AWD_BULK_'||i""",
                 dict(orgs=ORGS, awards=awards))
    conn.execute("""INSERT INTO award_funding_line(award_id, federal_account, account_title, fiscal_year, fiscal_period, obligation, fund_code)
        SELECT 'CONT_AWD_BULK_'||i, '900-'||to_char(i%%%s,'FM0000'), 'Bulk Account '||i%%%s, 2024, 9+j%%4, 100, CASE WHEN j<2 THEN 'XA' ELSE 'Q' END
        FROM generate_series(0, %s-1) i, generate_series(0, 3) j""", (ACCOUNTS, ACCOUNTS, awards))
    conn.execute("INSERT INTO award_fund_code SELECT 'CONT_AWD_BULK_'||i, c, 200 FROM generate_series(0, %s-1) i, unnest(ARRAY['XA','Q']) c", (awards,))
    # The source's own totals for every bulk award, so the control check does its full work.
    provenance("award_funding_control", [f"CONT_AWD_BULK_{i}" for i in range(awards)])
    conn.execute("INSERT INTO award_funding_control SELECT native_id, 400, id FROM provenance WHERE record_type='award_funding_control' AND native_id LIKE 'CONT_AWD_BULK%%'")
    conn.execute("""INSERT INTO award_control_account SELECT award_id, federal_account, sum(obligation) FROM award_funding_line
        WHERE award_id LIKE 'CONT_AWD_BULK%%' GROUP BY 1, 2""")
    # Every bulk recipient leads a family of 200 for three years, most of it unreviewed.
    provenance("recipient_family", [f"BULKUEI{i:05}:{y}" for i in range(ORGS) for y in (2023, 2024, 2025)])
    conn.execute("""INSERT INTO recipient_family SELECT p.native_id, split_part(p.native_id, ':', 1), split_part(p.native_id, ':', 2)::int, 200, 20000, 0, p.id
        FROM provenance p WHERE p.record_type='recipient_family' AND p.native_id LIKE 'BULK%%'""")
    conn.execute("""INSERT INTO recipient_family_member SELECT f.family_id, CASE WHEN i=0 THEN f.searched_uei ELSE 'BULKU'||substr(f.searched_uei, 11)||to_char(i, 'FM00000') END,
        'Bulk Unit '||i, 100 FROM recipient_family f, generate_series(0, 199) i WHERE f.family_id LIKE 'BULK%%'""")
    conn.execute("""INSERT INTO source_entity SELECT 'uei', member_uei, min(m.name), min(f.evidence) FROM recipient_family_member m JOIN recipient_family f USING (family_id)
        WHERE member_uei LIKE 'BULKU%%' GROUP BY 2 ON CONFLICT (scheme, identifier) DO NOTHING""")


def refresh(when, wording):
    """One fund-code listing and one law text, reworded and larger, through the real loader."""
    accounts = [dict(treasury_account=f"900-X-{i:04}-000", federal_account=f"900-{i:04}", account_title=f"Bulk Account {i} {wording}", first_year=None,
                     last_year=None, obligated="1.00", resources="2.00") for i in range(ACCOUNTS)]
    listing = dict(fund_code="XA", obligated=f"{ACCOUNTS}.00", resources=f"{2 * ACCOUNTS}.00", accounts=accounts)
    paragraphs = [dict(provision_key=f"{i:016x}", position=i, division=None, title=None, agency=None, heading=f"Bulk Account {i}", statute_page="118 STAT. 1",
                       fiscal_year=2024, amount="5.00", first_year=2024, last_year=2024, no_year=False, held=None, excerpt=wording) for i in range(PARAGRAPHS)]
    symbols = [dict(treasury_account=f"900-2024/2024-{i:04}-000", federal_account=f"900-{i:04}", title=f"Bulk Account {i}", agency="Bulk", first_year=2024,
                    last_year=2024) for i in range(ACCOUNTS)]
    page = [dict(public_url="https://example.invalid/bulk", retrieved_at=when.isoformat(), payload_sha256="0" * 64)]

    def capture(source, *records):
        return dict(status="unreviewed", source=source, scope={}, excluded={}, pages=page, records=[dict(type=t, native_id=k, page=0, fields=f) for t, k, f in records])
    return (capture("USAspending", ("fund_code_listing", "XA", listing), *(("treasury_account", s["treasury_account"], s) for s in symbols)),
            capture("GovInfo", ("law_text", "118-9901", dict(law_id="118-9901", provisions=paragraphs))))


def main():
    admin = os.environ["FISCALIQ_TEST_ADMIN_URL"]
    name = "fiscaliq_bench_" + uuid4().hex[:10]
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    dsn = make_conninfo(admin, dbname=name)

    def timed(label, run):
        start = time.perf_counter()
        result = run()
        print(f"{label:<44}{time.perf_counter() - start:8.2f} s", flush=True)
        return result

    def ask(call, **params):
        def run():
            with db.connect(dsn, read_only=True) as conn:
                conn.execute("SET statement_timeout='10s'")
                return call(conn, **params)
        return run

    def review(limit):
        with db.connect(dsn) as conn:
            for row in laws.queue(conn)[:limit]:
                laws.decide(conn, fund_code=row["fund_code"], law_id=row["law_id"], federal_account=row["federal_account"], decision="approved",
                            reviewer=synthetic.REVIEWER, evidence_url="https://example.invalid/x", locator="Section 1", rationale="Fictional decision",
                            expected_event=row["source_event"])
            for row in appropriations.queue(conn)[:limit]:
                appropriations.decide(conn, law_id=row["law_id"], provision_key=row["provision_key"], treasury_account=row["treasury_account"],
                                      decision="approved", reviewer=synthetic.REVIEWER, rationale="Fictional decision", expected_event=row["source_event"],
                                      crosswalk_url="https://example.invalid/x", crosswalk_locator="Page 1")
    try:
        db.migrate(dsn, "synthetic")
        synthetic.seed(dsn)
        with db.connect(dsn) as conn:
            fill(conn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("VACUUM ANALYZE")
        print(f"{N} actions, {N // PER_AWARD} awards, {ACCOUNTS} accounts, {PARAGRAPHS} law paragraphs")
        start = datetime(2100, 1, 1, tzinfo=timezone.utc)
        for step in range(2):
            for capture in refresh(start + timedelta(days=step), f"version {step}"):
                timed(f"refresh {step + 1}: load {capture['source']}", lambda: ingest.load(capture, dsn))
            timed("  law queue", ask(laws.queue))
            timed("  appropriation queue", ask(appropriations.queue))
            timed("  read both queues, record 40 decisions", lambda: review(20))
        # The newest account list is refused, so every law link of the bulk data rests on an earlier one.
        ingest.load(dict(status="unreviewed", source="USAspending", scope=dict(fund_codes=["XA"]), excluded={}, records=[],
                         pages=[dict(public_url="https://example.invalid/bulk", retrieved_at=(start + timedelta(days=9)).isoformat(), payload_sha256="0" * 64)],
                         withheld=[dict(type="fund_code_listing", native_id="XA", reason="listing_total_differs", page=0)]), dsn)
        for depth in (1, 2, 3):
            timed(f"graph, organization, depth {depth}", ask(api.graph, type="organization", id="bulk-1", year=2024, depth=depth, limit=120))
        timed("graph, law, depth 1", ask(api.graph, type="law", id="118-9901", year=2024, depth=1, limit=120))
        timed("dashboard status (/api/meta)", ask(api.meta))
        timed("organizations", ask(api.organizations, year=2024, sector=None))
        for label, call in (("funding", api.funding), ("laws", api.laws), ("appropriations", api.appropriations)):
            timed(label, ask(call, org_id="bulk-1", fiscal_year=2024))
        timed("recipients and families", ask(api.recipients, org_id="bulk-1", year=2024))
        with db.connect(dsn) as conn:
            print("   ", timed("refresh proposals", lambda: entities.propose(conn)), "proposals")
        timed("cited bills to awards", ask(api.chains, org_id="meridian-vale", fiscal_year=2024))
        timed("  one law in detail", ask(api.chain, org_id="meridian-vale", law_id="118-9901", limit=100))
        quarter = dict(org_id="bulk-1", law_id="118-9901", quarter=date(2024, 4, 1), limit=50, offset=0, version=None)
        for show in ("counted", "held"):
            page = timed(f"  lines behind one quarter, {show}", ask(api.chain_lines, **quarter, show=show))
            print(f"    {page['total']['lines']} lines")
        found = timed("evidence search, one organization", ask(api.items, org_id="bulk-1", limit=50))
        print(f"    {found['total']} items")
        timed("  same, filtered by words", ask(api.items, org_id="bulk-1", text="Bulk Account 21", limit=50))
        timed("recheck 50 saved items", ask(api.items_again, ref=[i["ref"] for i in found["items"]]))
        found = timed("  50 funding lines with their supports", ask(api.items, org_id="bulk-1", kind=["funding"], until=date(2024, 7, 31), limit=50))
        print("   ", sum(any(s["refresh"] for s in i["supports"]) for i in found["items"]), "of them on an earlier account list")
        with db.connect(dsn) as conn:
            print("independent check differences:", len(timed("  reconcile laws", lambda: reconcile.law_differences(conn))),
                  len(timed("  reconcile appropriations", lambda: reconcile.appropriation_differences(conn))),
                  len(timed("  reconcile quarters", lambda: reconcile.quarter_differences(conn))),
                  len(timed("  reconcile supports", lambda: reconcile.support_differences(conn))),
                  len(timed("  reconcile controls", lambda: reconcile.control_differences(conn))),
                  len(timed("  reconcile families", lambda: reconcile.family_differences(conn))),
                  len(timed("  reconcile recipient years", lambda: reconcile.recipient_year_differences(conn))))
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


if __name__ == "__main__":
    main()
