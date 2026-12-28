"""Approvals made before logins were required stop counting on upgrade and return only on a new review. Fictional records only."""
from datetime import date
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from fiscaliq import db, entities, ingest, laws, reconcile, reviewers, synthetic
from .support import DatabaseCase, _admin, _create
from .test_database import actions
from .test_laws import LINK

REAL = "https://api.usaspending.gov/api/v2/x"
OLD = [m for m in db.MIGRATIONS if m.name < "0012" or m.name == "schema.sql"]
LAW_URL = "https://www.govinfo.gov/content/pkg/PLAW-118publ9901/pdf/PLAW-118publ9901.pdf"


class UpgradeCase(DatabaseCase):
    kind = "production"

    def setUp(self):
        super().setUp()  # Skips without a server.
        name = _create()
        self.addCleanup(_admin, f"DROP DATABASE {name} WITH (FORCE)")
        self.dsn = make_conninfo(self.dsn, dbname=name)
        self.login = "fiscaliq_reviewer_" + uuid4().hex[:8]
        _admin(f"CREATE ROLE {self.login} LOGIN")
        self.addCleanup(self.drop_role)
        with patch.object(db, "MIGRATIONS", OLD):
            db.migrate(self.dsn, self.kind)
        url = REAL if self.kind == "production" else "https://example.invalid/x"
        ingest.load(actions(("T1", "5.00"), when="2025-01-01T00:00:00+00:00", url=url, recipient_uei="TESTUEI00001"), self.dsn)
        with db.connect(self.dsn) as conn:
            entities.add_organization(conn, "sim", "Simulated", "Energy")
            entities.add_organization(conn, "other", "Other", "Energy")

    def drop_role(self):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(self.login)))
        _admin(f"DROP ROLE {self.login}")

    def approve(self, conn, reviewer="Older Person", **changes):
        return entities.decide(conn, **{**dict(scheme="uei", identifier="TESTUEI00001", org_id="sim", decision="approved", relation="same_entity",
                                               valid_from=date(2024, 1, 1), reviewer=reviewer, evidence_url="https://sam.gov/x",
                                               rationale="Fictional approval"), **changes})

    def upgrade(self):
        db.migrate(self.dsn)
        with db.connect(self.dsn) as conn:
            reviewers.enroll(conn, "Fictional Person", self.login)

    def as_reviewer(self, run):
        with db.connect(self.dsn) as conn:
            conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(self.login)))
            return run(conn)

    def state(self):
        """Counted actions and open quarantine entries, after checking that the independent calculation agrees."""
        with db.connect(self.dsn) as conn:
            self.assertTrue(reconcile.differences(conn).empty)
            self.assertEqual(reconcile.approval_differences(conn), [])
            return (conn.execute("SELECT count(*) AS n FROM contract_action").fetchone()["n"], len(entities.quarantine(conn)))


class ProductionUpgradeTests(UpgradeCase):
    def legacy(self, **changes):
        with db.connect(self.dsn) as conn:
            return self.approve(conn, **changes)

    def test_upgrade_holds_and_a_new_review_restores(self):
        self.legacy()
        self.assertEqual(self.one("SELECT count(*) FROM contract_action"), 1)
        self.upgrade()
        self.assertEqual(self.state(), (0, 1))
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='quarantined_reviews'"), 1)
        self.assertEqual(self.one("SELECT count(*) FROM mapping_review WHERE decision='approved'"), 1)  # The log is untouched.
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person"))
        self.assertEqual(self.state(), (1, 0))
        self.assertEqual(db.migrate(self.dsn), [])
        self.assertEqual(self.state(), (1, 0))

    def test_an_enrolled_approval_survives_the_upgrade(self):
        with db.connect(self.dsn) as conn:
            reviewers.enroll(conn, "Fictional Person", self.login)
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person"))
        self.upgrade()
        self.assertEqual(self.state(), (1, 0))

    def test_enrolling_the_same_name_later_does_not_vouch_for_the_past(self):
        self.legacy(reviewer="Fictional Person")
        self.upgrade()
        self.assertEqual(self.state(), (0, 1))

    def test_rejecting_revoking_or_reassigning_settles_without_restoring(self):
        review = self.legacy()
        self.upgrade()
        for name, act, want in (
                ("reject", lambda c: self.approve(c, "Fictional Person", decision="rejected", relation=None, valid_from=None), (0, 0)),
                ("revoke", lambda c: entities.revoke(c, review, reviewer="Fictional Person", evidence_url="https://sam.gov/x", rationale="Fictional revocation"), (0, 0)),
                ("reassign", lambda c: self.approve(c, "Fictional Person", org_id="other"), (1, 0)),
                ("another period", lambda c: self.approve(c, "Fictional Person", valid_from=date(2023, 1, 1), valid_to=date(2023, 6, 30)), (0, 1))):
            with self.subTest(name):
                with db.connect(self.dsn) as conn:
                    conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(self.login)))
                    act(conn)
                    conn.execute("RESET SESSION AUTHORIZATION")
                    got = (conn.execute("SELECT count(*) AS n FROM contract_action").fetchone()["n"], len(entities.quarantine(conn)))
                    conn.rollback()
                self.assertEqual(got, want)

    def test_open_ended_review_needs_every_day_and_an_unbounded_tail(self):
        legacy = self.legacy()
        self.upgrade()
        first = self.as_reviewer(lambda c: self.approve(c, "Fictional Person", valid_to=date(2024, 2, 28)))
        self.assertEqual(self.state(), (0, 1))
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person", valid_from=date(2024, 3, 1), org_id="other"))
        self.assertEqual(self.state(), (1, 1))  # The action is covered, leap day is not.
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='quarantined_reviews'"), 1)
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person", valid_from=date(2024, 2, 29),
                                               valid_to=date(2024, 2, 29)))
        self.assertEqual(self.state(), (1, 0))
        self.as_reviewer(lambda c: entities.revoke(c, first, reviewer="Fictional Person",
                                                  evidence_url="https://sam.gov/x", rationale="Withdraw first period"))
        self.assertEqual(self.state(), (1, 1))
        self.assertEqual(self.one("SELECT review_id FROM open_quarantine"), legacy)
        self.assertEqual(self.one("SELECT review_id FROM quarantined_mapping"), legacy)
        self.assertEqual(self.one("SELECT count(*) FROM mapping_review"), 5)

    def test_shared_committee_needs_coverage_for_the_same_organization(self):
        with db.connect(self.dsn) as conn:
            conn.execute("""INSERT INTO source_entity(scheme, identifier, name, evidence)
                            SELECT 'fec_committee', 'C99999999', 'Fictional PAC', evidence FROM source_entity LIMIT 1""")
        pac = dict(scheme="fec_committee", identifier="C99999999", relation="connected_pac")
        self.legacy(**pac, valid_to=date(2024, 12, 31))
        self.upgrade()
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person", **pac, org_id="other"))
        self.assertEqual(self.state(), (0, 1))
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person", **pac, valid_from=date(2024, 1, 2)))
        self.assertEqual(self.state(), (0, 1))
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person", **pac, valid_from=date(2023, 1, 1),
                                               valid_to=date(2024, 1, 1)))
        self.assertEqual(self.state(), (0, 0))

    def test_rejection_only_covers_the_named_pair_and_dates(self):
        self.legacy(valid_to=date(2024, 12, 31))
        self.upgrade()
        reject = dict(decision="rejected", relation=None, valid_from=None)
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person", **reject, org_id="other"))
        self.assertEqual(self.state(), (0, 1))
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person", **reject, valid_to=date(2024, 12, 30)))
        self.assertEqual(self.state(), (0, 1))
        self.as_reviewer(lambda c: self.approve(c, "Fictional Person", valid_from=date(2024, 12, 31)))
        self.assertEqual(self.state(), (0, 0))  # The May action falls in the rejected period.

    def test_the_guard_is_back_and_tampering_is_detected(self):
        self.legacy()
        self.upgrade()
        insert = "INSERT INTO approved_mapping SELECT id, scheme, identifier, org_id, relation, daterange(valid_from, valid_to, '[]') FROM mapping_review"
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "follows mapping_review"), db.connect(self.dsn) as conn:
            conn.execute(insert)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "append-only"), db.connect(self.dsn) as conn:
            conn.execute("DELETE FROM quarantined_mapping")
        with db.connect(self.dsn) as conn:  # An owner who bypasses the guard still fails reconciliation.
            conn.execute("ALTER TABLE approved_mapping DISABLE TRIGGER approved_mapping_guard")
            conn.execute(insert)
        with db.connect(self.dsn) as conn:
            self.assertEqual(len(reconcile.approval_differences(conn)), 1)
            self.assertFalse(reconcile.differences(conn).empty)

    def test_fund_code_links_are_held_and_restored(self):
        def decide(conn, reviewer, decision="approved"):
            return laws.decide(conn, **LINK, decision=decision, reviewer=reviewer, locator="Section 1", evidence_url=LAW_URL, rationale="Fictional linkage")
        ingest.load(laws.capture_codes(["XA"], synthetic._laws), self.dsn)
        ingest.load(laws.capture_laws(["118-9901"], synthetic._laws), self.dsn)
        with db.connect(self.dsn) as conn:
            decide(conn, "Older Person")
        status = "SELECT status FROM law_account_link WHERE fund_code='XA' AND federal_account='999-0002'"
        self.assertEqual(self.one(status), "approved")
        self.upgrade()
        self.assertEqual(self.one(status), "reviewer_not_authenticated")
        self.assertEqual(self.one("SELECT count(*) FROM graph_record WHERE kind='law_account'"), 0)
        with db.connect(self.dsn) as conn:
            self.assertEqual(len(laws.quarantine(conn)), 1)
        self.as_reviewer(lambda c: decide(c, "Fictional Person"))
        self.assertEqual(self.one(status), "approved")
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='quarantined_reviews'"), 0)


class StatisticsTests(DatabaseCase):
    def test_a_large_load_refreshes_planner_statistics(self):
        rows = "SELECT reltuples::int FROM pg_class WHERE oid='award_action'::regclass"
        ingest.load(actions(("T0", "1.00")), self.dsn)
        self.assertEqual(self.one(rows), -1)  # Never analyzed.
        ingest.load(actions(*((f"T{i}", "1.00") for i in range(1, 220))), self.dsn)
        self.assertEqual(self.one(rows), 220)


class SyntheticUpgradeTests(UpgradeCase):
    kind = "synthetic"

    def test_fictional_approvals_are_not_held(self):
        with db.connect(self.dsn) as conn:
            self.approve(conn)
        self.upgrade()
        self.assertEqual(self.state(), (1, 0))
