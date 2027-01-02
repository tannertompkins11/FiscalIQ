"""Loading, revisions, reviews and totals against real PostgreSQL. Fictional records only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import tempfile
from pathlib import Path

import psycopg
from pydantic import ValidationError

from fiscaliq import db, entities, ingest, reconcile, synthetic
from pipeline import generate
from .support import DatabaseCase

URL = "https://example.invalid/synthetic/x"
UEI = "TESTUEI99999"


def actions(*items, when="2025-01-01T00:00:00+00:00", url=URL, **changes):
    records = [dict(type="award_action", native_id=key, page=0, fields=dict(dict(
        transaction_id=key, award_id="SIM", recipient_uei=UEI, awarding_agency="Fictional", action_date="2024-05-01",
        modification="0", obligation=amount), **changes)) for key, amount in items]
    return dict(status="unreviewed", source="USAspending", scope={}, excluded={}, records=records,
                pages=[dict(public_url=url, retrieved_at=when, payload_sha256="0" * 64)])


def filing(key, kind="Q1", amount="100.00", posted="2024-04-20T00:00:00+00:00", amendment=False):
    return dict(type="lda_filing", native_id=key, page=0, fields=dict(
        filing_uuid=key, registrant_id="1", client_id="2", client_name="Sim", filing_type=kind, filing_year=2024,
        quarter=1, amendment=amendment, posted_at=posted, amount_kind="in_house_expense", amount=amount,
        issues=["Energy", "Taxes"], citations=[]))


class LoadTests(DatabaseCase):
    def load(self, capture):
        result = ingest.load(capture, self.dsn)
        return {k: v for k, v in result.items() if k != "run" and v}

    def amount(self):
        return self.one("SELECT sum(obligation) FROM award_action")

    def test_reload_changes_nothing(self):
        self.assertEqual(self.load(actions(("a", "200"), ("b", "-45"))), {"inserted": 2})
        self.assertEqual(self.load(actions(("a", "200.00"), ("b", "-45.0"), when="2025-02-01T00:00:00+00:00")), {"unchanged": 2})
        self.assertEqual(self.amount(), 155)
        self.assertEqual(self.one("SELECT count(*) FROM provenance"), 2)

    def test_revisions_stale_captures_and_reversion(self):
        self.load(actions(("a", "100"), when="2025-01-10T00:00:00+00:00"))
        self.assertEqual(self.load(actions(("a", "90"), when="2025-01-20T00:00:00+00:00")), {"revised": 1})
        self.assertEqual(self.load(actions(("a", "80"), when="2025-01-15T00:00:00+00:00")), {"stale": 1})
        self.assertEqual(self.amount(), 90)
        self.assertEqual(self.load(actions(("a", "100"), when="2025-01-30T00:00:00+00:00")), {"revised": 1})
        self.assertEqual(self.amount(), 100)
        self.assertEqual(self.one("SELECT count(*) FROM provenance"), 3)
        self.assertEqual(self.one("SELECT string_agg(outcome, ',' ORDER BY id) FROM revision_event"),
                         "inserted,revised,stale,revised")

    def test_later_cycle_profile_wins_in_any_load_order(self):
        def profile(cycle, name, when):
            capture = actions(when=when)
            capture.update(source="FEC", records=[dict(type="fec_committee", native_id="C99900001", page=0, fields=dict(
                committee_id="C99900001", name=name, cycle=cycle, committee_type="H", designation=None,
                organization_type=None, connected_organization=None))])
            return self.load(capture)
        self.assertEqual(profile(2026, "NEW", "2025-01-01T00:00:00+00:00"), {"inserted": 1})
        self.assertEqual(profile(2024, "OLD", "2025-01-02T00:00:00+00:00"), {"stale": 1})
        self.assertEqual(profile(2024, "OLD", "2025-01-03T00:00:00+00:00"), {"unchanged": 1})
        self.assertEqual(profile(2026, "NEW", "2025-01-01T12:00:00+00:00"), {"unchanged": 1})
        self.assertEqual(profile(2026, "RENAMED", "2025-01-04T00:00:00+00:00"), {"revised": 1})
        self.assertEqual(self.one("SELECT name FROM source_entity"), "RENAMED")
        self.assertEqual(self.one("SELECT count(*) FROM revision_event"), 3)

    def test_failed_batch_leaves_only_a_failed_run(self):
        for bad in (actions(("a", "1"), ("a", "2")), actions(("a", "1"), extra="x"), actions(("a", "NaN")),
                    actions(("a", "1.001")), actions(("a", "1"), recipient_uei="bad")):
            with self.assertRaises((ValueError, ValidationError)):
                self.load(bad)
        broken = actions(("a", "1"), ("b", "2"))
        broken["pages"].append(dict(broken["pages"][0], payload_sha256="bad"))
        broken["records"][1]["page"] = 1  # The first record is written before the database rejects the second.
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.load(broken)
        self.assertEqual(self.one("SELECT count(*) FROM award_action"), 0)
        self.assertEqual(self.one("SELECT count(*) FROM provenance"), 0)
        self.assertEqual(self.one("SELECT count(*) FROM ingest_run WHERE status='failed'"), 6)

    def test_error_log_omits_free_text(self):
        with self.assertRaises(ValueError):
            self.load(actions(("a", "1"), private_note="discard me"))
        self.assertEqual(self.one("SELECT error FROM ingest_run"), "ValidationError")

    def test_concurrent_loads(self):
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda _: self.load(actions(("a", "5"), ("b", "6"))), range(6)))
        self.assertEqual(sum(r.get("inserted", 0) for r in results), 2)
        self.assertEqual(self.amount(), 11)

    def test_real_urls_cannot_enter_a_synthetic_database(self):
        with self.assertRaisesRegex(psycopg.Error, "does not belong"):
            self.load(actions(("a", "1"), url="https://api.usaspending.gov/api/v2/transactions/"))

    def test_history_is_append_only(self):
        self.load(actions(("a", "1")))
        for statement in ("DELETE FROM provenance", "UPDATE provenance SET revision='x'", "DELETE FROM revision_event",
                          "UPDATE dataset SET kind='production'"):
            with self.assertRaises(psycopg.Error), db.connect(self.dsn) as conn:
                conn.execute(statement)

    def lobbying(self, *filings):
        capture = actions()
        capture.update(source="LDA", records=list(filings))
        self.load(capture)
        with db.connect(self.dsn) as conn:
            entities.add_organization(conn, "sim", "Sim", "Energy")
            entities.decide(conn, scheme="lda_client", identifier="2", org_id="sim", decision="approved", relation="same_entity",
                            reviewer="Fictional Reviewer", evidence_url=URL, rationale="Fictional approval", valid_from=date(2024, 1, 1))
            self.assertTrue(reconcile.differences(conn).empty)
        return self.one("SELECT sum(in_house_expense) FROM lobbying")

    def test_amendment_replaces_original(self):
        self.assertEqual(self.lobbying(filing("a"), filing("b", "1A", "60.00", "2024-06-01T00:00:00+00:00", True)), 60)

    def test_ambiguous_originals_are_excluded(self):
        self.assertIsNone(self.lobbying(filing("a"), filing("b", "Q1", "60.00", "2024-06-01T00:00:00+00:00")))
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='ambiguous_filings'"), 1)


class ProductionTests(DatabaseCase):
    kind = "production"

    def test_fixtures_and_foreign_hosts_are_rejected(self):
        for url in (URL, "https://example.com/x", "https://lda.gov/x?api_key=1", "https://lda.gov.example.com/"):
            with self.assertRaises(psycopg.Error):
                ingest.load(actions(("a", "1"), url=url), self.dsn)
        with self.assertRaises(ValueError):
            synthetic.seed(self.dsn)
        with self.assertRaises(ValueError):
            db.migrate(self.dsn, "synthetic")
        self.assertEqual(db.migrate(self.dsn), [])


class ReviewTests(DatabaseCase):
    seeded = True

    def decide(self, conn, **changes):
        return entities.decide(conn, **dict(dict(
            scheme="uei", identifier="TESTUEI00009", org_id="arcwell-union", decision="approved", relation="same_entity",
            reviewer="Fictional Reviewer", evidence_url=URL, rationale="Fictional approval", valid_from=date(2024, 1, 1)), **changes))

    def test_totals_match_the_published_fixture(self):
        with db.connect(self.dsn) as conn:
            rows = {(r["name"], r["year"]): r for r in conn.execute("SELECT * FROM organization_year")}
            for want in generate():
                got = rows[want["org"], want["year"]]
                for measure in ("obligations", "lobbying", "contributions"):
                    self.assertEqual(got[measure], want[measure], (want["id"], measure))
            self.assertTrue(reconcile.differences(conn).empty)

    def test_original_reporting_queries_still_run(self):
        with db.connect(self.dsn) as conn:
            first = (db.SQL / "queries.sql").read_text().split(";")[0]
            rows = conn.execute(first).fetchall()
        self.assertEqual(len(rows), 24)
        self.assertEqual(sum(r["net_obligations"] for r in rows if r["calendar_year"] == 2025), 2023000000)

    def test_approval_period_and_revocation(self):
        query = "SELECT sum(obligation) FROM contract_action WHERE org_id='arcwell-union' AND recipient_uei='TESTUEI00009'"
        self.assertIsNone(self.one(query))
        with db.connect(self.dsn) as conn:
            review = self.decide(conn, valid_to=date(2024, 12, 31))
        self.assertEqual(self.one(query), 8_000_000)
        with db.connect(self.dsn) as conn:
            self.assertTrue(reconcile.differences(conn).empty)
            entities.revoke(conn, review, reviewer="Fictional Reviewer", evidence_url=URL, rationale="Fictional withdrawal")
        self.assertIsNone(self.one(query))
        self.assertEqual(self.one("SELECT count(*) FROM mapping_review WHERE identifier='TESTUEI00009'"), 2)

    def test_one_owner_per_recipient_and_period(self):
        with self.assertRaises(psycopg.errors.ExclusionViolation), db.connect(self.dsn) as conn:
            self.decide(conn, identifier="TESTUEI00001")

    def test_shared_committee_counts_once_across_organizations(self):
        with db.connect(self.dsn) as conn:
            self.decide(conn, scheme="fec_committee", identifier="C99900001", relation="connected_pac", valid_from=date(2023, 1, 1))
            total = conn.execute("""SELECT sum(amount) AS n FROM pac_giving g WHERE EXISTS (SELECT 1 FROM affiliation a
                WHERE a.pac_id=g.pac_id)""").fetchone()["n"]
            per_org = conn.execute("SELECT sum(contributions) AS n FROM organization_year").fetchone()["n"]
            gifts = conn.execute("SELECT sum(amount) AS n FROM graph_record WHERE kind='pac_contribution'").fetchone()["n"]
        self.assertEqual(gifts, total)
        self.assertGreater(per_org, total)

    def test_invalid_decisions(self):
        for change in (dict(reviewer="Claude Code"), dict(reviewer="GPT Reviewer"), dict(reviewer="Solo"), dict(rationale="ok"),
                       dict(relation=None), dict(relation="connected_pac"), dict(identifier="TESTUEI88888"), dict(valid_from=None),
                       dict(evidence_url="note"), dict(valid_to=date(2020, 1, 1))):
            with self.assertRaises((ValueError, psycopg.Error), msg=change), db.connect(self.dsn) as conn:
                self.decide(conn, **change)

    def test_approvals_cannot_bypass_the_review_log(self):
        for statement in ("DELETE FROM approved_mapping", "UPDATE approved_mapping SET org_id='crest-bay'", "DELETE FROM mapping_review",
                          "INSERT INTO approved_mapping VALUES (1,'uei','TESTUEI00009','crest-bay','same_entity','[2023-01-01,)')"):
            with self.assertRaises(psycopg.Error), db.connect(self.dsn) as conn:
                conn.execute(statement)

    def test_proposals_do_not_count(self):
        with db.connect(self.dsn) as conn:
            pending = {r["identifier"]: r for r in entities.queue(conn)}
        self.assertEqual(set(pending), {"C99900009", "2077", "TESTUEI00009", "TESTUEI00101"})
        self.assertLess(pending["2077"]["score"], 1)
        self.assertEqual(self.one("SELECT count(*) FROM lobbying WHERE client_id='2077'"), 0)

    def test_scores(self):
        self.assertEqual(entities.score("MERIDIAN VALE, INC.", "Meridian Vale")[0], 1.0)
        self.assertEqual(entities.score("Meridian Vale Employees Political Action Committee", "Meridian Vale", "fec_committee")[0], 1.0)
        self.assertLess(entities.score("Arcwell Union Foundation", "Arcwell Union")[0], 1.0)
        self.assertLess(entities.score("Crest Bay", "Solara Ridge")[0], entities.THRESHOLD)

    def test_unreconciled_report_is_flagged(self):
        self.assertEqual(self.one("SELECT count(*) FROM fec_reconciliation WHERE difference<>0 AND committee_id<>'C99900009'"), 0)
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='unreconciled_reports'"), 3)

    def test_mismatched_mapped_report_excluded_from_every_total(self):
        with db.connect(self.dsn) as conn:
            row = conn.execute("""UPDATE fec_report SET contributions_reported=contributions_reported+0.01
                WHERE committee_id='C99900001' AND report_year=2024 AND report_type='M1' AND most_recent
                RETURNING file_number""").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(conn.execute("""SELECT count(*) AS n FROM pac_giving g
                JOIN fec_disbursement d ON d.sub_id=g.transaction_id WHERE d.file_number=%s""",
                (row["file_number"],)).fetchone()["n"], 0)
            self.assertEqual(conn.execute("""SELECT contributions_count AS n FROM organization_year
                WHERE org_id='meridian-vale' AND year=2024""").fetchone()["n"], 1)
            self.assertEqual(conn.execute("""SELECT count(*) AS n FROM graph_record
                WHERE kind='pac_contribution' AND src_id='C99900001'
                AND on_date BETWEEN '2024-01-01' AND '2024-06-30'""").fetchone()["n"], 0)
            self.assertEqual(conn.execute("""SELECT effect FROM quality_check
                WHERE id='unreconciled_reports'""").fetchone()["effect"], "excluded")
            self.assertTrue(reconcile.differences(conn).empty)

    def test_negative_cent_is_distinct_from_missing(self):
        with db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM award_action WHERE transaction_id <> 'CONT_TX_SIM_1_2024_0'")
            conn.execute("UPDATE award_action SET obligation=-0.01")
            conn.execute("""CREATE OR REPLACE VIEW contract_action AS
                SELECT a.transaction_id, a.award_id, m.org_id, a.action_date, a.obligation, a.evidence,
                a.recipient_uei, a.awarding_agency, m.review_id
                FROM award_action a JOIN approved_mapping m ON false""")
            self.assertEqual(reconcile.differences(conn)['pandas'].tolist(), [-1])

    def test_cents_do_not_wrap_at_signed_64_bits(self):
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE award_action SET obligation=9999999999999999.99")
            conn.execute("""INSERT INTO award_action
                SELECT transaction_id || '.' || i, award_id, recipient_uei, awarding_agency, action_date,
                modification, obligation, evidence FROM award_action CROSS JOIN generate_series(1,12) i""")
            self.assertTrue(reconcile.differences(conn).empty)

    def test_pandas_catches_a_changed_total(self):
        with db.connect(self.dsn) as conn:
            conn.execute("""CREATE OR REPLACE VIEW lda_effective AS SELECT f.*, 1::bigint AS position, 1::bigint AS originals,
                false AS ambiguous FROM lda_filing f""")  # Counts both versions of amended reports.
            self.assertEqual(set(reconcile.differences(conn).measure), {"lobbying"})

    def test_export(self):
        with tempfile.TemporaryDirectory() as folder, db.connect(self.dsn) as conn:
            path = reconcile.export(conn, folder)
            self.assertIn("synthetic", path.name)
            self.assertEqual(len(path.read_text().splitlines()), 25)
            self.assertTrue(Path(str(path).replace(".csv", ".manifest.json")).exists())
            with self.assertRaises(ValueError):
                reconcile.export(conn, db.SQL.parent / "out")
