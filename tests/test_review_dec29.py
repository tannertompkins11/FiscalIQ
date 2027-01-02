"""Faults found while reviewing the capture path, each with the case that exposed it. Fictional records only."""
import contextlib
from http.client import IncompleteRead, RemoteDisconnected
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from fiscaliq import cli, congress, db, fec, spending, synthetic
from fiscaliq.journal import Paused, SourceChanged
from fiscaliq.transport import SourceError
from . import test_sources
from .test_appropriations import read
from .test_exact_sources import paged
from .test_funding import AWARD, by_type, edited
from .test_journal import JournalCase, rows
from .test_quarter_lines import ORG, LineCase


class SourceFaultTests(TestCase):
    def test_a_connection_cut_off_mid_body_is_retried(self):
        for fault in (IncompleteRead(b"{"), RemoteDisconnected("x"), ConnectionResetError()):
            helper = test_sources.TransportTests()
            self.assertEqual(helper.client(fault, b"{}")("https://api.congress.gov/"), b"{}")
            with self.assertRaisesRegex(SourceError, "unreachable"):
                helper.client(*[fault] * 4)("https://api.congress.gov/")

    def test_a_fec_report_without_dates_is_refused_not_dated_after_2025(self):
        profile = dict(results=[dict(committee_id="C99900001", name="Sim PAC", cycles=[2024], committee_type="Q")])
        report = dict(committee_id="C99900001", file_number=1, most_recent=True, coverage_start_date=None, coverage_end_date="2024-03-31")
        with self.assertRaisesRegex(SourceError, "coverage dates"):
            fec.capture("C99900001", 2024, test_sources.server(profile, dict(results=[report], pagination=dict(pages=1))))

    def test_one_unknown_bill_does_not_block_the_others(self):
        item = dict(congress=118, type="HR", number="90001", title="Sim", introducedDate="2023-02-01")
        answers = test_sources.server(dict(bill=item), dict(committees=[]))

        def transport(url, body=None):
            if "/99999" in url:
                raise SourceError("api.congress.gov returned HTTP 404")
            return answers(url)
        capture = congress.capture(["118-hr-90001", "118-hr-99999"], transport)
        self.assertEqual(([r["native_id"] for r in capture["records"]], capture["excluded"]), (["118-hr-90001"], {"bill_not_found": 1}))
        with self.assertRaisesRegex(SourceError, "No requested bill"):
            congress.capture(["118-hr-99999"], transport)

    def test_only_an_opening_clause_sets_the_fiscal_year(self):
        for text in ("Of the amounts made available for the fiscal year ending September 30, 2022, $4 is rescinded.",
                     "Section 9 of the act for the fiscal year ending September 30, 2022, is amended."):
            found, _ = read("    For grants, $5.", "    Sec. 101. " + text, " " * 30 + "other account", "    For grants, $6.")
            self.assertEqual([(r["fiscal_year"], r["first_year"]) for r in found], [(2024, 2024)] * 2)

    def test_an_award_of_unknown_status_is_left_out_and_counted(self):
        other = "CONT_AWD_SIM_2_2024"

        def change(url, page):
            if other in url:
                page["recipient"]["business_categories"] = []
        capture = spending.capture_funding([AWARD, other], edited(change))
        self.assertEqual([r["award_id"] for r in by_type(capture, "award_funding")], [AWARD])
        self.assertEqual(capture["excluded"]["organization_status_unresolved"], 1)
        with self.assertRaisesRegex(SourceError, "Organization status unresolved"):
            spending.capture_funding([other], edited(change))


class FinalCheckTests(JournalCase):
    def read(self, source):
        """Every response saved, and nothing left for the final check."""
        size = len(spending.capture_funding([AWARD], source)["pages"])
        with self.assertRaisesRegex(Paused, f"^{size} responses saved in 1 sessions$"):
            self.session(source, size)
        return size

    def test_the_final_check_is_budgeted_and_goes_on_where_it_stopped(self):
        source = paged(rows(900))
        size = self.read(source)
        for budget, done in ((2, "2 checked again"), (1, "3 checked again")):
            self.calls = 0
            with self.assertRaisesRegex(Paused, done):
                self.session(source, budget)
            self.assertEqual(self.calls, budget)
        self.calls = 0
        capture = self.session(source)
        self.assertEqual((self.calls, capture["checks"]["rechecked"], capture["checks"]["responses"]), (size - 3, size, size))

    def test_a_change_found_in_a_later_check_still_stops_it(self):
        self.read(paged(rows(900)))
        with self.assertRaises(Paused):
            self.session(paged(rows(900)), 1)

        def change(url, page):
            if "federal_accounts" in url:
                page["account_title"] = "Renamed"
        with self.assertRaises(SourceChanged):
            self.session(paged(rows(900), change=change))


class CommandTests(LineCase):
    def test_unenacted_bills_do_not_break_the_list_of_laws(self):
        with db.connect(self.dsn) as conn:
            conn.execute("CREATE OR REPLACE TEMP VIEW enacted_law AS SELECT NULL::text AS law_id WHERE false")
            found = []
            with patch.object(cli.db, "connect", lambda **_: contextlib.nullcontext(conn)), \
                    patch.object(cli.laws, "capture_laws", lambda wanted, _: found.extend(wanted) or dict(records=[], excluded={})), \
                    tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
                cli.main(["capture-laws", folder])
            self.assertIn("118-9901", found)
            self.assertNotIn(None, found)

    def test_a_repeated_capture_is_kept_beside_the_first(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            for n in range(2):
                cli._write(dict(records=[], excluded={}, n=n), folder, "lda-x-2024")
            self.assertEqual(sorted(json.loads(p.read_text())["n"] for p in Path(folder).iterdir()), [0, 1])
            self.assertEqual({p.stat().st_mode & 0o777 for p in Path(folder).iterdir()}, {0o600})

    def test_evidence_names_the_organizations_a_record_belongs_to(self):
        graph = self.client.get("/api/graph", params=dict(type="organization", id=ORG, year=2024, depth=2)).json()
        kinds, checked = {"award_action": "action", "fec_disbursement": "contribution"}, 0
        for edge in graph["edges"]:
            records = self.client.get("/api/evidence", params={k: edge[k] for k in ("src_type", "src_id", "dst_type", "dst_id", "kind")} | dict(year=2024)).json()
            for r in records:
                kind = kinds.get(r["record_type"]) or ("citation" if edge["kind"] == "cited_bill" else None)
                if not kind:
                    continue
                key = r["native_id"] + (":" + edge["dst_id"] if kind == "citation" else "")
                self.assertTrue(r["organizations"])
                answer = self.client.get("/api/items", params=dict(ref=[f"{o}|{kind}|{key}" for o in r["organizations"]])).json()
                self.assertTrue(all(i["available"] for i in answer["items"]), (edge, r["native_id"]))
                checked += 1
        self.assertGreater(checked, 10)
