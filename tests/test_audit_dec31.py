"""Funding evidence must survive independent checks, even when the net amount is unchanged."""
import copy
import json
from unittest import TestCase

from fiscaliq import db, reconcile, spending
from .test_exact_sources import paged
from .test_funding import AWARD
from .test_funding_controls import ControlTests, tied
from .test_quarter_lines import LineCase, money_lines


class BoundaryTests(TestCase):
    def test_reread_disagrees_about_remaining_rows(self):
        source = paged(tied(90, "3.00") + tied(60))

        def transport(url, body=None):
            raw = source(url, body)
            if url == spending.FUNDING and body["limit"] != spending.PER_PAGE:
                page = json.loads(raw)
                page["page_metadata"]["hasNext"] = not page["page_metadata"]["hasNext"]
                return json.dumps(page).encode()
            return raw

        with self.assertRaisesRegex(ValueError, "changed while reading"):
            spending.capture_funding([AWARD], transport)


class EvidenceTests(LineCase):
    load, failure = ControlTests.load, ControlTests.failure

    def assert_held(self, reason):
        self.assertEqual(self.failure(), reason)
        self.assertEqual(self.one("SELECT count(*) FROM funding_line WHERE award_id=%s", (AWARD,)), 0)

    def test_contested_single_page_control(self):
        capture = spending.capture_funding([AWARD], paged(money_lines("1.00")))
        self.load(capture)
        other = self.control_only(capture)
        fields = other["records"][0]["fields"]
        fields["obligation"] = fields["accounts"][0]["obligation"] = "2.00"
        self.assertEqual(self.load(other)["conflict"], 1)
        self.assert_held("control_missing")

    @staticmethod
    def control_only(capture):
        other = copy.deepcopy(capture)
        other["records"] = [r for r in other["records"] if r["type"] == "award_funding_control"]
        return other

    def test_missing_pages_do_not_establish_one_page(self):
        capture = spending.capture_funding([AWARD], paged(money_lines("1.00")))
        for record in capture["records"]:
            record.pop("line_sources", None)
        self.load(capture)
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM award_funding_control WHERE award_id=%s", (AWARD,))
        self.assert_held("control_missing")

    def test_account_with_offsetting_rows_absent_from_control(self):
        given = money_lines("1.00") + money_lines("-5.00", "5.00", account="999-0001")
        capture = spending.capture_funding([AWARD], paged(given))
        control = next(r for r in capture["records"] if r["type"] == "award_funding_control")
        control["fields"]["accounts"].pop(0)
        self.load(capture)
        self.assert_held("control_differs")

    def test_control_header_disagrees_with_its_accounts(self):
        self.load(spending.capture_funding([AWARD], paged(money_lines("1.00"))))
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE award_funding_control SET obligation=2 WHERE award_id=%s", (AWARD,))
            self.assertEqual(reconcile.control_failures(conn)[AWARD], "control_differs")
            # Keep the independent scope mismatch visible as evidence of the corrupt header.
            self.assertTrue(reconcile.control_differences(conn))
        self.assertEqual(self.one("SELECT reason FROM funding_control_failure WHERE award_id=%s", (AWARD,)), "control_differs")
        self.assertEqual(self.one("SELECT count(*) FROM funding_line WHERE award_id=%s", (AWARD,)), 0)


del LineCase, ControlTests
