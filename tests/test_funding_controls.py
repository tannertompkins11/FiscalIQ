"""Rows lost or repeated between pages, the source's own totals, and full rereads. Fictional records only."""
import copy
from datetime import date
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from fiscaliq import db, ingest, reconcile, spending, synthetic
from fiscaliq.journal import Paused, SourceChanged
from fiscaliq.records import AwardFundingControl
from .test_exact_sources import paged
from .test_funding import AWARD, by_type, edited
from .test_journal import JournalCase, rows
from .test_laws import later
from .test_quarter_lines import ORG, QUARTER, LineCase, money_lines


def tied(count, amount="5.00", accounts=3):
    """Rows of one equal amount spread over several accounts, so a swapped row moves money between accounts."""
    return [r for n in range(count) for r in money_lines(amount, account=f"999-{n % accounts + 1:04}", activity=f"{n:04}")]


def by_account(lines):
    totals = {}
    for r in lines:
        totals[r["federal_account"]] = totals.get(r["federal_account"], 0) + Decimal(r.get("obligation") or r["transaction_obligated_amount"])
    return totals


class PagingTests(TestCase):
    def capture(self, given, **kwargs):
        return spending.capture_funding([AWARD], paged(given, **kwargs))

    def test_the_fictional_source_loses_and_repeats_tied_rows(self):
        """The fault is real only if a plain reading of the pages goes wrong while its total still matches."""
        given = tied(90, "3.00") + tied(60, "5.00")
        read = [r for page in (1, 2) for r in synthetic.funding_page(given, dict(limit=100, page=page))["results"]]
        self.assertEqual(sum(Decimal(r["transaction_obligated_amount"]) for r in read), 90 * 3 + 60 * 5)
        self.assertLess(len({json.dumps(r, sort_keys=True) for r in read}), len(given))

    def test_every_tied_row_is_read_exactly_once(self):
        for given in (tied(90, "3.00") + tied(60, "5.00"), tied(95, "-1.00") + tied(10, "0.00") + tied(180, "2.00", 1)[:90] + tied(50, "9.00"), rows(730)):
            capture = self.capture(given)
            award, = by_type(capture, "award_funding")
            self.assertEqual(by_account(award["lines"]), by_account(given))
            wanted = {}
            for r in given:
                key = r["federal_account"], r["program_activity_code"], r["reporting_fiscal_month"]
                wanted[key] = wanted.get(key, 0) + Decimal(r["transaction_obligated_amount"])
            self.assertEqual({(l["federal_account"], l["program_activity_code"], l["fiscal_period"]): Decimal(l["obligation"]) for l in award["lines"]}, wanted)
            self.assertEqual(sum(l["source_rows"] for l in award["lines"]), len(given))

    def test_a_group_no_page_can_hold_leaves_the_award_out(self):
        capture = self.capture(tied(101))
        self.assertEqual(by_type(capture, "award_funding"), [])
        self.assertEqual(capture["excluded"], {"funding_rows_not_separable": 1})
        self.assertEqual(len(by_type(self.capture(tied(100)), "award_funding")), 1)

    def test_rows_that_move_during_the_second_reading_are_refused(self):
        inner = paged(tied(90, "3.00") + tied(60, "5.00"))

        def transport(url, body=None):
            raw = inner(url, body)
            if url == spending.FUNDING and body["limit"] != 100:
                page = json.loads(raw)
                page["results"][-1]["transaction_obligated_amount"] = "6.00"
                raw = json.dumps(page).encode()
            return raw
        with self.assertRaisesRegex(ValueError, "changed while reading"):
            spending.capture_funding([AWARD], transport)

    def test_short_page_before_the_last_is_refused(self):
        def change(url, page):
            if url == spending.FUNDING and page["page_metadata"]["page"] == 1:
                page["results"].pop()
        with self.assertRaisesRegex(ValueError, "not full"):
            self.capture(rows(150), change=change)

    def test_controls_that_disagree_with_each_other_are_not_kept(self):
        for name, change in dict(count=lambda url, page: page.update(federal_account_count=9) if url == spending.ROLLUP else None,
                                 total=lambda url, page: page.update(total_transaction_obligated_amount="1.00") if url == spending.ROLLUP else None,
                                 unnamed=lambda url, page: page["results"][0].update(federal_account=None) if url == spending.ACCOUNTS else None).items():
            with self.subTest(name):
                capture = self.capture(tied(8), change=change)
                self.assertFalse(by_type(capture, "award_funding"))
                self.assertEqual((by_type(capture, "award_funding_control"), capture["excluded"]), ([], {"award_control_unclear": 1}))

    def test_the_record_refuses_accounts_that_do_not_add_up(self):
        good = dict(award_id="A", obligation="3.00", accounts=[dict(federal_account="999-0001", obligation="1.00"), dict(federal_account="999-0002", obligation="2.00")])
        AwardFundingControl.model_validate(good)
        for bad in (dict(good, obligation="3.01"), dict(good, accounts=good["accounts"][:1] * 3), dict(good, note="x")):
            with self.assertRaises(ValidationError):
                AwardFundingControl.model_validate(bad)


class ControlTests(LineCase):
    def load(self, capture, when="2100-01-01T00:00:00+00:00"):
        return ingest.load(later(copy.deepcopy(capture), when), self.dsn)

    def failure(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual((reconcile.control_differences(conn), reconcile.funding_differences(conn), reconcile.quarter_differences(conn)), ([], [], []))
            row = conn.execute("SELECT reason FROM funding_control_failure WHERE award_id=%s", (AWARD,)).fetchone()
            return row and row["reason"]

    def scope(self):
        with db.connect(self.dsn) as conn:
            return conn.execute("SELECT * FROM award_funding_scope WHERE award_id=%s", (AWARD,)).fetchone()

    def standings(self):
        return {r["standing"] for r in self.get("/lines", quarter=QUARTER, show="held")["lines"]}

    def held(self, year=2024):
        return self.client.get(f"/api/organizations/{ORG}/funding", params=dict(fiscal_year=year)).json()["coverage"]["held"]

    def test_a_swap_that_keeps_the_total_is_held(self):
        """One row repeated and one of equal amount lost: the stated total matches, two accounts are wrong."""
        given = money_lines("5.00", "5.00", "7.00", account="999-0002") + money_lines("5.00", account="999-0001", activity="0009")
        capture = spending.capture_funding([AWARD], paged(given))
        self.load(capture)
        self.assertIsNone(self.failure())
        wrong = copy.deepcopy(capture)
        lines = next(r for r in wrong["records"] if r["type"] == "award_funding")["fields"]["lines"]
        moved = next(l for l in lines if l["federal_account"] == "999-0001")
        moved.update(federal_account="999-0002", account_title="Simulated Account 2")
        self.load(wrong, "2100-01-02T00:00:00+00:00")
        self.assertEqual(self.one("SELECT difference FROM award_funding_reconciliation WHERE award_id=%s", (AWARD,)), 0)
        self.assertEqual((self.failure(), self.standings(), self.scope()["scope"]), ("control_differs", {"control_differs"}, "unproven"))
        self.assertEqual(self.held(), [dict(reason="control_differs", awards=1)])
        self.assertEqual(self.one("SELECT count(*) FROM funding_line WHERE award_id=%s", (AWARD,)), 0)
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='funding_control_differs'"), 2)  # One is in the demo.

    def test_several_pages_need_a_control(self):
        with patch.object(spending, "PER_PAGE", 2):
            capture = spending.capture_funding([AWARD], paged(money_lines("1.00", "2.00", "3.00")))
        self.load(capture)
        self.assertIsNone(self.failure())
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM award_funding_control WHERE award_id=%s", (AWARD,))
        self.assertEqual((self.failure(), self.standings()), ("control_missing", {"control_missing"}))
        self.assertIsNone(self.scope())
        self.assertEqual(self.held(), [dict(reason="control_missing", awards=1)])

    def test_one_page_does_not_need_a_control(self):
        capture = spending.capture_funding([AWARD], paged(money_lines("1.00", "2.00")))
        self.load(capture)
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM award_funding_control WHERE award_id=%s", (AWARD,))
        self.assertIsNone(self.failure())

    def test_contested_control_proves_nothing(self):
        with patch.object(spending, "PER_PAGE", 2):
            capture = spending.capture_funding([AWARD], paged(money_lines("1.00", "2.00", "3.00")))
        self.load(capture)
        other = copy.deepcopy(capture)
        other["records"] = [r for r in other["records"] if r["type"] == "award_funding_control"]
        other["records"][0]["fields"].update(obligation="7.00", accounts=[dict(federal_account="999-0002", obligation="7.00")])
        self.assertEqual(self.load(other)["conflict"], 1)
        self.assertEqual(self.failure(), "control_missing")

    def test_both_parts_confirmed_is_recorded_but_still_held(self):
        given = money_lines("5.00", "-1.00") + money_lines("9.00", activity="0009", code=None)

        def coded(url, page):
            if "total_account_obligation" in page:
                page.update(total_account_obligation="4.00", account_obligations_by_defc=[dict(code="XA", amount="4.00")])
        self.load(spending.capture_funding([AWARD], paged(given, change=coded)))
        self.assertIsNone(self.failure())
        scope = self.scope()
        self.assertEqual([str(scope[k]) for k in ("coded_control", "coded", "uncoded_control", "uncoded")], ["4.00", "4.00", "9.00", "9.00"])
        self.assertEqual((scope["scope"], self.standings()), ("coded_only", {"award_unreconciled"}))
        self.assertEqual(self.held(), [dict(reason="coded_only", awards=1)])
        self.assertEqual(self.one("SELECT count(*) FROM funding_line WHERE award_id=%s", (AWARD,)), 0)

    def test_held_awards_carry_no_amount_and_every_award_is_accounted_for(self):
        seen = set()
        for org in (r["org_id"] for r in self.client.get("/api/organizations", params=dict(year=2024)).json()):
            for year in (2023, 2024, 2025):
                c = self.client.get(f"/api/organizations/{org}/funding", params=dict(fiscal_year=year)).json()["coverage"]
                self.assertEqual(c["traced"] + sum(h["awards"] for h in c["held"]), c["awards"])
                self.assertTrue(all(set(h) == {"reason", "awards"} for h in c["held"]))
                seen |= {h["reason"] for h in c["held"]}
        self.assertTrue({"coded_only", "control_differs"} <= seen, seen)

    def test_the_independent_check_finds_a_broken_view(self):
        with db.connect(self.dsn) as conn:
            conn.execute("CREATE OR REPLACE VIEW funding_control_failure AS SELECT NULL::text AS award_id, NULL::text AS reason WHERE false")
            self.assertTrue(reconcile.control_differences(conn))


class RereadTests(JournalCase):
    """A change on a middle page that no total, first page or last page shows."""

    def middle(self, count=900):
        before = rows(count)
        order = sorted(range(count), key=lambda n: Decimal(before[n]["transaction_obligated_amount"]))
        return before, order[count // 2 - 3], order[count // 2 + 3]

    def changes(self):
        before, a, b = self.middle()
        one, two = (Decimal(before[n]["transaction_obligated_amount"]) for n in (a, b))
        offset, swap = copy.deepcopy(before), copy.deepcopy(before)
        # Two signed edits that cancel out within one account, activity and code.
        offset[a]["transaction_obligated_amount"], offset[b]["transaction_obligated_amount"] = str(one - Decimal("0.01")), str(two + Decimal("0.01"))
        swap[a]["reporting_fiscal_month"] = 3  # No amount changes at all.
        return before, dict(offsetting_amounts=offset, moved_period=swap)

    def test_a_middle_page_edit_is_found_on_resume(self):
        before, changed = self.changes()
        for name, after in changed.items():
            self.assertEqual(by_account(after), by_account(before))
            size = len(spending.capture_funding([AWARD], paged(before))["pages"])
            for budget in (12, size, size + 1):  # After every page of rows, after everything, and during the final check.
                with self.subTest(name, budget=budget):
                    self.path.unlink(missing_ok=True)
                    with self.assertRaises(Paused):
                        self.session(paged(before), budget)
                    with self.assertRaisesRegex(SourceChanged, "start again"):
                        self.session(paged(after))

    def test_an_interrupted_check_goes_on_and_covers_every_page(self):
        capture, sessions = self.finish(paged(rows(450)), 3)
        self.assertGreater(sessions, 5)
        self.assertEqual(capture["checks"]["rechecked"], len(capture["pages"]))

    def test_windows_are_reread_too(self):
        plan = "TESTUEI00001", date(2024, 1, 1), date(2024, 3, 31)
        made = []
        capture = spending.journal(self.path, 100)
        found = spending.capture_window(*plan, self.counted(edited(lambda url, page: None)), lambda *a: made.append(capture(*a)) or made[0])
        made[0].close()
        self.assertEqual((found["checks"]["rechecked"], self.calls), (len(found["pages"]), 2 * len(found["pages"])))


class LoaderTests(LineCase):
    def test_a_capture_with_unchecked_pages_is_refused(self):
        capture = later(spending.capture_funding([AWARD], paged(money_lines("1.00"))))
        capture["checks"] = dict(responses=9, rechecked=4)
        with self.assertRaisesRegex(ValueError, "never checked again"):
            ingest.load(capture, self.dsn)
        capture["checks"]["rechecked"] = 9
        ingest.load(capture, self.dsn)


del LineCase, JournalCase
