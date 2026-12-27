"""Database logins as reviewer identity, and settling contested records. Fictional records only."""
from datetime import date
from uuid import uuid4

import psycopg
from psycopg import sql

from fiscaliq import db, entities, ingest, reconcile, reviewers
from .support import DatabaseCase, _admin
from .test_database import actions

WHEN = "2025-01-01T00:00:00+00:00"
REAL = "https://api.usaspending.gov/api/v2/x"
KEY = dict(record_type="award_action", native_id="T1")


class ReviewerCase(DatabaseCase):
    kind = "production"

    def setUp(self):
        super().setUp()
        self.login = "fiscaliq_reviewer_" + uuid4().hex[:8]
        _admin(f"CREATE ROLE {self.login} LOGIN")
        # Runs before the database is dropped, and grants would otherwise keep the role alive.
        self.addCleanup(self.drop_role)
        with db.connect(self.dsn) as conn:
            reviewers.enroll(conn, "Fictional Person", self.login)

    def drop_role(self):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(self.login)))
        _admin(f"DROP ROLE {self.login}")

    def as_reviewer(self, run):
        """Run with the reviewer as the session's login, as a real connection would."""
        with db.connect(self.dsn) as conn:
            conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(self.login)))
            return run(conn)

    def load(self, *amounts, when=WHEN):
        for amount in amounts:
            ingest.load(actions(("T1", amount), when=when, url=REAL, recipient_uei="TESTUEI00001"), self.dsn)

    def resolve(self, amount, conn=None, **changes):
        def run(conn):
            item, = reviewers.contested(conn)
            kept = next(c["revision"] for c in item["contents"] if c["differs"]["obligation"] == amount)
            return reviewers.resolve(conn, **{**KEY, **dict(keep=kept, seen=[c["revision"] for c in item["contents"]], reviewer="Fictional Person",
                                                            evidence_url="https://www.usaspending.gov/award/x", rationale="Fictional comparison"), **changes})
        return run(conn) if conn else self.as_reviewer(run)

    def state(self):
        with db.connect(self.dsn) as conn:
            open_ = {r["evidence"] for r in conn.execute("SELECT evidence FROM contested_record")}
            self.assertEqual(reconcile._contested(conn) & {conn.execute("SELECT evidence FROM award_action").fetchone()["evidence"]}, open_)
            return str(conn.execute("SELECT obligation FROM award_action").fetchone()["obligation"]), bool(open_)


class IdentityTests(ReviewerCase):
    def approve(self, conn, **changes):
        return entities.decide(conn, **{**dict(scheme="uei", identifier="TESTUEI00001", org_id="sim", decision="approved", relation="same_entity",
                                               valid_from=date(2024, 1, 1), reviewer="Fictional Person", evidence_url="https://sam.gov/x",
                                               rationale="Fictional approval"), **changes})

    def setUp(self):
        super().setUp()
        self.load("5.00")
        with db.connect(self.dsn) as conn:
            entities.add_organization(conn, "sim", "Simulated", "Energy")

    def test_the_database_records_who_decided(self):
        self.as_reviewer(self.approve)
        self.assertEqual(self.one("SELECT login FROM mapping_review"), self.login)
        self.assertEqual(self.one("SELECT count(*) FROM contract_action"), 1)
        self.assertEqual(self.one("SELECT records FROM quality_check WHERE id='unauthenticated_reviews'"), 0)

    def test_nobody_else_can_use_an_enrolled_name(self):
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "own login"), db.connect(self.dsn) as conn:
            self.approve(conn)
        with db.connect(self.dsn) as conn:
            conn.execute("INSERT INTO reviewer(name, role) VALUES ('Other Person', 'reviewer')")
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "another reviewer"):
            self.as_reviewer(lambda c: self.approve(c, reviewer="Other Person", decision="rejected", relation=None, valid_from=None))

    def test_unenrolled_approval_cannot_enter_totals(self):
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "authenticated"), db.connect(self.dsn) as conn:
            self.approve(conn, reviewer="Other Person")
        self.assertEqual(self.one("SELECT count(*) FROM contract_action"), 0)

    def test_a_reviewer_cannot_forge_or_load(self):
        for statement in ("INSERT INTO approved_mapping SELECT * FROM approved_mapping", "UPDATE award_action SET obligation=1", "DELETE FROM provenance",
                          "UPDATE reviewer SET login=NULL", "INSERT INTO reviewer(name, role) VALUES ('New Person','x')",
                          "UPDATE mapping_review SET login='x'"):
            with self.subTest(statement), self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.as_reviewer(lambda c: c.execute(statement))

    def test_shadow_tables_do_not_fool_the_checks(self):
        def attack(conn):
            conn.execute("CREATE TEMP TABLE dataset AS SELECT 'synthetic'::text AS kind")
            conn.execute("CREATE TEMP TABLE reviewer AS SELECT 99::bigint AS id, 'Other Person'::text AS name, session_user::text AS login")
            conn.execute("""INSERT INTO mapping_review(scheme, identifier, org_id, decision, reviewer_id, evidence_url, rationale, observed_name)
                VALUES ('uei','TESTUEI00001','sim','rejected',(SELECT id FROM public.reviewer WHERE name='Other Person'),'https://x','Fictional decision','')""")
        with db.connect(self.dsn) as conn:
            conn.execute("INSERT INTO reviewer(name, role) VALUES ('Other Person','reviewer')")
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "another reviewer"):
            self.as_reviewer(attack)

    def test_enrollment_rules(self):
        owner = self.one("SELECT current_user::text")
        for name, login in (("Some Person", owner), ("Some Person", "no_such_login"), ("GPT Bot", self.login), ("Fictional Person", "postgres")):
            with self.subTest(login), self.assertRaises((psycopg.Error, ValueError)), db.connect(self.dsn) as conn:
                reviewers.enroll(conn, name, login)
        with db.connect(self.dsn) as conn:
            reviewers.enroll(conn, "Fictional Person", self.login)  # Safe to repeat.
        for statement in ("UPDATE reviewer SET login=NULL", "UPDATE reviewer SET name='Other Name'", "DELETE FROM reviewer"):
            with self.assertRaises(psycopg.errors.RaiseException), db.connect(self.dsn) as conn:
                conn.execute(statement)


class ResolutionTests(ReviewerCase):
    def test_missing_comparison_cannot_settle_a_conflict(self):
        self.load("5.00", "-9.00")
        with self.assertRaisesRegex(ValueError, "Compare"):
            self.resolve("-9.00", seen=None)
        self.assertEqual(self.one("SELECT count(*) FROM contested_resolution"), 0)

    def test_keeping_the_accepted_content(self):
        self.load("5.00", "9.00")
        self.assertEqual(self.state(), ("5.00", True))
        self.resolve("5.00")
        self.assertEqual(self.state(), ("5.00", False))
        self.load("9.00")  # The same file again raises no new question.
        self.assertEqual(self.state(), ("5.00", False))
        with db.connect(self.dsn) as conn:
            self.assertEqual(reviewers.apply(conn), 0)

    def test_adopting_the_other_content(self):
        self.load("5.00", "9.00")
        self.resolve("9.00")
        self.assertEqual(self.state(), ("5.00", True))  # Held out until the operator applies it.
        with db.connect(self.dsn) as conn:
            self.assertEqual((reviewers.apply(conn), reviewers.apply(conn)), (1, 0))
        self.assertEqual(self.state(), ("9.00", False))
        self.assertEqual(self.one("SELECT basis FROM revision_event ORDER BY id DESC LIMIT 1"), "review")
        self.load("5.00")
        self.assertEqual(self.state(), ("9.00", False))

    def test_newer_evidence_overrides_a_resolution(self):
        self.load("5.00", "9.00")
        self.resolve("5.00")
        self.load("9.00", when="2025-02-01T00:00:00+00:00")
        self.assertEqual(self.state(), ("9.00", False))

    def test_a_third_content_reopens_and_blocks_a_pending_choice(self):
        self.load("5.00", "9.00")
        self.resolve("9.00")
        self.load("7.00")
        with db.connect(self.dsn) as conn:
            self.assertEqual(reviewers.apply(conn), 0)
        self.assertEqual(self.state(), ("5.00", True))
        self.resolve("7.00")
        with db.connect(self.dsn) as conn:
            self.assertEqual(reviewers.apply(conn), 1)
        self.assertEqual(self.state(), ("7.00", False))

    def test_decisions_name_every_content_and_an_authenticated_person(self):
        self.load("5.00", "9.00")
        for changes, error in ((dict(seen=["0" * 64]), ValueError), (dict(keep="0" * 64), ValueError), (dict(evidence_url="https://example.com/"), psycopg.Error),
                               (dict(rationale="short"), psycopg.Error), (dict(native_id="T2"), ValueError)):
            with self.subTest(changes), self.assertRaises(error):
                self.resolve("5.00", **changes)
        for name in ("Other Person", "Fictional Person"):
            with self.subTest(name), self.assertRaises(psycopg.errors.RaiseException), db.connect(self.dsn) as conn:
                self.resolve("5.00", conn, reviewer=name)
        self.load("7.00")
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "changed since"):
            self.as_reviewer(lambda c: c.execute("""INSERT INTO contested_resolution(accepted, kept, rejected, basis, order_at, evidence_url, rationale, reviewer_id)
                SELECT previous, previous, ARRAY[observed], basis, order_at, 'https://www.usaspending.gov/x', 'Fictional comparison',
                (SELECT id FROM reviewer LIMIT 1) FROM open_conflict LIMIT 1"""))
