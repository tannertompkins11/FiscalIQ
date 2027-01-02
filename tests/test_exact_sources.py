"""Unknown reversals, exact source pages and doubtful matches kept apart. Fictional records only."""
import copy
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import patch

import psycopg
from pydantic import ValidationError

from fiscaliq import db, ingest, reconcile, spending, synthetic
from fiscaliq.records import FundingLine
from .support import DatabaseCase
from .test_funding import AWARD, by_type, edited
from .test_laws import later
from .test_quarter_lines import LAW, ORG, QUARTER, BasisTests, LineCase, money_lines

LINE = dict(federal_account="999-0002", account_title="Simulated", program_activity_code=None, program_activity_name=None,
            fiscal_year=2024, fiscal_period=9, obligation="5.00", fund_code="XA")


def paged(rows, change=lambda url, page: None):
    """The fictional source with these funding rows for the award, honoring the requested page and its own totals."""
    def edit(url, page):
        if "total_account_obligation" in page:
            total = sum(Decimal(str(r["transaction_obligated_amount"])) for r in rows)
            page.update(total_account_obligation=str(total), account_obligations_by_defc=[dict(code="XA", amount=str(total))])
        change(url, page)
    inner = edited(edit)

    def transport(url, body=None):
        if url == spending.FUNDING:
            page = copy.deepcopy(synthetic.funding_page(rows, body))
        elif url in (spending.ROLLUP, spending.ACCOUNTS):
            page = synthetic.funding_totals(url, rows, body)
        else:
            return inner(url, body)
        change(url, page)
        return json.dumps(page, default=str).encode()
    return transport


class ReversalRuleTests(TestCase):
    def test_consistent_metadata(self):
        for net, rows, down in (("5.00", 1, "0.00"), ("-5.00", 1, "-5.00"), ("0.00", 1, "0.00"), ("0.00", 2, "-5.00"), ("5.00", 2, "0.00"),
                                ("-5.00", 2, "-5.00"), ("-5.00", 3, "-9.00"), ("5.00", None, None)):
            with self.subTest(net=net, rows=rows, down=down):
                FundingLine.model_validate(dict(LINE, obligation=net, source_rows=rows, source_reductions=down))

    def test_impossible_metadata(self):
        for net, rows, down in (("5.00", 1, "-1.00"), ("-5.00", 1, "0.00"), ("-5.00", 1, "-6.00"), ("-5.00", 2, "0.00"), ("-5.00", 2, "-4.99"),
                                ("0.00", 1, "-0.01"), ("5.00", 2, "0.01"), ("5.00", 0, "0.00"), ("5.00", -1, "0.00"), ("5.00", 1, None), ("5.00", None, "0.00"),
                                ("-5.00", None, "-5.00"), ("5.00", 2, "NaN"), ("5.00", 1.5, "0.00"), ("5.00", 2, "-0.001")):
            with self.subTest(net=net, rows=rows, down=down), self.assertRaises(ValidationError):
                FundingLine.model_validate(dict(LINE, obligation=net, source_rows=rows, source_reductions=down))


class ReversalTests(LineCase):
    def forget(self, where="true"):
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE award_funding_line SET source_rows=NULL, source_reductions=NULL WHERE " + where)

    def test_unknown_is_null_everywhere_and_never_zero(self):
        self.refund(AWARD, money_lines("10.00", "-4.00", activity="0002") + money_lines("-1.00", activity="0003"))
        self.forget()
        part = self.get("/lines", quarter=QUARTER)
        for total in (part["total"], part["counted"]):
            self.assertEqual((total["obligation"], total["source_rows"], total["increases"], total["decreases"], total["unrecorded_lines"], total["recorded"]),
                             ("5.00", None, None, None, 2, None))
        for line in part["lines"]:
            self.assertEqual((line["source_rows"], line["source_reductions"], line["source_increases"], line["reversals_known"]), (None, None, None, False))
        self.assertGreaterEqual(self.one("SELECT records FROM quality_check WHERE id='reversals_unknown'"), 2)

    def test_a_mix_reports_only_what_was_recorded(self):
        self.refund(AWARD, money_lines("10.00", "-4.00", activity="0002") + money_lines("-1.00", activity="0003"))
        self.forget("program_activity_code='0003'")
        total = self.get("/lines", quarter=QUARTER)["total"]
        self.assertEqual((total["obligation"], total["increases"], total["decreases"], total["unrecorded_lines"]), ("5.00", None, None, 1))
        self.assertEqual(total["recorded"], dict(lines=1, increases="10.00", decreases="-4.00"))

    def test_held_groups_follow_the_same_rule(self):
        self.refund(AWARD, money_lines("9.00", "-2.00", activity="0002"), stated="6.00")
        self.assertEqual(self.get("/lines", quarter=QUARTER, show="held")["held"][0]["decreases"], "-2.00")
        self.forget()
        held, = self.get("/lines", quarter=QUARTER, show="held")["held"]
        self.assertEqual((held["obligation"], held["increases"], held["decreases"]), ("7.00", None, None))

    def test_no_lines_means_no_amounts(self):
        self.refund(AWARD, money_lines("9.00"), stated="6.00")
        counted = self.get("/lines", quarter=QUARTER, show="held")["counted"]
        self.assertEqual((counted["lines"], counted["obligation"], counted["increases"], counted["decreases"]), (0, None, None, None))

    def test_the_database_refuses_impossible_reversals(self):
        for change in ("source_rows=1, source_reductions=-1, obligation=5", "source_rows=2, source_reductions=0, obligation=-5",
                       "source_rows=1, source_reductions=0, obligation=-5", "source_rows=NULL, source_reductions=0", "source_rows=3, source_reductions=NULL"):
            with self.subTest(change), self.assertRaises(psycopg.errors.CheckViolation), db.connect(self.dsn) as conn:
                conn.execute(f"UPDATE award_funding_line SET {change} WHERE award_id=%s", (AWARD,))

    def test_the_independent_check_finds_tampering(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.source_page_differences(conn), [])
            conn.execute("UPDATE award_funding_line SET source_rows=2, source_reductions=least(obligation,0)-1 WHERE award_id=%s AND line_no=1", (AWARD,))
            self.assertEqual(reconcile.source_page_differences(conn), [("pages do not add up", AWARD, 1)])


class UpgradeTests(DatabaseCase):
    """Rows loaded before source pages were kept, through the real upgrade."""

    def setUp(self):
        with patch.object(db, "MIGRATIONS", [m for m in db.MIGRATIONS if m.name < "0018" or m.name == "schema.sql"]), patch.dict("tests.support._templates", clear=True) as made:
            super().setUp()
            from .support import _admin
            for name in made.values():
                self.addCleanup(_admin, f"DROP DATABASE {name} WITH (FORCE)")

    def test_legacy_rows_become_unknown_and_keep_their_place(self):
        kept = [("5.00", None, None), ("-5.00", None, None), ("7.00", None, None), ("3.00", 2, "-2.00"), ("-9.00", 1, "-9.00"), ("-1.00", None, None)]
        lines = [dict(LINE, fiscal_period=n, obligation=o, source_rows=r, source_reductions=d) for n, (o, r, d) in enumerate(kept, 1)]
        with db.connect(self.dsn) as conn:
            run = conn.execute("INSERT INTO ingest_run(source, scope, capture_sha256) VALUES ('USAspending','{}','x') RETURNING id").fetchone()["id"]
            evidence = conn.execute("""INSERT INTO provenance(source, record_type, native_id, revision, public_url, retrieved_at, last_seen_at, payload_sha256, run_id, projection)
                VALUES ('USAspending','award_funding','A','r','https://example.invalid/x',now(),now(),%s,%s,%s) RETURNING id""", ("0" * 64, run, json.dumps(dict(lines=lines)))).fetchone()["id"]
            conn.execute("INSERT INTO award_funding VALUES ('A','TESTUEI00001',0,0,%s)", (evidence,))
            for line in lines:
                conn.execute("""INSERT INTO award_funding_line(award_id, federal_account, account_title, fiscal_year, fiscal_period, obligation, fund_code, source_rows, source_reductions)
                    VALUES ('A',%(federal_account)s,%(account_title)s,%(fiscal_year)s,%(fiscal_period)s,%(obligation)s,'XA',%(source_rows)s,%(source_reductions)s)""", line)
            before = conn.execute("SELECT id, obligation, source_rows, source_reductions FROM award_funding_line ORDER BY id").fetchall()
        self.assertIn("0018_exact_sources.sql", db.migrate(self.dsn))
        with db.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT id, obligation, source_rows, source_reductions FROM award_funding_line ORDER BY id").fetchall(), before)
            after = conn.execute("SELECT line_no, reversals_known FROM award_funding_line ORDER BY id").fetchall()
            self.assertEqual([(r["line_no"], r["reversals_known"]) for r in after], [(1, False), (2, False), (3, False), (4, True), (5, True), (6, False)])
            checks = {r["id"]: r["records"] for r in conn.execute("SELECT * FROM quality_check")}
            self.assertEqual((checks["reversals_unknown"], checks["lines_without_pages"]), (4, 6))
            self.assertEqual(reconcile.source_page_differences(conn), [])


class ImpossibleLegacyTests(DatabaseCase):
    def setUp(self):
        with patch.object(db, "MIGRATIONS", [m for m in db.MIGRATIONS if m.name < "0017" or m.name == "schema.sql"]), patch.dict("tests.support._templates", clear=True) as made:
            super().setUp()
            from .support import _admin
            for name in made.values():
                self.addCleanup(_admin, f"DROP DATABASE {name} WITH (FORCE)")

    def test_an_impossible_split_stops_the_upgrade_without_a_trace(self):
        with db.connect(self.dsn) as conn:
            run = conn.execute("INSERT INTO ingest_run(source, scope, capture_sha256) VALUES ('USAspending','{}','x') RETURNING id").fetchone()["id"]
            evidence = conn.execute("""INSERT INTO provenance(source, record_type, native_id, revision, public_url, retrieved_at, last_seen_at, payload_sha256, run_id, projection)
                VALUES ('USAspending','award_funding','A','r','https://example.invalid/x',now(),now(),%s,%s,'{}') RETURNING id""", ("0" * 64, run)).fetchone()["id"]
            conn.execute("INSERT INTO award_funding VALUES ('A','TESTUEI00001',0,0,%s)", (evidence,))
            conn.execute("""INSERT INTO award_funding_line(award_id, federal_account, account_title, fiscal_year, fiscal_period, obligation, source_rows, source_reductions)
                VALUES ('A','999-0001','T',2024,1,-5,2,-4)""")
        with self.assertRaises(psycopg.errors.CheckViolation):
            db.migrate(self.dsn)
        with db.connect(self.dsn) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('source_page') AS t").fetchone()["t"])


class SourcePageTests(LineCase):
    ROWS = money_lines("1.00", "-0.40", "2.00", "3.00", "-5.00", activity="0002") + money_lines("7.00", activity="0003")

    def load(self, rows, when="2100-01-01T00:00:00+00:00", size=2):
        with patch.object(spending, "PER_PAGE", size):
            capture = spending.capture_funding([AWARD], paged(rows))
        return capture, ingest.load(later(copy.deepcopy(capture), when), self.dsn)

    def test_a_line_names_every_page_and_row_it_came_from(self):
        capture, _ = self.load(self.ROWS)
        first, second = self.get("/lines", quarter=QUARTER)["lines"]
        self.assertEqual([(p["page"], p["positions"], p["rows"], p["obligation"], p["reductions"]) for p in first["pages"]],
                         [(1, [1, 2], 2, "-5.40", "-5.40"), (2, [1, 2], 2, "3.00", "0.00"), (3, [1], 1, "3.00", "0.00")])
        self.assertEqual([(p["page"], p["positions"], p["obligation"]) for p in second["pages"]], [(3, [2], "7.00")])
        self.assertEqual((first["obligation"], first["source_rows"], first["source_reductions"]), ("0.60", 5, "-5.40"))
        # The hash and request are those of the very response, not of the award page.
        sent = {p["request"]["page"]: p["payload_sha256"] for p in capture["pages"] if p["public_url"] == spending.FUNDING}
        for page in first["pages"]:
            self.assertEqual(page["payload_sha256"], sent[page["page"]])
            self.assertEqual((page["request"]["award_id"], page["request"]["page"]), (AWARD, page["page"]))
            self.assertNotEqual(page["payload_sha256"], first["payload_sha256"])
        self.agree()

    def agree(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.source_page_differences(conn), [])

    def test_every_seeded_line_has_its_pages(self):
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='lines_without_pages'"), 0)
        self.agree()

    def test_paging_does_not_change_the_record_and_old_pages_survive_a_revision(self):
        self.load(self.ROWS)
        counts = "SELECT count(*) FROM funding_line_source s JOIN provenance p ON p.id=s.evidence WHERE p.native_id=%s"
        before = self.one(counts, (AWARD,))
        _, again = self.load(self.ROWS, "2100-01-02T00:00:00+00:00", size=3)
        self.assertEqual((again["revised"], self.one(counts, (AWARD,))), (0, before))
        _, changed = self.load(self.ROWS[:-1], "2100-01-03T00:00:00+00:00")
        self.assertEqual((changed["revised"], self.one(counts, (AWARD,))), (2, before + 3))  # The award and the source's own totals.
        # The first content returns and finds its pages again.
        self.load(self.ROWS, "2100-01-04T00:00:00+00:00")
        self.assertEqual([len(r["pages"]) for r in self.get("/lines", quarter=QUARTER)["lines"]], [3, 1])
        self.agree()

    def test_an_older_capture_gets_its_pages_when_seen_again(self):
        with patch.object(spending, "PER_PAGE", 2):
            capture = later(spending.capture_funding([AWARD], paged(self.ROWS)))
        old = copy.deepcopy(capture)
        for record in old["records"]:
            record.pop("line_sources", None)
        ingest.load(old, self.dsn)
        self.assertEqual([r["pages"] for r in self.get("/lines", quarter=QUARTER)["lines"]], [[], []])
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='lines_without_pages'"), 2)
        self.assertEqual(ingest.load(capture, self.dsn)["revised"], 0)
        self.assertEqual([len(r["pages"]) for r in self.get("/lines", quarter=QUARTER)["lines"]], [3, 1])

    def test_false_sources_reject_the_whole_capture(self):
        with patch.object(spending, "PER_PAGE", 2):
            good = later(spending.capture_funding([AWARD], paged(self.ROWS)))
        funding = next(n for n, r in enumerate(good["records"]) if r["type"] == "award_funding")
        detail = next(n for n, p in enumerate(good["pages"]) if "/awards/CONT" in p["public_url"])

        def part(line, n, **change):
            return lambda s, c: s[line][n].update(change)
        other = lambda s, c: next(p for p in c["pages"] if p.get("request")).update(request=dict(award_id="CONT_AWD_OTHER", page=1))
        for name, change in dict(missing_line=lambda s, c: s.pop(), missing_page=lambda s, c: s[0].pop(), wrong_amount=part(0, 0, obligation="0.70"),
                                 hidden_reversal=part(0, 0, reductions="0.00"), row_twice=part(1, 0, positions=[1]), repeated_place=part(0, 0, positions=[1, 1]),
                                 no_such_page=part(1, 0, page=99), detail_page=part(1, 0, page=detail), place_zero=part(1, 0, positions=[0]),
                                 other_award=other, extra_row=part(1, 0, positions=[2, 3]), empty=lambda s, c: s[1].clear(), unknown_field=part(0, 0, note="x")).items():
            bad = copy.deepcopy(good)
            change(bad["records"][funding]["line_sources"], bad)
            with self.subTest(name), self.assertRaises(ValueError):
                ingest.load(bad, self.dsn)
        self.assertEqual(self.one("SELECT count(*) FROM source_page g JOIN ingest_run r ON r.id=g.run_id WHERE r.status='failed'"), 0)

    def test_sources_are_append_only_and_bound_to_the_dataset(self):
        for statement in ("DELETE FROM funding_line_source", "UPDATE funding_line_source SET obligation=0", "DELETE FROM source_page",
                          "UPDATE source_page SET payload_sha256=repeat('0',64)",
                          "INSERT INTO source_page(run_id, public_url, retrieved_at, payload_sha256) SELECT max(id), 'https://api.usaspending.gov/x', now(), repeat('0',64) FROM ingest_run"):
            with self.subTest(statement), self.assertRaises(psycopg.errors.RaiseException), db.connect(self.dsn) as conn:
                conn.execute(statement)

    def test_a_total_that_covers_coded_rows_only_is_named_and_stays_out(self):
        rows = money_lines("5.00") + money_lines("9.00", activity="0009", code=None)

        def coded(url, page):
            if "total_account_obligation" in page:
                page.update(total_account_obligation="5.00", account_obligations_by_defc=[dict(code="XA", amount="5.00")])
        ingest.load(later(spending.capture_funding([AWARD], paged(rows, change=coded))), self.dsn)
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='funding_total_scope'"), 2)  # One is in the demo.
        self.assertEqual({r["standing"] for r in self.get("/lines", quarter=QUARTER, show="held")["lines"]}, {"award_unreconciled"})

    def test_rows_out_of_order_are_refused(self):
        with self.assertRaisesRegex(ValueError, "out of order"):
            spending.capture_funding([AWARD], paged(money_lines("1.00", "2.00"), change=lambda url, page: page["results"].reverse() if url == spending.FUNDING else None))


class DoubtTests(BasisTests):
    """Runs again every basis test too, now with doubtful matches apart by default."""

    def chains(self, **params):
        return self.get(law=None, fiscal_year=2025, **params)

    def test_doubtful_matches_are_apart_by_default(self):
        default, everything = self.chains(), self.chains(citations="all")
        self.assertEqual(({r["law_id"] for r in default["laws"]}, {r["law_id"] for r in everything["laws"]}), ({LAW}, {LAW, "119-9901"}))
        self.assertEqual(sum(r["ambiguous_filings"] for r in default["laws"]), 0)
        self.assertEqual((default["doubtful"]["bills"], default["doubtful"]["bills_only"]), (2, 1))
        row, = default["doubtful"]["laws"]
        self.assertEqual((row["law_id"], row["filings"], row["supported_filings"]), ("119-9901", 2, 0))
        self.assertFalse([k for k in row if "obligation" in k or "award" in k])
        self.assertEqual(everything["doubtful"], dict(bills=0, bills_only=0, laws=[]))
        self.assertEqual({b["outcome"]: b["bills"] for b in default["bills"]}, {"enacted": 1, "not_enacted": 2})
        self.get(law="119-9901", status=404)
        detail = self.get(law="119-9901", citations="doubtful")
        self.assertEqual({c["standing"] for c in detail["citations"]}, {"doubtful"})
        self.agree()

    def test_a_law_cited_both_ways_counts_only_the_supported_reports(self):
        self.report("S. 99001 (119th Congress)", year=2025, quarter=3)
        row = next(r for r in self.chains()["laws"] if r["law_id"] == "119-9901")
        self.assertEqual((row["filings"], row["stated_filings"], row["ambiguous_filings"]), (1, 1, 0))
        detail = self.get(law="119-9901")
        self.assertEqual((detail["law"]["doubtful_left_out"], [c["standing"] for c in detail["citations"]]), (2, ["stated"]))
        self.assertEqual(sum(q["filings"] for q in detail["timeline"]), 1)
        self.assertEqual(self.chains()["doubtful"]["laws"][0]["supported_filings"], 1)
        self.agree()

    def test_a_new_record_moves_a_match_out(self):
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM legislation WHERE bill_id='118-s-99001'")
        self.assertIn("119-9901", {r["law_id"] for r in self.chains()["laws"]})
        self.agree()

    def graph(self, path="graph", status=200, **params):
        response = self.client.get(f"/api/{path}", params=params)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_the_graph_leaves_them_out_and_says_so(self):
        client = self.one("SELECT client_id FROM lobbying WHERE org_id=%s LIMIT 1", (ORG,))
        start = dict(type="lda_client", id=client, year=2025)
        plain, full = self.graph(**start), self.graph(**start, doubtful=True)
        self.assertEqual(plain["doubtful_left_out"], 2)
        self.assertEqual(full["doubtful_left_out"], 0)
        bills = lambda g: {e["dst_id"] for e in g["edges"] if e["kind"] == "cited_bill"}
        self.assertEqual(bills(full) - bills(plain), {"119-s-99001"})
        self.assertNotIn("119-s-99001", {n["id"] for n in plain["nodes"]})
        edge = dict(src_type="lda_client", src_id=client, dst_type="bill", dst_id="119-s-99001", kind="cited_bill", year=2025)
        self.graph("evidence", 404, **edge)
        self.assertTrue(all(r["doubtful"] for r in self.graph("evidence", **edge, doubtful=True)))


del BasisTests, LineCase  # Imported only as bases; their own module runs them.
