"""Enacted appropriation paragraphs, Treasury accounts and reviewed links. Fictional records only."""
from decimal import Decimal
import json
from unittest import TestCase

import psycopg
from fastapi.testclient import TestClient

from fiscaliq import appropriations, db, ingest, laws, reconcile, synthetic
from fiscaliq.api import app
from .support import DatabaseCase
from .test_api import ApiCase
from .test_database import URL
from .test_laws import later

LAW, ONE_YEAR, NO_YEAR = "118-9901", "999-2024/2024-0002-000", "999-X-0003-000"


def law(*body, heading="simulated account 2", start="appropriated for the fiscal year ending September 30, 2024, namely:"):
    parts = [f"    Sums are {start}", " " * 30 + heading, *body]
    return "<pre>\n[118th Congress Public Law 9901]\n\n[[Page 118 STAT. 9001]]\n\n" + "\n\n".join(parts) + "\n</pre>"


def read(*body, **options):
    return appropriations.provisions(law(*body, **options), LAW)


def reworded(old, new):
    return lambda url, body=None: synthetic._text(url).replace(old.encode(), new.encode())


class ParserTests(TestCase):
    def one(self, paragraph, **options):
        (row,), _ = read("    " + paragraph, **options)
        return row

    def test_amount_and_period(self):
        for paragraph, amount, last, no_year in (
                ("For expenses, $1,234,567.", "1234567.00", 2024, False),
                ("For expenses, $9, to remain available until September 30, 2028: Provided, That $4 is for studies.", "9.00", 2028, False),
                ("For expenses, $9, to remain available until expended.", "9.00", None, True),
                ("For expenses, including not to exceed $3 for receptions, $9, of which not less than $2 is for grants.", "9.00", 2024, False),
                ("In addition, for expenses, $9.", "9.00", 2024, False)):
            row = self.one(paragraph)
            with self.subTest(paragraph):
                self.assertEqual((row["amount"], row["first_year"], row["last_year"], row["no_year"], row["held"]), (amount, 2024, last, no_year, None))

    def test_unclear_paragraphs_are_held_without_an_amount(self):
        for paragraph, reason in (
                ("For grants, $5 and for loans, $6.", "several_amounts"),
                ("For grants, $5 million.", "several_amounts"),
                ("For grants, $5, of which $2 shall remain available until expended.", "several_periods"),
                ("For grants, $5: Provided, That $2 shall remain available until September 30, 2026.", "several_periods"),
                ("For grants, $5, to remain available through 2026.", "several_periods"),
                ("For grants, $5, to remain available until September 30, 2020.", "several_periods"),
                ("For grants, $5, which shall become available on October 1, 2024.", "advance")):
            with self.subTest(paragraph):
                row = self.one(paragraph)
                self.assertEqual((row["held"], row["amount"], row["first_year"]), (reason, None, None))
        self.assertEqual(self.one("For grants, $5.", start="hereby appropriated:")["held"], "fiscal_year_not_stated")
        self.assertEqual(self.one("For grants, $5.", heading="limitation on obligations")["held"], "limitation")

    def test_a_heading_never_carries_past_other_text(self):
        rows, skipped = read("    For grants, $5.", "    Sec. 101. No funds may exceed $7.", "    For other grants, $6.")
        self.assertEqual([r["amount"] for r in rows], ["5.00"])
        self.assertEqual(skipped, {"amount_outside_an_account_paragraph": 1, "heading_not_recognized": 1})

    def test_divisions_do_not_share_a_fiscal_year(self):
        rows, _ = read("    For grants, $5.", "  DIVISION B--SIMULATED ACT", "    Sums for the fiscal year ending September 30, 2025, namely:",
                       " " * 30 + "other account", "    For grants, $6.", "  DIVISION C--SIMULATED ACT", " " * 30 + "third account", "    For grants, $7.")
        self.assertEqual([(r["division"], r["fiscal_year"]) for r in rows], [(None, 2024), ("Division B", 2025), ("Division C", 2024)])

    def test_page_breaks_and_margin_notes_do_not_split_a_paragraph(self):
        broken = "    For grants, &lt;&lt;NOTE: Time \nperiod.&gt;&gt; $5, to remain \n\n[[Page 118 STAT. 9002]]\n\navailable until expended."
        row, = read(broken)[0]
        self.assertEqual((row["no_year"], row["statute_page"]), (True, "118 STAT. 9001"))
        self.assertEqual(row["excerpt"], "For grants, $5, to remain available until expended.")

    def test_other_text_is_rejected(self):
        for raw in ("<html>Not found</html>", law("    For grants, $5.").replace("Law 9901", "Law 9902"), law("    No money.")):
            with self.assertRaises(ValueError):
                appropriations.provisions(raw, LAW)

    def test_repeated_paragraphs_stay_distinct(self):
        rows, _ = read("    For grants, $5.", "    For grants, $5.")
        self.assertEqual(len({r["provision_key"] for r in rows}), 2)


class AccountTests(TestCase):
    def capture(self, change=lambda page: None):
        def transport(url, body=None):
            page = json.loads(synthetic._awards(url, body))
            change(page)
            return json.dumps(page).encode()
        return appropriations.capture_accounts(["999-0002"], transport)

    def test_definitions_are_separate_from_amounts(self):
        rows = self.capture()["records"]
        self.assertEqual({r["native_id"] for r in rows if r["type"] == "treasury_account"},
                         {"999-X-0002-000", *(f"999-{y}/{y}-0002-000" for y in (2023, 2024, 2025))})
        self.assertNotIn("obligated", next(r for r in rows if r["type"] == "treasury_account")["fields"])

    def test_foreign_repeated_and_transfer_symbols(self):
        for code in ("998-X-0002-000", "999-X-0002-000", "unclear"):
            with self.assertRaises(ValueError):
                self.capture(lambda p: p["children"][0].update(code=code))
        moved = self.capture(lambda p: p["children"][0].update(code="070-999-2024/2024-0002-000"))
        self.assertEqual(moved["excluded"], {"transfer_account": 3})


class LinkTests(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app))

    def row(self, **match):
        with db.connect(self.dsn) as conn:
            return next(r for r in appropriations.queue(conn) if all(r[k] == v for k, v in match.items()))

    def decide(self, row, decision="approved", **changes):
        with db.connect(self.dsn) as conn:
            return appropriations.decide(conn, **{**dict(
                law_id=row["law_id"], provision_key=row["provision_key"], treasury_account=row["treasury_account"], decision=decision,
                reviewer="Fictional Reviewer", rationale="Fictional decision", expected_event=row["source_event"],
                crosswalk_url=URL, crosswalk_locator="Page 1"), **changes})

    def linked(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.appropriation_differences(conn), [])
        return self.one("SELECT count(*) FROM appropriation_link WHERE status='approved'")

    def approved(self):
        with db.connect(self.dsn) as conn:
            return conn.execute("""SELECT law_id, provision_key, treasury_account, source_event FROM appropriation_link
                WHERE treasury_account=%s""", (ONE_YEAR,)).fetchone()

    def test_amounts_stay_apart_from_awards(self):
        result = self.client.get("/api/organizations/meridian-vale/appropriations?fiscal_year=2024").json()
        row, = result["appropriations"]
        self.assertEqual((row["treasury_account"], Decimal(row["amount"]), row["statute_page"]), (ONE_YEAR, 4_000_000_000, "118 STAT. 9001"))
        self.assertTrue(all(a["linked"] for a in result["accounts"]))
        # A one-year appropriation is not shown for the next year.
        self.assertEqual(self.client.get("/api/organizations/meridian-vale/appropriations?fiscal_year=2025").json()["appropriations"], [])
        # Awards gain no edge to a law from it.
        self.assertEqual(self.one("SELECT count(*) FROM graph_record WHERE appropriation_review_id IS NOT NULL AND src_type<>'law'"), 0)
        self.assertEqual(self.linked(), 2)

    def test_evidence_names_all_three_sources_and_no_person(self):
        proof, = self.client.get("/api/evidence", params=dict(src_type="law", src_id=LAW, dst_type="federal_account", dst_id="999-0002",
                                                              kind="appropriation", year=2024)).json()
        self.assertEqual((proof["basis"], proof["amount"]), ("reviewed", None))
        self.assertEqual({s["record_type"] for s in proof["support"]}, {"law_text", "treasury_account", "enacted_law"})
        self.assertIn("The law does not state the account", proof["rationale"])
        self.assertNotIn("Fictional Reviewer", json.dumps(proof))

    def test_a_matching_title_alone_links_nothing(self):
        row = self.row(law_id="119-9901", treasury_account="999-2025/2025-0001-000", same_title=True)
        self.assertEqual(self.one("SELECT count(*) FROM appropriation_link WHERE law_id='119-9901'"), 0)
        for missing in (dict(crosswalk_url=None), dict(crosswalk_locator=None), dict(rationale="short"), dict(crosswalk_url="https://example.com/")):
            with self.assertRaises(psycopg.Error):
                self.decide(row, **missing)
        self.decide(row)
        self.assertEqual(self.linked(), 3)

    def test_queue_can_list_pairs_whose_titles_differ(self):
        with db.connect(self.dsn) as conn:
            self.assertTrue(all(r["same_title"] for r in appropriations.queue(conn)))
            rows = appropriations.queue(conn, "999-0003")
        self.assertEqual({r["treasury_account"][-8:-4] for r in rows}, {"0003"})
        other = next(r for r in rows if not r["same_title"] and r["law_id"] == "119-9901")
        self.decide(other)  # A person may link differing titles when the cited source states the account.
        self.assertEqual(self.linked(), 3)

    def test_periods_must_agree_and_held_paragraphs_cannot_be_linked(self):
        row = self.row(law_id="119-9901", treasury_account="999-2025/2025-0001-000", same_title=True)
        with self.assertRaisesRegex(ValueError, "same period"):
            self.decide(row, treasury_account="999-2024/2024-0001-000")
        held = self.one("SELECT provision_key FROM law_provision WHERE held IS NOT NULL LIMIT 1")
        self.assertEqual(self.one("SELECT count(*) FROM appropriation_pair WHERE provision_key='" + held + "'"), 0)

    def test_one_account_per_paragraph(self):
        done = self.approved()
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "Another account"):
            with db.connect(self.dsn) as conn:
                event = conn.execute("""SELECT max(e.id) AS id FROM appropriation_pair p JOIN revision_event e
                    ON e.observed IN (p.text_evidence, p.account_evidence, p.law_evidence) AND e.outcome IN ('inserted','revised')
                    WHERE (p.provision_key, p.treasury_account) = (%s, '999-2024/2024-0001-000')""", (done["provision_key"],)).fetchone()["id"]
            self.decide(dict(done, treasury_account="999-2024/2024-0001-000", source_event=event))

    def test_changed_text_reopens_and_restored_text_does_not_revive(self):
        def load(transport, when):
            ingest.load(later(appropriations.capture_text([LAW], transport), when), self.dsn)
        load(reworded("simulated studies", "simulated reports"), "2100-01-01T00:00:00Z")
        self.assertEqual(self.linked(), 0)
        load(synthetic._text, "2101-01-01T00:00:00Z")
        self.assertEqual(self.linked(), 0)
        row = self.row(treasury_account=ONE_YEAR, status="review_outdated")
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "changed since"):
            self.decide(row, expected_event=row["source_event"] - 1)
        self.decide(row)
        self.assertEqual(self.linked(), 1)

    def test_new_yearly_amounts_do_not_reopen_a_review(self):
        def transport(url, body=None):
            page = json.loads(synthetic._awards(url, body))
            page["children"][0]["obligated_amount"] += 1
            return json.dumps(page).encode()
        self.assertGreater(ingest.load(later(appropriations.capture_accounts(["999-0002"], transport)), self.dsn)["revised"], 0)
        self.assertEqual(self.linked(), 2)

    def test_no_year_money_stays_open(self):
        self.decide(self.row(law_id=LAW, treasury_account=NO_YEAR, same_title=True))
        self.assertEqual(self.linked(), 3)
        years = "SELECT array_agg(DISTINCT fiscal_year ORDER BY fiscal_year) FROM organization_appropriation WHERE treasury_account='" + NO_YEAR + "'"
        self.assertEqual(self.one(years)[:2], [2024, 2025])  # Not 2023, before it was enacted.

    def test_withdrawal(self):
        done = self.approved()
        self.decide(done, "withdrawn")
        self.assertEqual(self.linked(), 1)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "no approval"):
            self.decide(done, "withdrawn")
        self.decide(self.row(treasury_account=ONE_YEAR, status="withdrawn"))
        self.assertEqual(self.linked(), 2)

    def test_pandas_side_catches_a_link_that_ignores_the_period(self):
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE treasury_account SET first_year=2023, last_year=2023 WHERE treasury_account=%s", (ONE_YEAR,))
            self.assertEqual(reconcile.appropriation_differences(conn), [])
            conn.execute("""CREATE OR REPLACE VIEW appropriation_pair AS """ + conn.execute(
                "SELECT pg_get_viewdef('appropriation_pair'::regclass) AS d").fetchone()["d"].rstrip().rstrip(";").split("WHERE")[0].replace(
                "ON (((p.no_year =", "ON ((true OR (p.no_year =").replace("p.held IS NULL", "true"))
            self.assertTrue(reconcile.appropriation_differences(conn))


class ProductionTests(DatabaseCase):
    kind = "production"

    def test_an_unauthenticated_name_or_foreign_source_cannot_approve(self):
        for capture in (appropriations.capture_text([LAW], synthetic._text), appropriations.capture_accounts(["999-0002"], synthetic._awards),
                        laws.capture_laws([LAW], synthetic._laws)):
            ingest.load(capture, self.dsn)
        self.assertTrue(self.one("SELECT public_url FROM provenance WHERE record_type='law_text'").startswith("https://www.govinfo.gov/"))
        with db.connect(self.dsn) as conn:
            pair = conn.execute("SELECT * FROM appropriation_pair WHERE treasury_account=%s AND same_title", (ONE_YEAR,)).fetchone()
        good = "https://www.govinfo.gov/content/pkg/BUDGET-2024-APP/pdf/BUDGET-2024-APP.pdf"
        for url, reason in ((good, "authenticated"), ("https://www.govinfo.gov/content/pkg/PLAW-118publ9901/pdf/x.pdf", "authenticated|official")):
            with self.assertRaisesRegex(psycopg.errors.RaiseException, reason), db.connect(self.dsn) as conn:
                appropriations.decide(conn, law_id=LAW, provision_key=pair["provision_key"], treasury_account=ONE_YEAR, decision="approved",
                                      reviewer="Fictional Reviewer", rationale="Fictional decision", crosswalk_url=url, crosswalk_locator="Page 1",
                                      expected_event=conn.execute("SELECT max(id) AS n FROM revision_event").fetchone()["n"])
