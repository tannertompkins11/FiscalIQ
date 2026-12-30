"""From a cited bill to an enacted law to money on awards. Fictional records only."""
from decimal import Decimal

from fastapi.testclient import TestClient

from fiscaliq import db, ingest, laws, reconcile, synthetic
from fiscaliq.api import app
from .test_api import ApiCase
from .test_laws import changed, later

ORG, LAW = "meridian-vale", "118-9901"


class ChainTests(ApiCase):
    seeded = True

    def get(self, path, status=200, **params):
        with TestClient(app) as client:
            response = client.get(f"/api/organizations/{path}", params=params)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def law(self, year=2024):
        return next((r for r in self.get(f"{ORG}/chains", fiscal_year=year)["laws"] if r["law_id"] == LAW), None)

    def agree(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.citation_differences(conn), [])
            return reconcile.citations(conn).get((ORG, LAW))

    def enact(self, day):
        def change(url, page):
            for action in page.get("actions", []):
                action["actionDate"] = day
            if "bill" in page:
                page["bill"]["updateDateIncludingText"] = "2099-01-01T00:00:00Z"
        ingest.load(later(laws.capture_laws([LAW], changed(change))), self.dsn)

    def test_counts_match_the_records_and_the_independent_calculation(self):
        self.assertEqual(self.agree(), (0, 1, 3, 4))
        row, detail = self.law(), self.get(f"{ORG}/chains/{LAW}")
        self.assertEqual((row["filings_before"], row["filings_same_quarter"], row["filings_after"]), (0, 1, 3))
        self.assertEqual(len(detail["citations"]), row["filings"])
        self.assertEqual(sum(q["filings"] for q in detail["quarters"]), row["filings"])
        self.assertTrue(all(c["public_url"].startswith("https://example.invalid/") and c["payload_sha256"] for c in detail["citations"]))

    def test_money_equals_the_law_table_and_is_not_multiplied_by_reports(self):
        with db.connect(self.dsn) as conn:
            want = {k[1]: 0 for k in reconcile.law_funding(conn) if k[0] == ORG and k[2] == LAW}
            for (org, year, law, *_), cents in reconcile.law_funding(conn).items():
                if (org, law) == (ORG, LAW):
                    want[year] += cents
        self.assertTrue(want)
        for year, cents in want.items():
            self.assertEqual(Decimal(self.law(year)["tagged_obligation"]) * 100, cents)
        detail = self.get(f"{ORG}/chains/{LAW}")
        self.assertEqual(sum(Decimal(f["obligation"]) for f in detail["funding"]) * 100, sum(want.values()))

    def test_timing_boundaries(self):
        # A report covers a quarter, so only whole quarters can be placed before or after a date.
        for day, want in (("2023-06-30", (0, 1, 3, 4)), ("2023-07-01", (1, 0, 3, 4)), ("2023-12-31", (1, 1, 2, 4)), ("2024-01-01", (2, 0, 2, 4)), ("2025-01-01", (4, 0, 0, 4))):
            with self.subTest(day):
                self.setUp()
                self.enact(day)
                self.assertEqual(self.agree(), want)

    def test_every_cited_bill_has_an_outcome(self):
        def bills():
            return {b["outcome"]: b["bills"] for b in self.get(f"{ORG}/chains", fiscal_year=2024, citations="all")["bills"]}
        self.assertEqual(bills(), {"enacted": 2, "not_enacted": 2})
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM legislation WHERE bill_id='118-hr-90001'")
            conn.execute("DELETE FROM enacted_law WHERE law_id='119-9901'")
        self.assertEqual(bills(), {"enacted": 1, "enactment_not_confirmed": 1, "not_enacted": 1, "not_loaded": 1})
        checks = {q["id"]: q["records"] for q in self.checks()}
        self.assertEqual((checks["cited_bills_not_loaded"], checks["cited_laws_unconfirmed"]), (1, 1))

    def checks(self):
        with db.connect(self.dsn) as conn:
            return conn.execute("SELECT * FROM quality_check").fetchall()

    def test_an_enacted_law_without_reviewed_money_is_still_listed(self):
        rows = {r["law_id"]: r for r in self.get(f"{ORG}/chains", fiscal_year=2025, citations="all")["laws"]}
        self.assertIsNone(rows["119-9901"]["tagged_obligation"])
        self.assertEqual(self.get(f"{ORG}/chains/119-9901", citations="all")["funding"], [])

    def test_contested_enactment_breaks_the_chain(self):
        def change(url, page):
            for action in page.get("actions", []):
                action["actionDate"] = "2023-05-21"
        ingest.load(synthetic._mark(laws.capture_laws([LAW], changed(change))), self.dsn)
        self.assertEqual(self.one("SELECT count(*) FROM contested_record WHERE record_type='enacted_law'"), 1)
        self.assertIsNone(self.agree())
        self.assertIsNone(self.law())
        self.get(f"{ORG}/chains/{LAW}", 404)
        self.assertEqual({b["outcome"]: b["bills"] for b in self.get(f"{ORG}/chains", fiscal_year=2024)["bills"]}["enactment_not_confirmed"], 1)

    def test_losing_the_client_approval_removes_the_chain(self):
        from fiscaliq import entities
        with db.connect(self.dsn) as conn:
            for row in conn.execute("SELECT review_id FROM approved_mapping WHERE scheme='lda_client' AND org_id=%s", (ORG,)).fetchall():
                entities.revoke(conn, row["review_id"], reviewer=synthetic.REVIEWER, evidence_url="https://example.invalid/x", rationale="Fictional revocation")
        self.assertIsNone(self.agree())
        self.assertEqual(self.get(f"{ORG}/chains", fiscal_year=2024)["laws"], [])

    def test_unknown_names_and_no_causal_wording(self):
        self.get("none/chains", 404, fiscal_year=2024)
        self.get(f"{ORG}/chains/118-1", 404)
        self.get(f"{ORG}/chains", 422, fiscal_year=2022)
        self.assertIn("not that lobbying led to", self.get(f"{ORG}/chains", fiscal_year=2024)["notice"])

    def test_quarterly_timeline_retains_all_reports_and_reviewed_sources(self):
        detail = self.get(f"{ORG}/chains/{LAW}", limit=1)
        self.assertEqual(len(detail["citations"]), 1)
        self.assertEqual(sum(q["filings"] for q in detail["timeline"]), 4)
        self.assertTrue(detail["funding"])
        for row in detail["funding"]:
            self.assertTrue(row["text_url"].startswith("https://example.invalid/"))
        self.assertEqual(sum(Decimal(q["obligation"]) for q in detail["timeline"] if q["obligation"] is not None),
                         sum(Decimal(f["obligation"]) for f in detail["funding"]))

    def test_missing_link_is_distinct_from_a_zero_balance(self):
        data = self.get(f"{ORG}/chains/119-9901", citations="all")
        self.assertTrue(data["timeline"])
        self.assertTrue(all(q["obligation"] is None for q in data["timeline"]))

    def test_signed_quarter_totals_are_exact_across_large_offsets(self):
        from fiscaliq.api import chain_timeline
        from datetime import date
        rows = [{"period_end": date(2024, m, 1), "obligation": v} for m, v in
                [(1, "9999999999999999.98"), (2, "-9999999999999999.99"), (4, "1.00"), (6, "-1.00")]]
        result = chain_timeline([], rows)
        self.assertEqual([q["obligation"] for q in result], ["-0.01", "0.00"])

    def test_offline_example_matches_only_synthetic_records(self):
        import json
        from pathlib import Path
        expected = json.loads((Path(__file__).parents[1] / "chain-demo.json").read_text())
        detail = self.get(f"{ORG}/chains/{LAW}")
        for row in [detail["law"], *detail["citations"]]:
            row.pop("retrieved_at")
            row.pop("payload_sha256")
        lines = expected.pop("lines")
        self.assertEqual({q for q in lines}, {q["quarter_start"] for q in detail["timeline"] if q["obligation"] is not None or q["held_lines"]})
        for quarter, sets in lines.items():
            for show, stored in sets.items():
                page = self.get(f"{ORG}/chains/{LAW}/lines", quarter=quarter, show=show, limit=25)
                for row in [r for line in page["lines"] for r in (line, *line["pages"])]:
                    row.pop("retrieved_at")
                    row.pop("payload_sha256")
                for row in page["lines"]:
                    for key in ("public_url", "text_url"):
                        self.assertTrue(row[key] is None or row[key].startswith("https://example.invalid/"))
                self.assertEqual(stored, page)
        self.assertEqual(expected, {k: detail[k] for k in ("law", "timeline", "citations", "funding", "appropriations")})
        for collection in [[expected["law"]], expected["citations"], expected["funding"], expected["appropriations"]]:
            for row in collection:
                for key, value in row.items():
                    if key.endswith("_url"):
                        self.assertTrue(value.startswith("https://example.invalid/"))
