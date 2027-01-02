"""Regression tests for the 25 December audit. All identifiers and amounts are fictional."""
from decimal import Decimal
from unittest import TestCase

from fastapi.testclient import TestClient

from fiscaliq import db, ingest, reconcile, spending, synthetic
from fiscaliq.api import app
from .test_api import ApiCase
from .test_database import actions
from .test_funding import AWARD, START, END, UEI, by_type, edited


def window():
    return synthetic._mark(spending.capture_window(UEI, START, END, synthetic._awards))


class CaptureChecks(TestCase):
    def test_window_must_match_its_capture(self):
        for field, value in (("net_obligation", "0"), ("transactions", []),
                             ("recipient_uei", "TESTUEI00002"), ("start_date", "2024-03-01")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                batch = window()
                by_type(batch, "award_window")[0][field] = value
                ingest._validate(batch)

    def test_window_cannot_reference_an_absent_action(self):
        batch = window()
        batch["records"] = batch["records"][-1:]
        with self.assertRaises(ValueError):
            ingest._validate(batch)

    def test_window_must_use_first_search_page(self):
        batch = window()
        batch["records"][-1]["page"] = 1
        with self.assertRaises(ValueError):
            ingest._validate(batch)

    def test_narrower_search_is_not_full_recipient_coverage(self):
        batch = window()
        batch["pages"][0]["request"]["filters"]["agencies"] = [{"name": "Fictional Department B"}]
        with self.assertRaises(ValueError):
            ingest._validate(batch)

    def test_unknown_recipient_cannot_be_treated_as_a_different_recipient(self):
        def missing(url, page):
            if url == spending.SEARCH:
                page["results"][0]["Recipient UEI"] = None
        with self.assertRaises(ValueError):
            spending.capture_window(UEI, START, END, edited(missing))

    def test_missing_treasury_amount_is_not_a_zero(self):
        def missing(url, page):
            if "children" in page:
                page["total_obligated_amount"] = page["children"][0]["obligated_amount"]
                page["children"][1]["obligated_amount"] = None
        capture = spending.capture_funding([AWARD], edited(missing))
        self.assertEqual(by_type(capture, "federal_account_year"), [])
        self.assertEqual(capture["excluded"], {"account_year_not_reported": 2})

    def test_off_account_amounts_cannot_cancel_to_hide_incomplete_lines(self):
        def missing(url, page):
            if url == spending.FUNDING:
                page["results"].extend(dict(page["results"][0], federal_account=None,
                                            transaction_obligated_amount=v) for v in (5, -5))
        with self.assertRaises(ValueError):
            spending.capture_funding([AWARD], edited(missing))


class EvidenceChecks(ApiCase):
    seeded = True

    def test_conflicting_window_cannot_prove_withdrawal(self):
        # An empty listing and a listing with a different transaction arrive at the same instant.
        def empty(url, page):
            if url == spending.SEARCH:
                page["results"] = []
        first = synthetic._mark(spending.capture_window(UEI, START, END, edited(empty)))
        other = window()
        other["pages"][0]["retrieved_at"] = first["pages"][0]["retrieved_at"]
        action, listing = other["records"]
        action["native_id"] = action["fields"]["transaction_id"] = "CONT_TX_SIM_OTHER"
        listing["fields"]["transactions"][0]["transaction_id"] = action["native_id"]
        ingest.load(first, self.dsn)
        self.assertEqual(self.one("SELECT count(*) FROM withdrawn_action"), 1)
        self.assertEqual(ingest.load(other, self.dsn)["conflict"], 1)
        self.assertEqual(self.one("SELECT count(*) FROM withdrawn_action"), 0)
        with db.connect(self.dsn) as conn:
            self.assertTrue(reconcile.differences(conn).empty)

    def test_recipient_disagreement_blocks_graph_and_trace(self):
        batch = synthetic._mark(spending.capture_funding([AWARD], synthetic._awards))
        by_type(batch, "award_funding")[0]["recipient_uei"] = "TESTUEI00002"
        ingest.load(batch, self.dsn)
        with TestClient(app) as client:
            result = client.get("/api/organizations/meridian-vale/funding?fiscal_year=2024").json()
            self.assertEqual((result["coverage"]["awards"], result["coverage"]["traced"]), (2, 1))
            self.assertEqual(client.get(f"/api/graph?type=award&id={AWARD}&year=2024").status_code, 404)
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='funding_recipient_mismatch'"), 1)
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.funding_differences(conn), [])

    def test_unmapped_action_can_contradict_but_cannot_grant_funding(self):
        # Source disagreement matters before any association to an organization.
        extra = actions(("CONT_TX_SIM_UNMAPPED", "1"), award_id=AWARD)
        ingest.load(extra, self.dsn)
        self.assertEqual(self.one("SELECT count(*) FROM funding_line WHERE award_id=%s", (AWARD,)), 0)
        self.assertEqual(self.one("SELECT count(*) FROM contract_action WHERE award_id=%s", (AWARD,)), 3)
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.funding_differences(conn), [])
        # A later correction resolves the disagreement without approving a new recipient.
        corrected = actions(("CONT_TX_SIM_UNMAPPED", "1"), when="2025-02-01T00:00:00+00:00",
                            award_id=AWARD, recipient_uei=UEI)
        ingest.load(corrected, self.dsn)
        self.assertGreater(self.one("SELECT count(*) FROM funding_line WHERE award_id=%s", (AWARD,)), 0)

    def test_trace_requires_lines_in_the_requested_fiscal_year(self):
        batch = synthetic._mark(spending.capture_funding([AWARD], synthetic._awards))
        for line in by_type(batch, "award_funding")[0]["lines"]:
            line["fiscal_year"] = 2025
        ingest.load(batch, self.dsn)
        with TestClient(app) as client:
            result = client.get("/api/organizations/meridian-vale/funding?fiscal_year=2024").json()
            self.assertEqual((result["coverage"]["awards"], result["coverage"]["traced"]), (2, 1))
            self.assertEqual(Decimal(result["coverage"]["award_obligation"]), sum(synthetic._actions(1, 2023)))
