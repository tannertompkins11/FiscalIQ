"""Paginated evidence behind quarterly totals, citation basis and related bills. Fictional records only."""
from datetime import date
from decimal import Decimal
import json
import random
from unittest import TestCase

from fastapi.testclient import TestClient
import psycopg
from pydantic import ValidationError

from fiscaliq import congress, db, entities, ingest, lda, reconcile, spending, synthetic
from fiscaliq.api import app
from fiscaliq.records import FundingLine
from fiscaliq.transport import SourceError
from .test_api import ApiCase
from .test_database import URL
from .test_funding import AWARD, by_type, edited
from .test_laws import later

ORG, LAW, QUARTER = "meridian-vale", "118-9901", "2024-04-01"


def money_lines(*amounts, account="999-0002", period=9, year=2024, code="XA", activity=None):
    """One source row per amount. Rows with the same activity are added into one line when captured."""
    return [dict(transaction_obligated_amount=a, gross_outlay_amount=None, federal_account=account, account_title=f"Simulated Account {account[-1]}",
                 program_activity_code=activity or f"{i:04}", program_activity_name="SIMULATED OPERATIONS", reporting_fiscal_year=year,
                 reporting_fiscal_month=period, disaster_emergency_fund_code=code) for i, a in enumerate(amounts)]


class LineCase(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app))

    def get(self, path="", status=200, org=ORG, law=LAW, **params):
        response = self.client.get(f"/api/organizations/{org}/chains" + (f"/{law}{path}" if law else ""), params=params)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def refund(self, award, rows, when="2100-01-01T00:00:00+00:00", stated=None):
        """Replace one award's funding lines through the real connector and loader."""
        def change(url, page):
            if url == spending.FUNDING:
                page["results"] = rows
            elif "total_account_obligation" in page:
                tagged = {}
                for r in rows:
                    if r["disaster_emergency_fund_code"]:
                        tagged[r["disaster_emergency_fund_code"]] = tagged.get(r["disaster_emergency_fund_code"], 0) + Decimal(str(r["transaction_obligated_amount"]))
                page["account_obligations_by_defc"] = [dict(code=c, amount=str(v)) for c, v in tagged.items()]
                page["total_account_obligation"] = str(stated or sum(Decimal(str(r["transaction_obligated_amount"])) for r in rows))
        return ingest.load(later(spending.capture_funding([award], edited(change)), when), self.dsn)

    def pages(self, limit, show="counted", quarter=QUARTER, **where):
        found, version = [], None
        while True:
            part = self.get("/lines", quarter=quarter, show=show, limit=limit, offset=len(found), **(dict(version=version) if version else {}), **where)
            version = part["version"]
            found += part["lines"]
            if len(found) >= part["total"]["lines"]:
                return part, found
            self.assertEqual(len(part["lines"]), limit)

    def proven(self, limit=3, quarter=QUARTER, **where):
        """Every page adds up to the timeline, the page totals and the independent calculation."""
        last, lines = self.pages(limit, quarter=quarter, **where)
        point = next(q for q in self.get(**where)["timeline"] if q["quarter_start"] == quarter)
        total = sum(Decimal(r["obligation"]) for r in lines)
        self.assertEqual([r["position"] for r in lines], list(range(1, len(lines) + 1)))
        self.assertEqual({total}, {Decimal(point["obligation"]), Decimal(last["total"]["obligation"]), Decimal(lines[-1]["running"])})
        if last["total"]["unrecorded_lines"]:
            self.assertEqual((last["total"]["increases"], last["total"]["decreases"]), (None, None))
        else:
            self.assertEqual(Decimal(last["total"]["increases"]) + Decimal(last["total"]["decreases"]), total)
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.quarter_differences(conn), [])
            self.assertEqual(reconcile.law_quarters(conn)[where.get("org", ORG), where.get("law", LAW), date.fromisoformat(quarter)], (len(lines), total * 100))
        return lines


class QuarterLineTests(LineCase):
    def test_every_seeded_quarter_is_proven(self):
        checked = 0
        with db.connect(self.dsn) as conn:
            quarters = list(reconcile.law_quarters(conn))
        for org, law, quarter in quarters:
            self.proven(org=org, law=law, quarter=str(quarter))
            checked += 1
        self.assertGreater(checked, 5)

    def test_signed_lines_across_pages(self):
        rng = random.Random(7)
        amounts = [rng.randint(-10**13, 10**13) / 100 for _ in range(23)] + ["-0.01", "0.02", "9999999999999.99", "-9999999999999.99"]
        self.refund(AWARD, money_lines(*map(str, amounts)))
        found = [self.proven(limit) for limit in (1, 4, 27, 200)]
        self.assertTrue(all(f == found[0] for f in found))
        self.assertEqual(sorted(Decimal(r["obligation"]) for r in found[0]), sorted(Decimal(str(a)) for a in amounts))

    def test_reversal_to_zero_is_not_a_missing_total(self):
        self.refund(AWARD, money_lines("50.10", "-50.10"))
        lines = self.proven(1)
        self.assertEqual((len(lines), lines[-1]["running"]), (2, "0.00"))
        self.assertEqual(self.get("/lines", quarter=QUARTER)["total"]["obligation"], "0.00")

    def test_a_net_line_shows_the_rows_and_reversals_inside_it(self):
        self.refund(AWARD, money_lines("10.00", "10.00", "-4.00", activity="0002") + money_lines("-1.00", activity="0003"))
        lines, total = self.proven(1), self.get("/lines", quarter=QUARTER)["total"]
        self.assertEqual([(r["obligation"], r["source_rows"], r["source_reductions"]) for r in lines], [("16.00", 3, "-4.00"), ("-1.00", 1, "-1.00")])
        self.assertEqual((total["source_rows"], total["increases"], total["decreases"], total["obligation"]), (4, "20.00", "-5.00", "15.00"))

    def test_older_captures_do_not_claim_a_row_count(self):
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE award_funding_line SET source_rows=NULL, source_reductions=NULL")
        total = self.get("/lines", quarter=QUARTER)["total"]
        self.assertEqual((total["source_rows"], total["increases"], total["decreases"], total["recorded"]), (None, None, None, None))
        self.proven()

    def test_mixed_captures_preserve_net_without_a_gross_split(self):
        self.refund(AWARD, money_lines("10.00", "-3.00", activity="0001") + money_lines("-7.00", activity="0002"))
        with db.connect(self.dsn) as conn:
            conn.execute("""UPDATE award_funding_line SET source_rows=NULL, source_reductions=NULL
                            WHERE award_id=%s AND program_activity_code='0001'""", (AWARD,))
        lines = self.proven(1)
        self.assertEqual([r["source_reductions"] for r in lines], [None, "-7.00"])
        self.assertEqual(lines[-1]["running"], "0.00")
        part = self.get("/lines", quarter=QUARTER, limit=1, offset=1)
        for key in ("total", "counted"):
            total = part[key]
            self.assertEqual((total["source_rows"], total["increases"], total["decreases"]), (None, None, None))

    def test_invalid_source_splits_fail_in_model_and_database(self):
        for net, count, reductions in [(-5, 2, -4), (5, 2, 1), (5, 1, -1), (0, 1, -1), (-5, 1, -6),
                                       (5, None, 0), (5, 1, None), (5, 0, 0)]:
            with self.subTest(net=net, count=count, reductions=reductions):
                with self.assertRaises(ValidationError):
                    FundingLine(federal_account="999-0002", account_title="Simulated", program_activity_code=None,
                                program_activity_name=None, fiscal_year=2024, fiscal_period=9, obligation=net,
                                source_rows=count, source_reductions=reductions)
                with db.connect(self.dsn) as conn, self.assertRaises(psycopg.errors.CheckViolation), conn.transaction():
                    conn.execute("""UPDATE award_funding_line SET obligation=%s, source_rows=%s, source_reductions=%s
                                    WHERE award_id=%s""", (net, count, reductions, AWARD))

    def test_accounts_shared_by_awards_and_awards_with_several_accounts(self):
        # A second award of the same organization uses the same account, and one award uses two.
        self.refund(AWARD, money_lines("100.00", "-30.00") + money_lines("7.00", account="999-0001"))
        self.refund("CONT_AWD_SIM_1_2023", money_lines("5.00", "-1.00"))
        lines = self.proven(2)
        self.assertEqual({(r["award_id"], r["federal_account"]) for r in lines},
                         {(AWARD, "999-0002"), (AWARD, "999-0001"), ("CONT_AWD_SIM_1_2023", "999-0002")})
        self.assertEqual(lines[-1]["running"], "81.00")
        by_account = {f["federal_account"]: (f["awards"], f["obligation"]) for f in self.get()["funding"] if f["period_end"] == "2024-06-30"}
        self.assertEqual(by_account, {"999-0002": (2, "74.00"), "999-0001": (1, "7.00")})
        # Another organization on the same account keeps its own lines.
        self.assertNotIn(AWARD, {r["award_id"] for r in self.proven(org=self.other())})

    def other(self):
        return self.one("SELECT org_id FROM law_line_standing WHERE standing='linked' AND org_id<>%s AND quarter_start=%s LIMIT 1", (ORG, QUARTER))

    def test_quarter_boundaries(self):
        # Fiscal periods 6, 9 and 12 close calendar quarters 1, 2 and 3; period 1 opens the fourth.
        self.refund(AWARD, [r for p, a in ((6, "1.00"), (7, "2.00"), (9, "4.00"), (10, "8.00"), (12, "16.00")) for r in money_lines(a, period=p)]
                    + money_lines("32.00", period=1, year=2025))
        for quarter, want in (("2024-01-01", "1.00"), (QUARTER, "6.00"), ("2024-07-01", "24.00"), ("2024-10-01", "32.00")):
            self.assertEqual(self.proven(quarter=quarter)[-1]["running"], want)

    def test_withdrawn_award_moves_from_the_total_to_the_left_out_lines(self):
        before = self.proven()
        year = date(2024, 1, 1)
        def drop(url, page):
            if url == spending.SEARCH:
                page["results"] = []
        for start, end in ((year, date(2024, 3, 31)), (date(2024, 4, 1), date(2024, 6, 30)), (date(2024, 10, 1), date(2024, 12, 31))):
            ingest.load(later(spending.capture_window("TESTUEI00001", start, end, edited(drop))), self.dsn)
        part = self.get("/lines", quarter=QUARTER)
        self.assertEqual((part["lines"], part["total"]["obligation"], part["counted"]["lines"]), ([], None, 0))
        self.assertEqual([(h["standing"], h["lines"], h["obligation"]) for h in part["held"]], [("no_current_action", 1, before[-1]["running"])])
        point = next(q for q in self.get()["timeline"] if q["quarter_start"] == QUARTER)
        self.assertEqual((point["obligation"], point["held_lines"]), (None, 1))
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.quarter_differences(conn), [])

    def test_every_other_reason_is_named_and_never_counted(self):
        # The source listing itself cannot be reconciled.
        self.refund(AWARD, money_lines("5.00"), stated="6.00")
        self.assertEqual(self.reasons(), {"award_unreconciled"})
        # A contested award record.
        self.refund(AWARD, money_lines("9.00"))
        self.assertEqual(self.reasons(), {"funding_contested"})
        self.assertEqual(self.reasons(quarter="2023-01-01"), {"outside_period"})
        held, lines = self.pages(1, "held", quarter="2023-01-01")
        self.assertEqual(lines[-1]["running"], held["held"][0]["obligation"])
        self.assertIsNone(lines[0]["locator"])

    def reasons(self, quarter=QUARTER):
        part = self.get("/lines", quarter=quarter, show="held")
        self.assertEqual(part["counted"]["obligation"], None)
        return {r["standing"] for r in part["lines"]}

    def test_mapping_dates_limit_the_lines(self):
        with db.connect(self.dsn) as conn:
            old = conn.execute("SELECT review_id FROM approved_mapping WHERE identifier='TESTUEI00001'").fetchone()["review_id"]
            who = dict(reviewer=synthetic.REVIEWER, evidence_url=URL, rationale="Fictional decision")
            entities.revoke(conn, old, **who)
            entities.decide(conn, scheme="uei", identifier="TESTUEI00001", org_id=ORG, decision="approved", relation="same_entity",
                            valid_from=date(2024, 1, 1), valid_to=date(2024, 5, 31), **who)
        self.assertEqual(self.reasons(), {"outside_mapping"})
        self.proven(quarter="2024-01-01")

    def test_changed_lines_refuse_an_old_version(self):
        self.refund(AWARD, money_lines("1.00", "2.00", "3.00"))
        first = self.get("/lines", quarter=QUARTER, limit=2)
        self.get("/lines", quarter=QUARTER, limit=2, offset=2, version=first["version"])
        self.refund(AWARD, money_lines("1.00", "2.00", "4.00"), "2100-01-02T00:00:00+00:00")
        self.get("/lines", 409, quarter=QUARTER, limit=2, offset=2, version=first["version"])
        self.assertEqual(self.proven()[-1]["running"], "7.00")
        # Seeing the same content again is not a change.
        again = self.get("/lines", quarter=QUARTER)["version"]
        self.assertEqual(self.refund(AWARD, money_lines("1.00", "2.00", "4.00"), "2100-01-03T00:00:00+00:00")["revised"], 0)
        self.get("/lines", quarter=QUARTER, version=again)

    def test_all_statements_of_one_read_share_a_snapshot(self):
        with db.connect(self.dsn, read_only=True) as reader:
            before = reader.execute("SELECT sum(obligation) AS n FROM law_line_standing WHERE org_id=%s", (ORG,)).fetchone()
            self.refund(AWARD, money_lines("1.00"))
            self.assertEqual(reader.execute("SELECT sum(obligation) AS n FROM law_line_standing WHERE org_id=%s", (ORG,)).fetchone(), before)
            with self.assertRaises(psycopg.errors.ReadOnlySqlTransaction):
                reader.execute("DELETE FROM organization_alias")

    def test_all_tagged_lines_are_either_counted_or_explained(self):
        self.assertEqual(self.one("""SELECT count(*) FROM award_funding_line l JOIN award_funding f USING (award_id) JOIN fund_code_law k USING (fund_code)
            JOIN approved_mapping m ON m.scheme='uei' AND m.identifier=f.recipient_uei"""), self.one("SELECT count(*) FROM law_line_standing"))

    def test_bad_requests(self):
        for quarter in ("2024-04-02", "2024-02-01", "x"):
            self.get("/lines", 422, quarter=quarter)
        self.get("/lines", 404, quarter="2030-01-01")
        self.get("/lines", 404, quarter=QUARTER, law="118-1")
        self.assertEqual(self.get("/lines", quarter=QUARTER, offset=500)["lines"], [])


class BasisTests(LineCase):
    def report(self, text, uuid="sim-x", year=2025, quarter=1):
        """One more fictional report by the client already approved for the organization."""
        row = synthetic._filing(year, quarter, f"Q{quarter}", 1, "Meridian Vale", "Energy", text, expenses=1, firm=False)
        row.update(filing_uuid=uuid)
        row["registrant"]["id"] = 7000 + quarter
        capture = lda.capture("Meridian Vale", year, lambda url: json.dumps(dict(count=1, next=None, results=[row])).encode())
        ingest.load(later(capture), self.dsn)

    def agree(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.citation_differences(conn), [])
            self.assertEqual(reconcile.related_differences(conn), [])
            self.assertEqual(reconcile.standing_differences(conn), [])
            return reconcile.citations_by_basis(conn)

    def laws(self, citations="all", **params):
        params["citations"] = citations
        return {r["law_id"]: r for r in self.get(law=None, fiscal_year=2024, **params)["laws"]}

    def test_assumed_citations_never_enter_the_stated_counts(self):
        self.assertEqual(self.laws(citations="stated"), {})
        self.get(status=404, citations="stated")
        self.report("S. 99001 (118th Congress)", year=2024, quarter=3)
        self.assertEqual(self.agree()[ORG, LAW, True], (0, 0, 1, 0))
        both, stated = self.laws()[LAW], self.laws(citations="stated")[LAW]
        self.assertEqual((both["filings"], both["inferred_filings"], stated["filings"], stated["inferred_filings"]), (5, 4, 1, 0))
        # Money describes the law, not the reports, so it is the same on both bases.
        self.assertEqual(both["tagged_obligation"], stated["tagged_obligation"])
        detail = self.get(citations="stated")
        self.assertEqual([c["filing_id"] for c in detail["citations"]], ["sim-x"])
        self.assertEqual(sum(q["filings"] for q in detail["timeline"]), 1)
        self.get(status=422, citations="other")

    def test_bill_outcomes_follow_the_basis(self):
        def bills(basis):
            return {b["outcome"]: b["bills"] for b in self.get(law=None, fiscal_year=2024, citations=basis)["bills"]}
        self.assertEqual((bills("all"), bills("stated")), ({"enacted": 2, "not_enacted": 2}, {"not_enacted": 2}))

    def test_same_number_in_two_congresses(self):
        # In 2025 "S. 99001" may still mean the 2023 bill. In 2023 it could not mean the 2025 one.
        laws = self.laws()
        self.assertEqual((laws["118-9901"]["ambiguous_filings"], laws["119-9901"]["ambiguous_filings"]), (0, 2))
        self.assertEqual({tuple(c["doubts"]) for c in self.get(law="119-9901", citations="all")["citations"]}, {("118-s-99001",)})
        self.assertEqual({c["doubts"] for c in self.get()["citations"]}, {None})
        # Naming the Congress removes the doubt and picks one bill only.
        self.report("S. 99001 (118th Congress)", year=2025, quarter=3)
        found = self.agree()
        self.assertEqual((found[ORG, "118-9901", True], found[ORG, "119-9901", False][3]), ((0, 0, 1, 0), 2))
        self.assertNotIn((ORG, "119-9901", True), found)

    def test_an_assumed_bill_that_did_not_exist_yet_is_doubtful(self):
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE legislation SET introduced='2025-08-01' WHERE bill_id='119-s-99001'")
            conn.execute("DELETE FROM legislation WHERE bill_id='118-s-99001'")
        self.assertEqual(self.agree()[ORG, "119-9901", False][3], 1)
        self.assertEqual([c["doubts"] for c in self.get(law="119-9901", citations="all")["citations"]], [["introduced_after_the_quarter"], None])

    def test_the_chamber_is_part_of_the_number(self):
        self.report("H.R. 99001", year=2024, quarter=3)
        self.assertEqual(self.laws()[LAW]["filings"], 4)

    def test_related_bills_stay_apart_from_cited_ones(self):
        data = self.get(law=None, fiscal_year=2024, citations="all")
        related = {r["bill_id"]: r for r in data["related"]}
        self.assertEqual(set(related), {"118-hr-90001", "119-hr-90001"})
        row = related["118-hr-90001"]
        self.assertEqual((row["law_id"], row["text_in_law"], row["related_bill_id"]), (LAW, True, "118-s-99001"))
        self.assertFalse([k for k in row if "obligation" in k])
        self.assertEqual({b["outcome"]: b["bills"] for b in data["bills"]}, {"enacted": 2, "not_enacted": 2})
        self.assertEqual({b for r in data["laws"] for b in [r["bill_id"]]}, {"118-s-99001", "119-s-99001"})
        others = self.get(law=None, org="arcwell-union", fiscal_year=2024)["related"]
        self.assertEqual({r["text_in_law"] for r in others}, {False})
        self.agree()

    def test_related_law_needs_confirmed_enactment(self):
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM enacted_law WHERE law_id=%s", (LAW,))
        self.assertEqual({r["bill_id"] for r in self.get(law=None, fiscal_year=2024)["related"]}, {"119-hr-90001"})
        self.agree()

    def test_quality_conditions(self):
        with db.connect(self.dsn) as conn:
            checks = {r["id"]: r["records"] for r in conn.execute("SELECT * FROM quality_check")}
        self.assertEqual(checks["related_lists_short"], 8)
        self.assertGreater(checks["ambiguous_citations"], 0)


class RelatedCaptureTests(TestCase):
    def capture(self, change=lambda page: None, bills=("118-hr-90001",)):
        def transport(url):
            page = json.loads(synthetic._congress(url))
            change(page)
            return json.dumps(page).encode()
        return congress.capture_related(bills, transport)

    def test_lists_every_stated_relationship(self):
        record, = by_type(self.capture(), "bill_relations")
        self.assertEqual(record["stated_count"], 3)
        self.assertEqual([(r["related_bill_id"], r["relationship"], r["listed_law_id"]) for r in record["relations"]],
                         [("118-hr-90012", "Identical bill", None), ("118-s-99001", "Contained in public law", "118-9901"),
                          ("118-s-99001", "Related bill", "118-9901")])

    def test_an_empty_list_is_an_observation(self):
        record, = by_type(self.capture(lambda p: p.update(relatedBills=[], pagination=dict(count=0))), "bill_relations")
        self.assertEqual(record["relations"], [])

    def test_unusable_responses_are_rejected(self):
        for change in (lambda p: p["pagination"].update(count=1), lambda p: p.update(relatedBills=[]),
                       lambda p: p["relatedBills"][0].update(type="AMDT"), lambda p: p["relatedBills"][0].update(relationshipDetails=[]),
                       lambda p: p["pagination"].update(next="more")):
            with self.assertRaises((SourceError, KeyError)):
                self.capture(change)
        with self.assertRaises(SourceError):
            self.capture(bills=("118-hr-0",))

    def test_pages_are_followed_and_the_count_must_hold(self):
        def pages(second_count):
            def transport(url):
                page = json.loads(synthetic._congress(url))
                at = "offset=250" in url
                page.update(relatedBills=[page["relatedBills"][at]], pagination=dict(count=second_count if at else 2, **({} if at else dict(next="x"))))
                return json.dumps(page).encode()
            return transport
        record, = by_type(congress.capture_related(["118-hr-90001"], pages(2)), "bill_relations")
        self.assertEqual({r["related_bill_id"] for r in record["relations"]}, {"118-hr-90012", "118-s-99001"})
        with self.assertRaises(SourceError):
            congress.capture_related(["118-hr-90001"], pages(3))
