"""Evidence gates for law and account associations. All records are fictional."""
import psycopg

from fiscaliq import db, ingest, laws, reconcile, spending, synthetic
from .support import DatabaseCase
from .test_reviewers import ReviewerCase
from .test_funding import AWARD, edited
from .test_laws import LINK, changed, later


def approve(dsn, url="https://example.invalid/synthetic/law/118-9901", **kwargs):
    with db.connect(dsn) as conn:
        return laws.decide(conn, **LINK, decision="approved", reviewer="Fictional Reviewer",
                           locator="Section 1", evidence_url=url, rationale="Simulated linkage", **kwargs)


def rename(url, page):
    for row in page.get("results", []):
        row["description"] += " revised"


class ReviewRevisionTests(DatabaseCase):
    seeded = True

    def assert_held(self):
        self.assertEqual(self.one("SELECT DISTINCT status FROM law_account_link WHERE fund_code='XA' AND federal_account='999-0002'"),
                         "review_outdated")
        self.assertEqual(self.one("SELECT count(*) FROM graph_record WHERE kind IN ('law_account','law_funding')"), 0)
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.law_funding(conn), {})
            self.assertEqual(reconcile.law_differences(conn), [])

    def test_changed_listing_reopens_review(self):
        ingest.load(later(laws.capture_codes(["XA"], changed(rename))), self.dsn)
        self.assert_held()
        approve(self.dsn)
        self.assertGreater(self.one("SELECT count(*) FROM organization_law_funding"), 0)

    def test_restoring_old_listing_does_not_restore_old_approval(self):
        def drop(url, page):
            if "results" in page:
                row = page["results"].pop(1)
                page["page_metadata"]["total"] -= 1
                for key in ("obligation", "total_budgetary_resources"):
                    page["totals"][key] -= row[key]
        ingest.load(later(laws.capture_codes(["XA"], changed(drop))), self.dsn)
        ingest.load(later(laws.capture_codes(["XA"], synthetic._laws), "2101-01-01T00:00:00Z"), self.dsn)
        self.assert_held()

    def test_queue_revision_cannot_be_approved_after_refresh(self):
        latest = self.one("""SELECT max(id) FROM revision_event WHERE outcome IN ('inserted','revised')
            AND observed IN (SELECT unnest(ARRAY[evidence,code_evidence,law_evidence]) FROM law_account_link
                WHERE fund_code='XA' AND federal_account='999-0002')""")
        ingest.load(later(laws.capture_codes(["XA"], changed(rename))), self.dsn)
        with self.assertRaisesRegex(ValueError, "changed"):
            approve(self.dsn, expected_event=latest)

    def test_absent_award_code_is_not_an_explicit_zero(self):
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM award_fund_code WHERE award_id=%s AND fund_code='XA'", (AWARD,))
            conn.execute("""UPDATE award_funding_line SET obligation=CASE WHEN fiscal_period=5 THEN 10 ELSE -10 END,
                          source_rows=1, source_reductions=CASE WHEN fiscal_period=5 THEN 0 ELSE -10 END
                          WHERE award_id=%s AND fund_code='XA'""", (AWARD,))
            mismatch = "SELECT 1 FROM award_code_mismatch WHERE award_id=%s AND fund_code='XA'"
            self.assertIsNotNone(conn.execute(mismatch, (AWARD,)).fetchone())
            conn.execute("INSERT INTO award_fund_code VALUES (%s,'XA',0)", (AWARD,))
            self.assertIsNone(conn.execute(mismatch, (AWARD,)).fetchone())

    def test_review_evidence_includes_all_three_revisions(self):
        from fiscaliq.api import evidence
        with db.connect(self.dsn) as conn:
            for src, key, dst, target, kind in (
                ("law", "118-9901", "federal_account", "999-0002", "law_account"),
                ("award", AWARD, "law", "118-9901", "law_funding"),
            ):
                proof = evidence(conn, src, key, dst, target, kind, 2024)[0]
                self.assertEqual({p["record_type"] for p in proof["support"]},
                                 {"fund_code", "enacted_law", "fund_code_listing"})
                for p in proof["support"]:
                    self.assertEqual(len(p["payload_sha256"]), 64)
                    self.assertEqual(len(p["revision"]), 64)
                    self.assertTrue(p["public_url"].startswith("https://example.invalid/"))

    def test_equal_time_gap_withholds_denominator(self):
        def missing(url, page):
            if "children" in page:
                page["total_obligated_amount"] = None
        for transport in (synthetic._awards, edited(missing)):
            ingest.load(later(spending.capture_funding([AWARD], transport)), self.dsn)
        self.assertIsNone(self.one("""SELECT account_obligated FROM organization_funding
            WHERE fiscal_year=2024 AND federal_account='999-0002'"""))


class CitationTests(ReviewerCase):


    def test_wrong_law_or_generic_page_is_not_enacted_text(self):
        ingest.load(laws.capture_codes(["XA"], synthetic._laws), self.dsn)
        ingest.load(laws.capture_laws(["118-9901"], synthetic._laws), self.dsn)
        valid = "https://www.congress.gov/118/plaws/publ9901/PLAW-118publ9901.pdf"
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "authenticated"):
            approve(self.dsn, valid)

        def review(url):
            return self.as_reviewer(lambda conn: laws.decide(
                conn, **LINK, decision="approved", reviewer="Fictional Person",
                locator="Section 1", evidence_url=url, rationale="Simulated linkage"))

        for url in ("https://www.govinfo.gov/content/pkg/PLAW-118publ9902/pdf/PLAW-118publ9902.pdf",
                    "https://www.congress.gov/", "https://www.govinfo.gov/content/pkg/PLAW-118publ9901/pdf/other.pdf"):
            with self.subTest(url=url), self.assertRaises(psycopg.errors.RaiseException):
                review(url)
        review("https://www.govinfo.gov/content/pkg/PLAW-118publ9901/pdf/PLAW-118publ9901.pdf#page=3")
        review("https://www.congress.gov/118/plaws/publ9901/PLAW-118publ9901.pdf")
