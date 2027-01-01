"""Recipient windows, program funding, source versions and report lineage. Fictional records only."""
from datetime import date
from decimal import Decimal
import json
from unittest import TestCase

import psycopg

from fiscaliq import db, entities, fec, ingest, reconcile, spending, synthetic
from fiscaliq.transport import HttpTransport
from .support import DatabaseCase
from .test_api import ApiCase
from .test_database import URL, actions

UEI = "TESTUEI00001"
START, END = date(2024, 1, 1), date(2024, 3, 31)
AWARD = "CONT_AWD_SIM_1_2024"


def edited(change):
    """The fictional transport with one response altered."""
    def transport(url, body=None):
        if url in (spending.FUNDING, spending.ROLLUP, spending.ACCOUNTS):
            # Change the award's rows first, then serve the page or the source's own totals over them.
            rows = json.loads(synthetic._awards(spending.FUNDING, dict(body, limit=100, page=1)), parse_float=Decimal)
            change(spending.FUNDING, rows)
            if url == spending.FUNDING:
                return json.dumps(synthetic.funding_page(rows["results"], body), default=str).encode()
            page = synthetic.funding_totals(url, rows["results"], body)
        elif url == spending.COUNT:
            found = json.loads(synthetic._awards(spending.SEARCH, dict(body, limit=100, page=1, sort="Transaction Amount", order="asc")), parse_float=Decimal)
            change(spending.SEARCH, found)
            page = synthetic.search_page(url, found["results"], body)
        else:
            page = json.loads(synthetic._awards(url, body), parse_float=Decimal)
        change(url, page)
        return json.dumps(page, default=str).encode()
    return transport


def by_type(capture, kind):
    return [r["fields"] for r in capture["records"] if r["type"] == kind]


class WindowTests(TestCase):
    def window(self, change=lambda url, page: None, uei=UEI, start=START, end=END):
        return spending.capture_window(uei, start, end, edited(change))

    def test_lists_only_actions_in_the_window(self):
        capture = self.window(end=date(2024, 3, 31))
        self.assertEqual([a["transaction_id"] for a in by_type(capture, "award_action")], ["CONT_TX_SIM_1_2024_0"])
        window = by_type(capture, "award_window")[0]
        self.assertEqual(window["transactions"], [dict(transaction_id="CONT_TX_SIM_1_2024_0")])
        self.assertEqual(window["net_obligation"], by_type(capture, "award_action")[0]["obligation"])
        self.assertEqual(capture["pages"][0]["request"]["filters"]["recipient_search_text"], [UEI])

    def test_an_empty_window_is_a_recorded_observation(self):
        capture = self.window(start=date(2024, 11, 1), end=date(2024, 12, 31))
        self.assertEqual([r["type"] for r in capture["records"]], ["award_window"])
        self.assertEqual(capture["records"][0]["fields"]["net_obligation"], "0.00")

    def test_related_recipients_are_left_out(self):
        def add(url, page):
            if url == spending.SEARCH:
                page["results"].append({**page["results"][0], "Recipient UEI": "TESTUEI00002", "generated_internal_id": "CONT_AWD_X"})
        capture = self.window(add)
        self.assertEqual(capture["excluded"], {"other_recipient": 1})
        self.assertEqual(len(by_type(capture, "award_action")), 1)

    def test_any_disagreement_rejects_the_window(self):
        def search(edit):
            return lambda url, page: edit(page["results"]) if url == spending.SEARCH else None

        def history(edit):
            return lambda url, page: edit(page["results"]) if url == spending.HISTORY else None
        extra = dict(id="CONT_TX_SIM_EXTRA", action_date="2024-02-20", modification_number="P9", type="D", federal_action_obligation=1)
        # The source contradicts itself: no action is kept and the window is withheld by name.
        for change in (search(lambda r: r.clear() or r.append({"generated_internal_id": AWARD, "Action Date": "2024-02-15", "Mod": "P0",
                                                              "Recipient UEI": UEI, "Transaction Amount": 1, "Awarding Agency": "A"})),
                       search(lambda r: r.append(dict(r[0]))), history(lambda r: r.insert(-1, extra)), history(lambda r: r.clear())):
            capture = self.window(change)
            self.assertEqual((capture["records"], [(w["type"], w["native_id"], w["reason"]) for w in capture["withheld"]]),
                             ([], [("award_window", f"{UEI}:{START}:{END}", "search_and_history_disagree")]))
        # A broken answer stops the capture. An extra action on top of a later one is out of order.
        for change in (search(lambda r: r[0].update({"Action Date": "2024-05-01"})), history(lambda r: r.append(dict(extra, action_date="2024-12-20"))),
                       history(lambda r: r[-1].update(type="02")),
                       lambda url, page: page.get("recipient", {}).update(recipient_uei="TESTUEI00002"),
                       lambda url, page: page.get("recipient", {}).update(business_categories=[])):
            with self.assertRaises(ValueError):
                self.window(change)

    def test_organization_status_may_come_from_another_award(self):
        def change(url, page):
            if url == spending.SEARCH:
                page["results"].append({**page["results"][0], "generated_internal_id": "CONT_AWD_SIM_OTHER_1_2024"})
            elif "recipient" in page and "OTHER" in page["generated_unique_award_id"]:
                page["recipient"]["business_categories"] = []
            elif url == spending.HISTORY:
                for row in page["results"]:
                    row["id"] += str(self.calls)
                self.calls += 1
        self.calls = 0
        self.assertEqual(len(by_type(self.window(change), "award_action")), 2)

    def test_scope(self):
        for bad in (dict(uei="bad"), dict(start=date(2022, 12, 31)), dict(end=date(2024, 4, 2)), dict(start=date(2024, 4, 1))):
            with self.assertRaises(ValueError):
                self.window(**bad)


class FundingCaptureTests(TestCase):
    def funding(self, change=lambda url, page: None):
        return spending.capture_funding([AWARD], edited(change))

    def test_lines_and_account_years(self):
        capture = self.funding()
        award = by_type(capture, "award_funding")[0]
        self.assertEqual(sum(Decimal(l["obligation"]) for l in award["lines"]), Decimal(award["account_obligation"]))
        self.assertEqual({l["program_activity_code"] for l in award["lines"]}, {None, "0001", "0002"})
        self.assertEqual({a["fiscal_year"] for a in by_type(capture, "federal_account_year")}, {2024, 2025})
        self.assertNotIn("outlay", json.dumps(capture["records"]))

    def test_identical_rows_are_added_not_deduplicated(self):
        def twice(url, page):
            if url == spending.FUNDING:
                page["results"].append(dict(next(r for r in page["results"] if r["program_activity_code"] == "0001")))

        def research(capture):
            return next(Decimal(l["obligation"]) for l in by_type(capture, "award_funding")[0]["lines"] if l["program_activity_code"] == "0001")
        self.assertEqual(research(self.funding(twice)), 2 * research(self.funding()))

    def test_account_must_equal_its_treasury_accounts(self):
        def change(url, page):
            if "children" in page:
                page["children"][0]["obligated_amount"] += 1
        with self.assertRaisesRegex(ValueError, "add up"):
            self.funding(change)

    def test_unreported_data_is_counted_not_zeroed(self):
        capture = self.funding(lambda url, page: page.update(total_account_obligation=None) if "recipient" in page else None)
        self.assertEqual((capture["records"], capture["excluded"]), ([], {"no_account_data": 1}))
        capture = self.funding(lambda url, page: page.update(total_budgetary_resources=None) if "children" in page else None)
        self.assertEqual(capture["excluded"], {"account_year_not_reported": 2})

    def test_post_queries_send_json_and_no_key(self):
        sent = []

        class Response:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def read(self, _): return b"{}"
        transport = HttpTransport(sleep=lambda s: None, opener=lambda request, timeout: sent.append(request) or Response())
        transport(spending.SEARCH, {"a": 1})
        self.assertEqual((sent[0].get_method(), sent[0].data), ("POST", b'{"a": 1}'))
        self.assertEqual({k.lower() for k, _ in sent[0].header_items()}, {"accept", "user-agent", "content-type"})


class OrderingTests(DatabaseCase):
    def load(self, amount, when, version=None):
        capture = actions(("a", amount), when=f"2025-01-{when:02}T00:00:00+00:00")
        if version:
            capture["records"][0]["source_version"] = f"2024-06-{version:02}T00:00:00+00:00"
        result = ingest.load(capture, self.dsn)
        return next(k for k, v in result.items() if k != "run" and v)

    def accepted(self):
        return self.one("SELECT obligation FROM award_action")

    def contested(self):
        return self.one("SELECT count(*) FROM contested_record")

    def test_source_version_beats_retrieval_order(self):
        self.load("100", 1, version=5)
        self.assertEqual(self.load("90", 9, version=4), "stale")  # Retrieved later, but an older version.
        self.assertEqual(self.load("80", 2, version=6), "revised")
        self.assertEqual(self.load("70", 1, version=7), "revised")  # Retrieved earlier, but a newer version.
        self.assertEqual(self.accepted(), 70)
        self.assertEqual(self.one("SELECT string_agg(basis, ',' ORDER BY id) FROM revision_event"),
                         "first,source_version,source_version,source_version")

    def test_unversioned_copy_cannot_replace_a_versioned_one(self):
        self.load("100", 1, version=5)
        self.assertEqual(self.load("90", 9), "stale")
        self.assertEqual(self.accepted(), 100)

    def test_reconfirmed_content_keeps_its_newest_version(self):
        self.load("100", 1, version=5)
        self.assertEqual(self.load("100", 2, version=8), "unchanged")
        self.assertEqual(self.load("90", 3, version=7), "stale")

    def test_same_version_with_different_content_is_held_until_a_newer_one(self):
        self.load("100", 1, version=5)
        self.assertEqual(self.load("90", 2, version=5), "conflict")
        self.assertEqual((self.accepted(), self.contested()), (100, 1))
        self.load("100", 3, version=5)
        self.assertEqual(self.contested(), 1)
        self.assertEqual(self.load("90", 4, version=6), "revised")
        self.assertEqual((self.accepted(), self.contested()), (90, 0))

    def test_same_instant_with_different_content_is_held_until_seen_again(self):
        self.load("100", 1)
        self.assertEqual(self.load("90", 1), "conflict")
        self.assertEqual(self.contested(), 1)
        self.load("100", 2)
        self.assertEqual(self.contested(), 0)

    def test_versions_only_move_forward(self):
        self.load("100", 1, version=5)
        for value in ("NULL", "'2020-01-01'"):
            with self.assertRaises(psycopg.Error), db.connect(self.dsn) as conn:
                conn.execute(f"UPDATE provenance SET source_version={value}")


def report(number, current=True, chain=None, start="2024-01-01", end="2024-03-31", total="100.00", superseded=None, refunds="0.00"):
    key = f"C99900001:{number}"
    return dict(type="fec_report", native_id=key, page=0, fields=dict(
        report_id=key, committee_id="C99900001", file_number=number, report_type="Q1", report_year=2024, coverage_start=start,
        coverage_end=end, most_recent=current, contributions_reported=total, refunds_reported=refunds,
        amendment_chain=chain or [number], superseded_by=superseded))


def gift(key, number, amount, day="2024-02-01"):
    return dict(type="fec_disbursement", native_id=key, page=0, fields=dict(
        sub_id=key, committee_id="C99900001", recipient_committee_id="C99800001", candidate_id=None, file_number=number,
        transaction_id=key, paid_on=day, amount=amount, memo=False))


class LineageTests(DatabaseCase):
    def giving(self, *records, day=1, approve=True):
        capture = actions(when=f"2025-01-{day:02}T00:00:00+00:00")
        capture.update(source="FEC", records=[dict(type="fec_committee", native_id="C99900001", page=0, fields=dict(
            committee_id="C99900001", name="SIM PAC", cycle=2024, committee_type="Q", designation=None, organization_type=None,
            connected_organization=None)), *records])
        ingest.load(capture, self.dsn)
        with db.connect(self.dsn) as conn:
            if approve:
                entities.add_organization(conn, "sim", "Sim", "Energy")
                entities.decide(conn, scheme="fec_committee", identifier="C99900001", org_id="sim", decision="approved",
                                relation="connected_pac", reviewer="Fictional Reviewer", evidence_url=URL,
                                rationale="Fictional approval", valid_from=date(2023, 1, 1))
            self.assertTrue(reconcile.differences(conn).empty)
            return conn.execute("SELECT contributions FROM organization_year WHERE year=2024").fetchone()["contributions"]

    def test_three_versions_count_once(self):
        self.assertEqual(self.giving(
            report(1, False, superseded=3), gift("a1", 1, "100"), report(2, False, [1, 2], superseded=3), gift("a2", 2, "100"),
            report(3, True, [1, 2, 3], total="80.00"), gift("a3", 3, "100"), gift("void", 3, "-20")), 80)

    def test_chain_overrides_a_stale_current_flag(self):
        # An older capture still calls report 1 current; report 2's own chain says it was replaced.
        self.assertEqual(self.giving(report(1), gift("a1", 1, "100"), report(2, True, [1, 2], total="60.00"), gift("a2", 2, "60")), 60)

    def test_known_but_unloaded_successor_excludes_the_report(self):
        self.assertIsNone(self.giving(report(1, True, superseded=9), gift("a1", 1, "100")))

    def test_overlapping_current_reports_are_both_excluded(self):
        self.assertIsNone(self.giving(report(1), gift("a1", 1, "100"), report(2, start="2024-03-31", end="2024-06-30"), gift("a2", 2, "100")))
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='overlapping_reports'"), 2)

    def test_contested_gift_excludes_its_whole_report(self):
        self.assertEqual(self.giving(report(1), gift("a1", 1, "60"), gift("a2", 1, "40")), 100)
        self.assertIsNone(self.giving(gift("a1", 1, "61"), approve=False))
        self.assertEqual(self.giving(gift("a1", 1, "60"), day=2, approve=False), 100)

    def test_refunds_and_missing_days_are_reported_beside_the_total(self):
        self.giving(report(1, refunds="7.50"), gift("a1", 1, "100"), report(2, start="2024-07-01", end="2024-09-30", total="0.00", refunds=None))
        with db.connect(self.dsn) as conn:
            row = conn.execute("SELECT * FROM organization_coverage WHERE year=2024").fetchone()
        self.assertEqual((row["pac_days"], row["pac_days_covered"]), (366, 91 + 92))
        self.assertEqual((row["pac_refunds_reported"], row["pac_reports_without_refund_data"]), (Decimal("7.50"), 1))


class FundingDatabaseTests(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from fiscaliq.api import app
        self.client = self.enterContext(TestClient(app))

    def get(self, path, status=200, **params):
        response = self.client.get("/api/" + path, params=params)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_two_calculations_agree(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.funding_differences(conn), [])
            self.assertTrue(reconcile.funding(conn))
            conn.execute("UPDATE award_funding_line SET fiscal_period=1 WHERE id=(SELECT min(id) FROM funding_line)")
            self.assertEqual(reconcile.funding_differences(conn), [])
            conn.execute("""CREATE OR REPLACE VIEW award_funding_reconciliation AS SELECT f.award_id, f.recipient_uei, f.total_obligation,
                f.account_obligation, 0::numeric AS itemized, 0::numeric AS difference, f.evidence FROM award_funding f""")
            self.assertEqual({d[0] for d in reconcile.funding_differences(conn)}, {"juniper-delta"})  # The separate totals still hold the other.
            conn.execute("CREATE OR REPLACE VIEW funding_control_failure AS SELECT NULL::text AS award_id, NULL::text AS reason WHERE false")
            self.assertEqual({d[0] for d in reconcile.funding_differences(conn)}, {"juniper-delta", "solara-ridge"})

    def test_mismatched_award_is_never_shown(self):
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='unreconciled_funding'"), 2)  # The other is held for its scope.
        result = self.get("organizations/solara-ridge/funding", fiscal_year=2023)
        self.assertEqual((result["accounts"], result["coverage"]["awards"], result["coverage"]["traced"]), ([], 1, 0))

    def test_funding_matches_known_actions(self):
        result = self.get("organizations/meridian-vale/funding", fiscal_year=2024)
        first, second, _ = synthetic._actions(1, 2024)
        third = synthetic._actions(1, 2023)[2]
        self.assertEqual({(a["program_activity_code"], Decimal(a["obligation"])) for a in result["accounts"]},
                         {("0001", first), ("0002", second), ("", third)})
        share = Decimal(result["accounts"][0]["account_share"])
        self.assertAlmostEqual(share, Decimal(100 * (first + second + third)) / Decimal(result["accounts"][0]["account_obligated"]), 2)

    def test_graph_links_awards_to_accounts_with_evidence(self):
        graph = self.get("graph", type="award", id=AWARD, year=2024)
        self.assertEqual({e["kind"] for e in graph["edges"]}, {"holds_award", "account_funding", "law_funding"})
        edge = next(e for e in graph["edges"] if e["kind"] == "account_funding")
        self.assertEqual((edge["src_type"], edge["dst_type"], edge["basis"]), ("award", "federal_account", "documented"))
        proof = self.get("evidence", year=2024, **{k: edge[k] for k in ("src_type", "src_id", "dst_type", "dst_id", "kind")})
        self.assertEqual(sum(Decimal(p["amount"]) for p in proof), Decimal(edge["amount"]))
        self.assertTrue(all("does not say which contract action" in p["rationale"] for p in proof))
        shared = self.get("graph", type="federal_account", id=edge["dst_id"], year=2024)
        self.assertGreater(sum(n["type"] == "award" for n in shared["nodes"]), 1)
        self.get("graph", 404, type="award", id="CONT_AWD_SIM_9_2024")  # Its recipient was never approved.

    def test_no_link_from_a_bill_to_funding_is_claimed(self):
        self.assertEqual(self.one("""SELECT count(*) FROM graph_record WHERE 'bill' IN (src_type, dst_type)
            AND (src_type IN ('award','federal_account') OR dst_type IN ('award','federal_account'))"""), 0)
        self.assertEqual(self.one("SELECT count(*) FROM program_funding"), 0)

    def test_revocation_removes_funding(self):
        with db.connect(self.dsn) as conn:
            review = conn.execute("SELECT review_id FROM approved_mapping WHERE identifier=%s", (UEI,)).fetchone()["review_id"]
            entities.revoke(conn, review, reviewer="Fictional Reviewer", evidence_url=URL, rationale="Fictional withdrawal")
            self.assertEqual(reconcile.funding_differences(conn), [])
        self.assertEqual(self.get("organizations/meridian-vale/funding", fiscal_year=2024)["accounts"], [])

    def test_coverage_shows_the_gap(self):
        rows = {r["year"]: r for r in self.get("organizations/arcwell-union/coverage")}
        self.assertEqual((rows[2024]["contract_days"], rows[2024]["contract_days_covered"]), (366, 366))
        self.assertEqual((rows[2025]["contract_days"], rows[2025]["contract_days_covered"]), (365, 273))
        self.get("organizations/none/coverage", 404)

    def test_action_missing_from_a_later_listing_leaves_every_total(self):
        def drop(url, page):
            if url in (spending.SEARCH, spending.HISTORY):
                page["results"] = [r for r in page["results"] if r.get("Mod", r.get("modification_number")) != "P0"]
        query = "SELECT count(*) FROM contract_action WHERE transaction_id='CONT_TX_SIM_1_2024_0'"
        self.assertEqual(self.one(query), 1)
        ingest.load(synthetic._mark(spending.capture_window(UEI, START, END, edited(drop))), self.dsn)
        self.assertEqual((self.one(query), self.one("SELECT count(*) FROM withdrawn_action")), (0, 1))
        with db.connect(self.dsn) as conn:
            self.assertTrue(reconcile.differences(conn).empty)
            self.assertEqual(reconcile.funding_differences(conn), [])
        # The source lists it again, so it counts again.
        ingest.load(synthetic._mark(spending.capture_window(UEI, START, END, synthetic._awards)), self.dsn)
        self.assertEqual((self.one(query), self.one("SELECT count(*) FROM withdrawn_action")), (1, 0))


class FecFieldTests(TestCase):
    def test_lineage_and_refunds_are_captured(self):
        reports = by_type(fec.capture(synthetic.pac(1), 2024, synthetic._fec), "fec_report")
        old, new = [r for r in reports if r["report_year"] == 2024 and r["report_type"] == "M1"]
        self.assertEqual((old["most_recent"], old["superseded_by"]), (False, new["file_number"]))
        self.assertEqual((new["amendment_chain"], new["superseded_by"]), ([old["file_number"], new["file_number"]], None))
        self.assertEqual({r["refunds_reported"] for r in reports}, {"0.00", "250.00"})
