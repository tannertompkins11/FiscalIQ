"""Recipient names, dated corporate parents and the outside check on yearly totals. Fictional records only."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from fiscaliq import db, entities, ingest, lda, recipients, reconcile, synthetic
from fiscaliq.api import app
from fiscaliq.transport import SourceError
from .support import DatabaseCase
from .test_api import ApiCase
from .test_database import actions
from .test_funding import by_type
from .test_reviewers import ReviewerCase

LEAD, UNIT, REFUSED = "TESTUEI00001", "TESTUEI00101", "TESTUEI00102"
WHY = dict(reviewer="Fictional Reviewer", evidence_url="https://example.invalid/x", rationale="Fictional decision for a test.")


def edited(change):
    def transport(url, body=None):
        page = json.loads(synthetic._families(url, body), parse_float=Decimal)
        change(url, page, body)
        return json.dumps(page, default=str).encode()
    return transport


def families(wanted=((LEAD, 2024),), change=lambda *a: None):
    return synthetic._mark(recipients.capture_families(wanted, edited(change)))


def profiles(ueis=(UNIT,), change=lambda *a: None):
    return synthetic._mark(recipients.capture_profiles(ueis, edited(change)))


def later(capture, when="2099-01-01T00:00:00+00:00"):
    for page in capture["pages"]:
        page["retrieved_at"] = when
    return capture


class CaptureTests(TestCase):
    def test_family_adds_up_and_keeps_the_question(self):
        capture = families()
        family, = by_type(capture, "recipient_family")
        self.assertEqual({m["member_uei"] for m in family["members"]}, {LEAD, UNIT, REFUSED})
        self.assertEqual(sum(Decimal(m["obligation"]) for m in family["members"]), Decimal(family["stated_total"]))
        self.assertEqual(capture["pages"][0]["request"]["filters"]["recipient_search_text"], [LEAD])

    def test_a_cent_per_row_is_rounding_and_more_is_refused(self):
        def off(by):
            def change(url, page, body):
                if url == recipients.TOTAL:
                    page["results"][0]["aggregated_amount"] += Decimal(by)
            return change
        families(change=off("0.03"))
        for by in ("0.04", "-0.04", "1000"):
            self.withheld(families(change=off(by)), "family_total_differs")

    def withheld(self, capture, reason):
        """Nothing is recorded for the family, and the refusal names it."""
        self.assertEqual(capture["records"], [])
        self.assertEqual([(w["type"], w["native_id"], w["reason"]) for w in capture["withheld"]], [("recipient_family", f"{LEAD}:2024", reason)])

    def test_a_lost_or_repeated_row_is_refused(self):
        def lose(url, page, body):
            if url == recipients.MEMBERS:
                page["results"].pop()

        def repeat(url, page, body):
            if url == recipients.MEMBERS:
                page["results"].append(page["results"][0])

        def wrong_year(url, page, body):
            if url == recipients.TOTAL:
                page["results"][0]["time_period"]["calendar_year"] = "2023"
        self.withheld(families(change=lose), "family_total_differs")
        for change in (repeat, wrong_year):
            with self.assertRaises(SourceError):
                families(change=change)

    def test_rows_split_over_pages_and_levels(self):
        def change(url, page, body):
            if url == recipients.MEMBERS:
                rows = json.loads(synthetic._families(url, dict(body, limit=100, page=1)), parse_float=Decimal)["results"]
                rows.append(dict(rows[1], recipient_id="sim-101-P", amount=-5))
                page["results"] = rows[:2] if body["page"] == 1 else rows[2:]
                page["page_metadata"] = dict(page=body["page"], hasNext=body["page"] == 1)
            elif url == recipients.TOTAL:
                page["results"][0]["aggregated_amount"] -= 5
        with patch.object(recipients, "PER_PAGE", 2):
            family, = by_type(families(change=change), "recipient_family")
        self.assertEqual(family["source_rows"], 4)
        self.assertEqual({m["member_uei"]: m["obligation"] for m in family["members"]}[UNIT], "39999995.00")

    def test_a_row_without_identifier_is_counted_but_not_named(self):
        def change(url, page, body):
            if url == recipients.MEMBERS:
                page["results"][1].update(uei=None, name="PRIVATE NAME")
        capture = families(change=change)
        family, = by_type(capture, "recipient_family")
        self.assertEqual(family["unidentified"], "40000000.00")
        self.assertEqual(capture["excluded"], {"member_without_identifier": 1})
        self.assertNotIn("PRIVATE", json.dumps(capture))

    def test_profile_keeps_names_and_parents_only(self):
        capture = profiles()
        found, = by_type(capture, "recipient_profile")
        self.assertEqual(found["name"], "MV INSTRUMENTS LLC")
        self.assertEqual([p["parent_uei"] for p in found["parents"]], [LEAD])  # Not itself, though the source lists it.
        self.assertNotIn("DISCARDED", json.dumps(capture))

    def test_a_possible_person_is_not_kept(self):
        for types in ([], ["individuals"], ["category_business", "sole_proprietorship"]):
            capture = profiles(change=lambda url, page, body: page.update(business_types=types) if "parents" in page else None)
            self.assertEqual((capture["records"], capture["excluded"]), ([], {"organization_status_unresolved": 1}))

    def test_scope_is_bounded(self):
        for wanted in ((), [(LEAD, 2022)], [("bad", 2024)], [(LEAD, 2024)] * 0):
            with self.assertRaises(SourceError):
                families(wanted)
        with self.assertRaises(SourceError):
            families([(f"TESTUEI{n:05}", 2024) for n in range(61)])

    def test_unread_senate_numbers_are_counted(self):
        def transport(url):
            page = json.loads(synthetic._lda(url))
            page["results"][0]["lobbying_activities"][0]["description"] = "S 2226 and S. 99001, 5 S 12.5 percent"
            return json.dumps(page).encode()
        capture = lda.capture("Meridian Vale", 2024, transport)
        self.assertEqual(capture["excluded"]["possible_bill_number_not_read"], 1)
        self.assertNotIn("2226", json.dumps(capture["records"]))


class FamilyTests(DatabaseCase):
    seeded = True

    def approve(self, conn, uei, org="meridian-vale", start=date(2023, 1, 1), stop=date(2025, 12, 31)):
        return entities.decide(conn, scheme="uei", identifier=uei, org_id=org, decision="approved", relation="subsidiary",
                               valid_from=start, valid_to=stop, **WHY)

    def agree(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.family_differences(conn) + reconcile.recipient_year_differences(conn), [])

    def standing(self, uei, year=2024, org="meridian-vale"):
        return self.one("SELECT max(standing) FROM family_standing WHERE member_uei=%s AND year=%s AND org_id=%s", (uei, year, org))

    def check(self, uei=LEAD, year=2024):
        return self.one("SELECT status FROM recipient_year_check WHERE uei=%s AND year=%s", (uei, year))

    def test_standing_follows_reviews_and_no_total_moves(self):
        total = "SELECT sum(obligation) FROM contract_action"
        before = self.one(total)
        self.assertEqual([self.standing(u) for u in (LEAD, UNIT, REFUSED)], ["counted", "undecided", "rejected"])
        self.assertEqual(self.standing("TESTUEI00008", org="cobalt-strand"), "elsewhere")
        with db.connect(self.dsn) as conn:
            review = self.approve(conn, UNIT, stop=date(2024, 6, 30))
        self.assertEqual([self.standing(UNIT, y) for y in (2023, 2024, 2025)], ["counted", "part_year", "undecided"])
        self.agree()
        with db.connect(self.dsn) as conn:
            entities.revoke(conn, review, **WHY)
        self.assertEqual(self.standing(UNIT), "undecided")
        self.agree()
        self.assertEqual(self.one(total), before)

    def test_outside_total_catches_a_missing_action(self):
        self.assertEqual(self.check(), "matches")
        self.assertEqual(self.check("TESTUEI00006"), "differs")
        self.assertEqual(self.check("TESTUEI00002", 2025), "incomplete")
        with db.connect(self.dsn) as conn:
            conn.execute("""UPDATE award_action SET obligation=obligation-1 WHERE transaction_id=(SELECT min(transaction_id)
                FROM contract_action WHERE recipient_uei=%s AND extract(year FROM action_date)=2024)""", (LEAD,))
        self.assertEqual(self.check(), "differs")
        self.agree()

    def test_a_missing_window_and_a_part_year_approval_are_not_compared(self):
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM award_window WHERE recipient_uei=%s AND start_date='2024-04-01'", (LEAD,))
            review = conn.execute("SELECT review_id FROM approved_mapping WHERE identifier='TESTUEI00003'").fetchone()["review_id"]
            org = conn.execute("SELECT org_id FROM approved_mapping WHERE review_id=%s", (review,)).fetchone()["org_id"]
            entities.revoke(conn, review, **WHY)
            self.approve(conn, "TESTUEI00003", org, stop=date(2024, 6, 30))
        self.assertEqual([self.check(), self.check("TESTUEI00003")], ["incomplete", "part_year"])
        self.agree()

    def test_a_recipient_without_contracts_has_a_zero_total(self):
        capture = later(families(change=lambda url, page, body: page.update(results=[] if url == recipients.MEMBERS else [
            dict(aggregated_amount=0, time_period=dict(calendar_year="2024"))])))
        self.assertEqual(ingest.load(capture, self.dsn)["revised"], 1)
        self.assertEqual(self.one("SELECT stated FROM recipient_year_check WHERE uei=%s AND year=2024", (LEAD,)), 0)
        self.assertEqual(self.check(), "differs")
        self.agree()

    def test_a_contested_family_is_held(self):
        when = "2098-01-01T00:00:00+00:00"
        ingest.load(later(families(), when), self.dsn)
        other = later(families(change=lambda url, page, body: page["results"][0].update(
            {k: page["results"][0][k] + 5 for k in ("amount", "aggregated_amount") if k in page["results"][0]})), when)
        self.assertEqual(ingest.load(other, self.dsn)["conflict"], 1)
        self.assertEqual(self.check(), "no_total")
        self.assertIsNone(self.standing(UNIT))
        self.agree()

    def test_loading_again_changes_nothing(self):
        result = ingest.load(families(), self.dsn), ingest.load(profiles(), self.dsn)
        self.assertEqual([(r["unchanged"], r["inserted"] + r["revised"]) for r in result], [(1, 0), (1, 0)])

    def test_names_survive_a_source_without_one(self):
        name = "SELECT name FROM source_entity WHERE identifier=%s"
        ingest.load(actions(("NEW", "5.00"), recipient_uei=LEAD), self.dsn)
        self.assertEqual(self.one(name, (LEAD,)), "MERIDIAN VALE")
        # A name seen in passing on a parent's listing does not replace the recipient's own profile.
        ingest.load(later(families(change=lambda url, page, body: url == recipients.MEMBERS and page["results"][1].update(name="OTHER NAME"))), self.dsn)
        self.assertEqual(self.one(name, (UNIT,)), "MV INSTRUMENTS LLC")
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='renamed_entities'"), 0)

    def test_unrelated_names_are_proposed_through_the_stated_parent(self):
        with db.connect(self.dsn) as conn:
            row = next(r for r in entities.queue(conn) if r["identifier"] == UNIT)
            self.assertLess(row["score"], entities.THRESHOLD)
            self.assertEqual((row["org_id"], row["method"]), ("meridian-vale", "stated_parent"))
            self.assertEqual(row["features"]["links"], [dict(uei=LEAD, years=[2023, 2024, 2025])])
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM approved_mapping WHERE identifier=%s", (UNIT,)).fetchone()["n"], 0)
            self.assertNotIn(REFUSED, {r["identifier"] for r in entities.queue(conn)})

    def test_a_sold_unit_names_both_organizations(self):
        capture = families([("TESTUEI00003", 2023)], lambda url, page, body: page["results"].append(
            dict(recipient_id="sim-101-C", uei=UNIT, name="MV INSTRUMENTS LLC", amount=7)) if url == recipients.MEMBERS
            else page["results"][0].update(aggregated_amount=page["results"][0]["aggregated_amount"] + 7))
        ingest.load(later(capture), self.dsn)
        with db.connect(self.dsn) as conn:
            entities.propose(conn)
            found = {r["org_id"]: r["features"] for r in entities.queue(conn) if r["identifier"] == UNIT}
        self.assertEqual(len(found), 2)
        self.assertEqual({o: f["also"] for o, f in found.items()}, {o: sorted(set(found) - {o}) for o in found})

    def test_search_is_limited_to_approved_recipients_and_their_parents(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(recipients.searchable(conn, [LEAD, UNIT, "TESTUEI00009"], [2024]), ([(LEAD, 2024)], [UNIT, "TESTUEI00009"]))
            self.assertEqual(recipients.searchable(conn, ["TESTUEI00007"], [2024]), ([("TESTUEI00007", 2024)], []))
            self.assertEqual(recipients.searchable(conn, [], recipients.YEARS), ([], []))
            self.assertEqual(recipients.unnamed(conn), [])

    def test_a_changed_capture_is_refused(self):
        for change in (dict(stated_total="1.00"), dict(year=2025), dict(source_rows=1), dict(searched_uei=UNIT)):
            capture = deepcopy(families())
            capture["records"][0]["fields"].update(change)
            with self.assertRaises(ValidationError):
                ingest.load(capture, self.dsn)


class ProductionTests(ReviewerCase):
    def test_nothing_counts_without_an_approval(self):
        capture = families()
        for page in capture["pages"]:
            page["public_url"] = "https://api.usaspending.gov/api/v2/x"
        ingest.load(capture, self.dsn)
        for view in ("family_standing", "recipient_year_check", "graph_record", "approved_mapping"):
            self.assertEqual(self.one(f"SELECT count(*) FROM {view}"), 0)
        self.assertEqual(self.as_reviewer(lambda conn: conn.execute("SELECT count(*) AS n FROM recipient_family_member").fetchone()["n"]), 3)


class RecipientApiTests(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app))

    def test_panel_states_what_was_left_out_without_naming_it(self):
        response = self.client.get("/api/organizations/meridian-vale/recipients", params=dict(year=2024))
        body = response.json()
        self.assertEqual([(r["name"], r["status"], r["difference"]) for r in body["recipients"]], [("MERIDIAN VALE", "matches", "0.00")])
        family, = body["families"]
        self.assertEqual(next(s["obligation"] for s in family["standings"] if s["standing"] == "counted"), body["recipients"][0]["stated"])
        self.assertEqual({s["standing"]: s["recipients"] for s in family["standings"]}, dict(counted=1, undecided=1, rejected=1))
        for hidden in (UNIT, REFUSED, "INSTRUMENTS", "Valve"):
            self.assertNotIn(hidden.lower(), response.text.lower())
        self.assertEqual(self.client.get("/api/organizations/none/recipients", params=dict(year=2024)).status_code, 404)

    def test_graph_shows_a_dated_parent_between_approved_recipients_only(self):
        def edges(uei, year):
            body = self.client.get("/api/graph", params=dict(type="recipient", id=uei, year=year)).json()
            return [e for e in body["edges"] if e["kind"] == "stated_parent"]
        edge, = edges("TESTUEI00007", 2024)
        self.assertEqual((edge["dst_id"], edge["basis"], edge["amount"]), ("TESTUEI00008", "inferred", None))
        self.assertEqual(edges(LEAD, 2024), [])
        proof = self.client.get("/api/evidence", params=dict(src_type="recipient", src_id="TESTUEI00007", dst_type="recipient",
                                                             dst_id="TESTUEI00008", kind="stated_parent", year=2024)).json()
        self.assertEqual(len(proof), 1)  # One year's listing, not all three.
        self.assertIn("2024 USAspending search", proof[0]["rationale"])
        self.assertIn("does not establish ownership", proof[0]["rationale"])

    def test_partial_approval_cannot_expose_annual_amount_or_graph_edge(self):
        with db.connect(self.dsn) as conn:
            entities.decide(conn, scheme="uei", identifier=UNIT, org_id="meridian-vale", decision="approved",
                            relation="subsidiary", valid_from=date(2024, 7, 1), valid_to=date(2024, 12, 31), **WHY)
        body = self.client.get("/api/organizations/meridian-vale/recipients?year=2024").json()
        unit = next(r for r in body["recipients"] if r["uei"] == UNIT)
        self.assertEqual((unit["status"], unit["stated"], unit["difference"]), ("part_year", None, None))
        groups = next(f["standings"] for f in body["families"] if f["searched_uei"] == LEAD)
        self.assertIsNone(next(s["obligation"] for s in groups if s["standing"] == "part_year"))
        graph = self.client.get("/api/graph", params=dict(type="recipient", id=LEAD, year=2024)).json()
        self.assertFalse(any(e["kind"] == "stated_parent" for e in graph["edges"]))

    def test_family_exclusions_cannot_be_recovered_by_subtraction(self):
        family, = self.client.get("/api/organizations/meridian-vale/recipients?year=2024").json()["families"]
        self.assertNotIn("stated_total", family)
        self.assertNotIn("unidentified", family)
        for row in family["standings"]:
            self.assertEqual(row["obligation"] is None, row["standing"] != "counted")

    def test_missing_identity_is_not_a_zero_balance(self):
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE recipient_family SET unidentified=5 WHERE searched_uei=%s AND year=2024", (LEAD,))
            conn.execute("DELETE FROM recipient_family_member WHERE family_id=%s AND member_uei=%s", (LEAD + ":2024", LEAD))
            self.assertEqual(reconcile.recipient_year_differences(conn), [])
        row, = self.client.get("/api/organizations/meridian-vale/recipients?year=2024").json()["recipients"]
        self.assertEqual((row["status"], row["stated"], row["difference"]), ("no_total", None, None))
