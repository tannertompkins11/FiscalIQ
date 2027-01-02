"""Links from an enacted law to a federal account and an award. Fictional records only."""
from decimal import Decimal
import json
from unittest import TestCase

from fastapi.testclient import TestClient
import psycopg

from fiscaliq import db, ingest, laws, reconcile, spending, synthetic
from fiscaliq.api import app
from fiscaliq.records import AwardFunding, revision
from .support import DatabaseCase
from .test_reviewers import ReviewerCase
from .test_api import ApiCase
from .test_database import URL
from .test_funding import AWARD, by_type, edited

LINK = dict(fund_code="XA", law_id="118-9901", federal_account="999-0002")


def changed(change):
    def transport(url, body=None):
        page = json.loads(synthetic._laws(url, body), parse_float=Decimal)
        change(url, page)
        return json.dumps(page, default=str).encode()
    return transport


def later(capture, when="2100-01-01T00:00:00+00:00"):
    for page in capture["pages"]:
        page["retrieved_at"] = when
    return synthetic._mark(capture)


class CaptureTests(TestCase):
    def codes(self, change=lambda url, page: None, codes=("XA",)):
        return laws.capture_codes(codes, changed(change))

    def test_a_code_may_name_one_law_several_or_none(self):
        found = {r["fund_code"]: [law["law_id"] for law in r["laws"]] for r in by_type(self.codes(), "fund_code")}
        self.assertEqual(found, {"XA": ["118-9901"], "XB": ["118-9901", "119-9901"], "XC": ["119-9902"], "Q": []})

    def test_accounts_are_only_listed_for_a_code_with_one_law(self):
        capture = self.codes(codes=("XA", "XB", "Q"))
        self.assertEqual([r["fund_code"] for r in by_type(capture, "fund_code_listing")], ["XA"])
        self.assertEqual(capture["excluded"], {"code_does_not_name_one_law": 2})
        self.assertNotIn("outlay", json.dumps(capture["records"]))

    def test_availability_years_and_transfer_accounts(self):
        def change(url, page):
            if "results" in page:
                page["results"][0]["children"][0]["code"] = "070-999-2024/2025-0001-000"
        lines = by_type(self.codes(change), "fund_code_listing")[0]["accounts"]
        self.assertEqual({(a["federal_account"], a["first_year"], a["last_year"]) for a in lines},
                         {("999-0001", 2024, 2025), ("999-0002", None, None), ("999-0003", None, None)})

    def test_inconsistent_code_lists_are_rejected(self):
        def code(edit):
            return lambda url, page: edit(next(c for c in page["codes"] if c["code"] == "XB")) if "codes" in page else None
        for change in (code(lambda c: c.update(title="One title")), code(lambda c: c.update(urls=None)),
                       code(lambda c: c["urls"].reverse()), code(lambda c: c.update(public_law="Emergency P.L. 118-9901|Unclear")),
                       code(lambda c: c["urls"].__setitem__(0, "https://example.com/PLAW-118publ9901/x")),
                       lambda url, page: page["codes"].append(page["codes"][0]) if "codes" in page else None):
            with self.assertRaises(ValueError):
                self.codes(change)

    def test_incomplete_listings_are_rejected(self):
        def listing(edit):
            return lambda url, page: edit(page) if "results" in page else None
        for change in (listing(lambda p: p["results"].pop()), listing(lambda p: p["results"][0].update(code="999-0009")),
                       listing(lambda p: p["results"][0].update(children=[])), listing(lambda p: p["results"].append(p["results"][0]))):
            with self.assertRaises(ValueError):
                self.codes(change)
        # Amounts that do not add up leave the listing out by name.
        capture = self.codes(listing(lambda p: p["results"][0]["children"][0].update(obligation=1)))
        self.assertEqual((by_type(capture, "fund_code_listing"), [(w["type"], w["native_id"], w["reason"]) for w in capture["withheld"]]),
                         ([], [("fund_code_listing", "XA", "listing_total_differs")]))
        # They are checked again when the file is loaded.
        capture = self.codes()
        by_type(capture, "fund_code_listing")[0]["accounts"][0]["obligated"] = "1.00"
        with self.assertRaises(ValueError):
            ingest._validate(capture)

    def test_enactment_must_be_stated_by_congress(self):
        def bill(url, page):
            if "bill" in page:
                page["bill"]["laws"] = []

        def undated(url, page):
            if "actions" in page:
                page["actions"][0]["text"] = "Presented to President."

        def other_law(url, page):
            if "actions" in page:
                page["actions"][0]["text"] = "Became Public Law No: 118-99011."
        self.assertEqual(by_type(laws.capture_laws(["118-9901"], synthetic._laws), "enacted_law")[0]["enacted_on"], "2023-05-20")
        for change in (bill, undated, other_law):
            with self.assertRaises(ValueError):
                laws.capture_laws(["118-9901"], changed(change))
        for bad in ("117-hr-1", "PL 117-58", ""):
            with self.assertRaises(ValueError):
                laws.capture_laws([bad], synthetic._laws)

    def test_older_captures_keep_their_revision(self):
        # The hash this record had before fund codes were captured.
        line = dict(federal_account="999-0001", account_title="T", program_activity_code=None, program_activity_name=None,
                    fiscal_year=2024, fiscal_period=1, obligation="1.00")
        old = AwardFunding(award_id="A", recipient_uei="TESTUEI00001", total_obligation="1", account_obligation="1", lines=[line])
        self.assertEqual(revision(old), "40d294b328b833f9a0ba1f2f563535b41ed30aaf0aa557857f9771b347027b77")
        old.lines[0].fund_code = "XA"
        self.assertNotEqual(revision(old), "40d294b328b833f9a0ba1f2f563535b41ed30aaf0aa557857f9771b347027b77")


class LinkTests(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app))

    def get(self, path, status=200, **params):
        response = self.client.get("/api/" + path, params=params)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def decide(self, **changes):
        with db.connect(self.dsn) as conn:
            return laws.decide(conn, **{**LINK, **dict(decision="approved", reviewer="Fictional Reviewer", evidence_url=URL,
                                                      locator="Section 1", rationale="Fictional decision"), **changes})

    def linked(self):
        """Linked lines, after confirming that the independent calculation agrees."""
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.law_differences(conn), [])
        return self.one("SELECT count(*) FROM law_funding_line WHERE status='linked'")

    def statuses(self, org, year):
        return {s["status"]: Decimal(s["obligation"]) for s in self.get(f"organizations/{org}/laws", fiscal_year=year)["status"]}

    def test_linked_amounts_and_everything_held_out(self):
        first, second, _ = synthetic._actions(1, 2024)
        result = self.get("organizations/meridian-vale/laws", fiscal_year=2024)
        row, = result["laws"]
        self.assertEqual((row["law_id"], row["fund_code"], row["federal_account"], Decimal(row["obligation"]), row["enacted_on"]),
                         ("118-9901", "XA", "999-0002", first + second, "2023-05-20"))
        self.assertTrue(row["locator"] and row["text_url"].startswith("https://example.invalid/"))
        self.assertEqual(self.statuses("meridian-vale", 2024), {"linked": first + second, "no_law_named": synthetic._actions(1, 2023)[2]})
        self.assertEqual(set(self.statuses("arcwell-union", 2024)), {"awaiting_review", "no_law_named"})
        self.assertGreater(self.linked(), 0)

    def test_status_rows_add_up_to_account_funding(self):
        for org in ("meridian-vale", "arcwell-union", "everfield-north"):
            accounts = self.get(f"organizations/{org}/funding", fiscal_year=2024)["accounts"]
            self.assertEqual(sum(self.statuses(org, 2024).values()), sum(Decimal(a["obligation"]) for a in accounts))

    def test_money_reported_before_enactment_is_not_linked(self):
        first, second, _ = synthetic._actions(1, 2023)
        self.assertEqual(self.statuses("meridian-vale", 2023), {"outside_period": first, "linked": second})

    def test_ambiguous_and_unverified_laws_are_never_linked(self):
        rows = self.one("SELECT array_agg(DISTINCT fund_code||':'||status) FROM law_funding_line WHERE fund_code IN ('XB','XC') OR fund_code IS NULL")
        self.assertEqual(set(rows) - {None}, {"XB:ambiguous_law", "XC:law_not_verified"})
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "law_not_verified"):
            self.decide(fund_code="XC", law_id="119-9902")
        with self.assertRaisesRegex(ValueError, "No source record"):
            self.decide(fund_code="XB")  # No listing exists for a code that names two laws.

    def test_ambiguity_found_later_removes_an_approved_link(self):
        def second(url, page):
            for code in page.get("codes", []):
                if code["code"] == "XA":
                    code.update(next(dict(c, code="XA") for c in page["codes"] if c["code"] == "XB"))
        self.assertGreater(self.linked(), 0)
        ingest.load(later(laws.capture_codes([], changed(second))), self.dsn)
        self.assertEqual(self.linked(), 0)

    def test_accounts_missing_from_the_listing_are_not_linked(self):
        def drop(url, page):
            if "results" in page:
                gone = page["results"].pop(1)
                page["page_metadata"]["total"] -= 1
                for field in ("obligation", "total_budgetary_resources"):
                    page["totals"][field] -= gone[field]
        ingest.load(later(laws.capture_codes(["XA"], changed(drop))), self.dsn)
        self.assertEqual(self.linked(), 0)
        self.assertIn("account_not_listed", self.statuses("meridian-vale", 2024))

    def test_account_that_opens_later_cannot_have_funded_the_award(self):
        def opens(url, page):
            for row in page.get("results", []):
                row["children"][0]["code"] = row["children"][0]["code"].replace("-X-", "-2025/2026-")
        ingest.load(later(laws.capture_codes(["XA"], changed(opens))), self.dsn)
        self.assertIn("review_outdated", self.statuses("meridian-vale", 2024))
        self.decide()
        self.assertIn("outside_period", self.statuses("meridian-vale", 2024))
        self.assertIn("linked", self.statuses("meridian-vale", 2025))
        self.linked()

    def test_award_totals_per_code_must_match_the_lines(self):
        def shift(url, page):
            for row in page.get("account_obligations_by_defc", []):
                row["amount"] += 1
        ingest.load(later(spending.capture_funding([AWARD], edited(shift))), self.dsn)
        self.assertIn("code_mismatch", self.statuses("meridian-vale", 2024))
        self.linked()

    def test_review_is_reopened_when_its_evidence_changes(self):
        def rename(url, page):
            if "bill" in page:
                page["bill"].update(title="Renamed Act", updateDateIncludingText="2030-01-01T00:00:00Z")
        ingest.load(synthetic._mark(laws.capture_laws(["118-9901"], changed(rename))), self.dsn)
        self.assertEqual(self.linked(), 0)
        self.assertIn("review_outdated", self.statuses("meridian-vale", 2024))
        self.decide()
        self.assertGreater(self.linked(), 0)

    def test_decisions(self):
        self.decide(decision="withdrawn", locator=None)
        self.assertEqual(self.linked(), 0)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "no approval"):
            self.decide(decision="withdrawn")
        self.decide(decision="rejected", locator=None)
        self.assertIn("rejected", self.statuses("meridian-vale", 2024))
        with db.connect(self.dsn) as conn:
            self.assertEqual({(r["fund_code"], r["federal_account"]) for r in laws.queue(conn)}, {("XA", "999-0003")})
        for bad in (dict(locator=None), dict(evidence_url="https://www.govinfo.gov/x"), dict(rationale="short"), dict(reviewer="GPT Bot")):
            with self.assertRaises((psycopg.Error, ValueError)):
                self.decide(**bad)
        for statement in ("UPDATE law_link_review SET locator='other'", "DELETE FROM law_link_review"):
            with self.assertRaises(psycopg.errors.RaiseException), db.connect(self.dsn) as conn:
                conn.execute(statement)

    def test_graph_and_evidence(self):
        graph = self.get("graph", type="law", id="118-9901", year=2024)
        self.assertEqual({(e["src_type"], e["dst_type"], e["kind"]) for e in graph["edges"]},
                         {("bill", "law", "became_law"), ("law", "federal_account", "law_account"), ("award", "law", "law_funding"),
                          ("law", "federal_account", "appropriation")})
        self.assertNotIn("999-0003", {n["id"] for n in graph["nodes"]})  # Never reviewed.
        ends = ("src_type", "src_id", "dst_type", "dst_id", "kind")
        account = next(e for e in graph["edges"] if e["kind"] == "law_account")
        self.assertIsNone(account["amount"])  # Cumulative, so it must not appear under a year.
        proof, = self.get("evidence", year=2024, **{k: account[k] for k in ends})
        self.assertTrue(proof["locator"] and proof["text_url"] and proof["payload_sha256"] and proof["decided_at"])
        self.assertNotIn("Fictional Reviewer", json.dumps(proof))
        award = next(e for e in graph["edges"] if e["kind"] == "law_funding")
        self.assertIn("does not show why", self.get("evidence", year=2024, **{k: award[k] for k in ends})[0]["rationale"])

    def test_pandas_catches_a_link_that_ignores_dates(self):
        with db.connect(self.dsn) as conn:
            self.assertTrue(reconcile.law_funding(conn))
            conn.execute("UPDATE enacted_law SET enacted_on='2024-04-01'")
            self.assertEqual(reconcile.law_differences(conn), [])
            conn.execute("""CREATE OR REPLACE VIEW organization_law_funding AS SELECT org_id, fiscal_year, law_id, fund_code, federal_account,
                ''::text AS law_title, ''::text AS designation, enacted_on, ''::text AS account_title, ''::text AS text_url, ''::text AS locator,
                1::bigint AS awards, sum(obligation) AS obligation FROM law_funding_line WHERE status IN ('linked','outside_period') GROUP BY 1,2,3,4,5,8""")
            self.assertTrue(reconcile.law_differences(conn))

    def test_account_total_is_dropped_once_the_source_stops_reporting_it(self):
        def missing(url, page):
            if "children" in page:
                page["total_obligated_amount"] = None
        path = "organizations/meridian-vale/funding"
        self.assertIsNotNone(self.get(path, fiscal_year=2024)["accounts"][0]["account_share"])
        ingest.load(later(spending.capture_funding([AWARD], edited(missing))), self.dsn)
        account = self.get(path, fiscal_year=2024)["accounts"][0]
        self.assertIsNone(account["account_share"])
        self.assertGreater(Decimal(account["obligation"]), 0)  # The award's own lines still stand.
        ingest.load(later(spending.capture_funding([AWARD], synthetic._awards), "2101-01-01T00:00:00+00:00"), self.dsn)
        self.assertIsNotNone(self.get(path, fiscal_year=2024)["accounts"][0]["account_share"])


class ProductionTests(ReviewerCase):


    def test_official_text_is_required_and_nothing_is_linked_without_review(self):
        ingest.load(laws.capture_codes(["XA"], synthetic._laws), self.dsn)
        ingest.load(laws.capture_laws(["118-9901"], synthetic._laws), self.dsn)
        self.assertEqual(self.one("SELECT array_agg(DISTINCT status) FROM law_account_link"), ["awaiting_review"])
        self.assertEqual(self.one("SELECT count(*) FROM graph_record WHERE kind='law_account'"), 0)

        def approve(url):
            def submit(conn):
                laws.decide(conn, **LINK, decision="approved", reviewer="Fictional Person", locator="Section 1",
                            evidence_url=url, rationale="Fictional decision")
            self.as_reviewer(submit)

        for url in (URL, "https://example.com/", "https://www.govinfo.gov.example.com/"):
            with self.assertRaisesRegex(psycopg.errors.RaiseException, "official"):
                approve(url)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "official"):
            approve("https://www.govinfo.gov/content/pkg/x")
        approve("https://www.govinfo.gov/content/pkg/PLAW-118publ9901/pdf/PLAW-118publ9901.pdf")
        self.assertEqual(self.one("SELECT count(*) FROM graph_record WHERE kind='law_account'"), 1)
