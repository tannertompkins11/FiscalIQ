"""A refused refresh stays visible beside the last valid record, until a later complete reading. Fictional records only."""
import contextlib
import copy
from datetime import date
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
import psycopg

from fiscaliq import cli, db, entities, ingest, laws, recipients, reconcile, spending, synthetic
from fiscaliq.api import app
from .test_api import ApiCase
from .test_laws import later
from .test_reviewers import ReviewerCase

UEI = "TESTUEI00002"
AWARD, FAMILY = "CONT_AWD_SIM_2_2024", f"{UEI}:2024"
T = "2100-01-0{}T00:00:00+00:00".format


def funding(source=synthetic._awards, when=T(1)):
    return later(spending.capture_funding([AWARD], source), when)


def family(source=synthetic._families, when=T(1)):
    return later(recipients.capture_families([(UEI, 2024)], source), when)


def window(source=synthetic._awards, when=T(1), start=date(2024, 1, 1), end=date(2024, 3, 31)):
    return later(spending.capture_window(UEI, start, end, source), when)


def miscounted(url, body=None):
    page = json.loads(synthetic._awards(url, body))
    if url == spending.COUNT:
        page["results"]["contracts"] += 1
    return json.dumps(page).encode()


class RefreshTests(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app))
        with db.connect(self.dsn) as conn:
            self.org = conn.execute("SELECT org_id FROM approved_mapping WHERE scheme='uei' AND identifier=%s", (UEI,)).fetchone()["org_id"]

    def load(self, capture):
        return ingest.load(copy.deepcopy(capture), self.dsn)

    def standing(self, native):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.refresh_differences(conn), [])
            row = conn.execute("SELECT standing, reason, attempts FROM refresh_standing WHERE native_id=%s", (native,)).fetchone()
        return row and tuple(row.values())

    def lines(self):
        with db.connect(self.dsn) as conn:
            return conn.execute("SELECT * FROM funding_line WHERE award_id=%s ORDER BY id", (AWARD,)).fetchall()

    def test_a_refused_refresh_keeps_the_valid_record_and_a_later_one_clears_it(self):
        before = self.lines()
        self.assertIsNone(self.standing(AWARD))
        self.load(funding(synthetic._unclear))
        self.assertEqual(self.standing(AWARD), ("earlier_snapshot", "award_control_unclear", 1))
        self.assertEqual(self.lines(), before)
        self.load(funding(synthetic._unclear, T(2)))
        self.assertEqual(self.standing(AWARD)[2], 2)
        counts = self.load(funding(when=T(3)))
        self.assertEqual((counts["revised"], counts["inserted"]), (0, 0))  # Seen again unchanged is enough to recover.
        self.assertIsNone(self.standing(AWARD))
        self.assertEqual(self.lines(), before)
        # The refusals stay on record, and a new one counts from the recovery on.
        self.assertEqual(self.one("SELECT count(*) FROM withheld_refresh WHERE native_id=%s", (AWARD,)), 2)
        self.load(funding(synthetic._unclear, T(4)))
        self.assertEqual(self.standing(AWARD)[2], 1)

    def test_the_order_of_reading_decides_and_not_the_order_of_loading(self):
        self.load(funding(synthetic._unclear, T(5)))
        self.load(funding(when=T(4)))  # An older file, loaded late.
        self.assertEqual(self.standing(AWARD)[0], "earlier_snapshot")
        self.load(funding(when=T(5)))  # Nothing says which of two readings at one moment came last.
        self.assertEqual(self.standing(AWARD)[0], "earlier_snapshot")
        self.load(funding(when=T(6)))
        self.load(funding(synthetic._unclear, T(3)))
        self.assertIsNone(self.standing(AWARD))

    def test_loading_a_file_twice_is_one_attempt(self):
        for _ in range(2):
            self.load(funding(synthetic._unclear))
        self.assertEqual(self.standing(AWARD)[2], 1)

    def test_windows_recover_through_a_longer_listing(self):
        name = f"{UEI}:2024-01-01:2024-03-31"
        actions = "SELECT count(*) FROM contract_action WHERE recipient_uei=%s"
        before = self.one(actions, (UEI,))
        self.load(window(miscounted))
        self.assertEqual((self.standing(name), self.one(actions, (UEI,))), (("earlier_snapshot", "search_count_differs", 1), before))
        self.load(window(when=T(2), end=date(2024, 3, 1)))
        self.assertEqual(self.standing(name)[0], "earlier_snapshot")  # Part of the dates is not enough.
        self.load(window(when=T(3), end=date(2024, 4, 1)))
        self.assertIsNone(self.standing(name))

    def test_a_record_never_accepted_says_so(self):
        capture = later(recipients.capture_families([("TESTUEI00101", 2024)], synthetic._unclear))
        self.load(capture)
        self.assertEqual(self.standing("TESTUEI00101:2024"), ("never_loaded", "family_total_differs", 1))
        self.assertEqual(self.one("SELECT count(*) FROM organization_refresh WHERE native_id='TESTUEI00101:2024'"), 0)  # Not approved, not shown.

    def test_a_possible_person_leaves_no_name_unless_already_in_use(self):
        def person(url, body=None):
            page = json.loads(synthetic._families(url, body))
            if "business_types" in page:
                page["business_types"] = ["individuals"]
            return json.dumps(page).encode()
        for uei, kept in (("TESTUEI00777", None), (UEI, ("earlier_snapshot", "organization_status_unresolved", 1))):
            capture = later(recipients.capture_profiles([uei], person))
            self.assertEqual(len(capture["withheld"]), 1)
            self.load(capture)
            self.assertEqual(self.standing(uei), kept)

    def test_a_file_cannot_doubt_what_it_never_asked_for(self):
        good = funding(synthetic._unclear)
        for change in (dict(native_id="CONT_AWD_SIM_1_2024"), dict(type="lda_filing"), dict(page=99), dict(reason="Free text <b>")):
            capture = copy.deepcopy(good)
            capture["withheld"][0].update(change)
            with self.assertRaises((ValueError, psycopg.Error)):
                self.load(capture)
        both = funding()
        both["withheld"] = [dict(type="award_funding", native_id=AWARD, reason="award_control_unclear", page=0)]
        with self.assertRaisesRegex(ValueError, "both withheld and given"):
            self.load(both)
        self.assertIsNone(self.standing(AWARD))
        old = funding(when=T(2))
        del old["withheld"]
        self.load(old)  # Captures made before this was kept still load.

    def test_refusals_are_append_only_and_leave_totals_alone(self):
        before = self.client.get("/api/organizations?year=2024").json()
        for capture in (funding(synthetic._unclear), family(synthetic._unclear), window(miscounted)):
            self.load(capture)
        self.assertEqual(self.client.get("/api/organizations?year=2024").json(), before)
        for statement in ("DELETE FROM withheld_refresh", "UPDATE withheld_refresh SET reason='x'"):
            with self.assertRaises(psycopg.Error), db.connect(self.dsn) as conn:
                conn.execute(statement)

    def test_api_marks_what_is_shown_from_an_earlier_reading(self):
        year = self.one("SELECT max(fiscal_year) FROM funding_line WHERE award_id=%s", (AWARD,))

        def seen():
            funds = self.client.get(f"/api/organizations/{self.org}/funding", params=dict(fiscal_year=year)).json()["coverage"]["not_refreshed"]
            listed = self.client.get(f"/api/organizations/{self.org}/recipients", params=dict(year=2024)).json()["recipients"][0]["refresh_withheld_at"]
            return funds, listed, self.client.get(f"/api/organizations/{self.org}/refreshes").json()["refreshes"]
        self.assertEqual(seen(), (0, None, []))
        self.load(funding(synthetic._unclear))
        self.load(family(synthetic._unclear))
        funds, listed, found = seen()
        self.assertEqual((funds, listed[:10]), (1, "2100-01-01"))
        self.assertEqual({(r["record_type"], r["native_id"], r["standing"]) for r in found},
                         {("award_funding", AWARD, "earlier_snapshot"), ("recipient_family", FAMILY, "earlier_snapshot")})
        self.assertFalse(any("amount" in k or "obligation" in k for r in found for k in r))
        self.load(funding(when=T(2)))
        self.load(family(when=T(2)))
        self.assertEqual(seen(), (0, None, []))
        self.assertEqual(self.client.get("/api/organizations/nobody/refreshes").status_code, 404)

    def test_part_year_approval_hides_the_family(self):
        self.load(family(synthetic._unclear))
        self.assertEqual(self.one("SELECT count(*) FROM organization_refresh WHERE native_id=%s", (FAMILY,)), 1)
        with db.connect(self.dsn) as conn:
            review = conn.execute("SELECT review_id FROM approved_mapping WHERE identifier=%s", (UEI,)).fetchone()["review_id"]
            why = dict(reviewer=synthetic.REVIEWER, evidence_url="https://example.invalid/x", rationale="Fictional decision for a test.")
            entities.revoke(conn, review, **why)
            entities.decide(conn, scheme="uei", identifier=UEI, org_id=self.org, decision="approved", relation="same_entity",
                            valid_from=date(2024, 2, 1), valid_to=date(2025, 12, 31), **why)
        self.assertEqual(self.one("SELECT count(*) FROM organization_refresh WHERE native_id=%s", (FAMILY,)), 0)

    def test_review_queues_say_which_evidence_was_not_refreshed(self):
        def said(*args):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main(list(args))
            return out.getvalue()
        with db.connect(self.dsn) as conn:
            self.assertTrue(all(r["awards_not_refreshed"] == 0 or r["fund_code"] == "XA" or r["fund_code"] == "Q" for r in laws.queue(conn)))

        def short(url, body=None):
            page = json.loads(synthetic._laws(url, body))
            if url == laws.ACCOUNTS:
                page["totals"]["obligation"] += 1
            return json.dumps(page).encode()
        self.load(later(laws.capture_codes(["XC", "XA"], short)))
        with db.connect(self.dsn) as conn:
            self.assertTrue(all(r["listing_not_refreshed"] for r in laws.queue(conn) if r["fund_code"] in ("XA", "XC")))
            self.assertEqual(reconcile.law_differences(conn), [])
        self.load(later(recipients.capture_families([("TESTUEI00101", 2024)], synthetic._unclear)))
        with patch.dict("os.environ", FISCALIQ_DATABASE_URL=self.dsn):
            self.assertIn("newest reading refused for 1 records", said("queue"))
            listed = said("refreshes")
            self.assertEqual(said("reconcile").strip(), "Reconciled")
        self.assertIn("fund_code_listing\tXA\tlisting_total_differs\tearlier_snapshot", listed)
        self.assertIn("TESTUEI00101:2024\tfamily_total_differs\tnever_loaded", listed)

    def test_the_capture_command_names_what_it_withheld(self):
        with TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as out:
            cli._write(funding(synthetic._unclear), folder, "x")
            self.assertEqual(len(list(Path(folder).iterdir())), 1)
        self.assertIn(f"withheld: award_funding {AWARD} (award_control_unclear)", out.getvalue())


class ProductionTests(ReviewerCase):
    def test_reviewers_can_read_refusals_and_fixtures_stay_out(self):
        capture = recipients.capture_families([(UEI, 2024)], synthetic._unclear)
        ingest.load(capture, self.dsn)
        self.assertEqual(self.as_reviewer(lambda conn: conn.execute("SELECT count(*) AS n FROM refresh_standing").fetchone()["n"]), 1)
        with self.assertRaises(psycopg.Error):
            ingest.load(family(synthetic._unclear), self.dsn)


del ApiCase, ReviewerCase
