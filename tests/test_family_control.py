"""Families of several pages, checked against a ledger the connector never sees. Fictional records only.

The control is a list of single actions. The source's two answers are added up from it in one way, and the
expected members in another, in SQL. Ties come back in another order on every page, as at the real source."""
import contextlib
from datetime import date
import io
import json
from unittest.mock import patch

from fiscaliq import cli, db, entities, ingest, recipients, reconcile, synthetic
from .support import DatabaseCase
from .test_api import ApiCase
from .test_laws import later

LEAD, SECOND, PLAIN = "TESTUEI00001", "TESTUEI00002", "TESTUEI00004"
T = "2100-01-0{}T00:00:00+00:00".format


def ledger(units, idle):
    """(member number, cents) per action. `idle` members net to zero through an increase and its reversal."""
    rows = []
    for n in range(1, units + 1):
        # Blocks of seven share an amount, so that ties fall on every kind of page boundary. Some members are negative.
        whole = (units // 7 - n // 7) * 1000 - 3000
        rows += [(n, whole * 100 + 37), (n, 250), (n, -250)]
    for n in range(units + 1, units + idle + 1):
        rows += [(n, 90_000), (n, -90_000)]
    return rows


class Source:
    def __init__(self, families):
        self.families, self.calls = families, []

    def __call__(self, url, body=None):
        uei = body["filters"]["recipient_search_text"][0]
        self.calls.append((uei, url))
        totals = {}
        for n, cents in self.families[uei]:
            totals[n] = totals.get(n, 0) + cents
        if url == recipients.TOTAL:
            year = body["filters"]["time_period"][0]["start_date"][:4]
            return json.dumps(dict(results=[dict(aggregated_amount=sum(c for _, c in self.families[uei]) / 100, time_period=dict(calendar_year=year))])).encode()
        rows = [dict(recipient_id=f"sim-{n}-C", uei=self.uei(uei, n), name="FICTION", amount=cents / 100) for n, cents in totals.items()]
        return json.dumps(synthetic.served(rows, body, lambda r: r["amount"], descending=True)).encode()

    @staticmethod
    def uei(lead, n):
        return lead if n == 1 else f"TEST{lead[-2:]}M{n:05}"


class FamilyControlTests(ApiCase):
    seeded = True

    def capture(self, families, when=T(1)):
        source = Source(families)
        return later(recipients.capture_families([(uei, 2024) for uei in families], source), when), source

    def unequal(self, uei, rows):
        """Members whose stored amount differs from the ledger, or that only one side has. Worked out in SQL."""
        with db.connect(self.dsn) as conn:
            conn.execute("CREATE TEMP TABLE ledger (member_uei text, cents bigint) ON COMMIT DROP")
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO ledger VALUES (%s, %s)", [(Source.uei(uei, n), c) for n, c in rows])
            return conn.execute("""SELECT coalesce(l.member_uei, m.member_uei) AS member, l.n, m.obligation
                FROM (SELECT member_uei, sum(cents) / 100.0 AS n FROM ledger GROUP BY 1) l
                FULL JOIN (SELECT * FROM recipient_family_member WHERE family_id=%s) m USING (member_uei) WHERE l.n IS DISTINCT FROM m.obligation""",
                                (f"{uei}:2024",)).fetchall()

    def test_three_pages_equal_the_ledger(self):
        rows = ledger(240, 40)
        capture, source = self.capture({LEAD: rows})
        self.assertEqual(capture["withheld"], [])
        plain = [r["recipient_id"] for page in (1, 2, 3) for r in json.loads(source(recipients.MEMBERS, dict(limit=100, page=page, filters=dict(recipient_search_text=[LEAD]))))["results"]]
        self.assertLess(len(set(plain)), 280)  # Read page by page without care, this family loses members.
        ingest.load(capture, self.dsn)
        self.assertEqual(self.one("SELECT source_rows FROM recipient_family WHERE family_id=%s", (f"{LEAD}:2024",)), 280)
        self.assertEqual(self.unequal(LEAD, rows), [])
        self.assertTrue(self.unequal(LEAD, rows + [(280, 1)]))  # The control does see a single cent.
        self.assertTrue(self.unequal(LEAD, rows + [(281, 0)]))  # And a missing member without money.
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.family_differences(conn) + reconcile.recipient_year_differences(conn), [])
        self.assertEqual(self.one("SELECT count(*) FROM family_standing WHERE searched_uei=%s AND year=2024 AND standing='undecided'", (LEAD,)), 279)

    def test_an_unresolved_family_is_asked_once_and_does_not_stop_the_rest(self):
        with db.connect(self.dsn) as conn:
            before = conn.execute("SELECT * FROM recipient_family_member WHERE family_id=%s ORDER BY 1, 2", (f"{LEAD}:2024",)).fetchall()
        good = ledger(120, 5)
        capture, source = self.capture({LEAD: ledger(60, 150), SECOND: good})  # 150 members tie at zero and fit no page.
        self.assertEqual([(w["native_id"], w["reason"]) for w in capture["withheld"]], [(f"{LEAD}:2024", "family_rows_not_separable")])
        # Three pages and no second reading. The ties that do fit a page are read again first.
        asked = [url for uei, url in source.calls if uei == LEAD]
        self.assertNotIn(recipients.TOTAL, asked)
        self.assertLess(len(asked), 6)
        ingest.load(capture, self.dsn)
        self.assertEqual(self.unequal(SECOND, good), [])
        with db.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT * FROM recipient_family_member WHERE family_id=%s ORDER BY 1, 2", (f"{LEAD}:2024",)).fetchall(), before)
            self.assertEqual(reconcile.refresh_differences(conn), [])
        standing = "SELECT standing FROM refresh_standing WHERE native_id=%s"
        self.assertEqual(self.one(standing, (f"{LEAD}:2024",)), "earlier_snapshot")
        # Fewer ties at a later reading settle it.
        rows = ledger(60, 30)
        ingest.load(self.capture({LEAD: rows}, T(2))[0], self.dsn)
        self.assertEqual(self.unequal(LEAD, rows), [])
        self.assertEqual(self.one("SELECT count(*) FROM refresh_standing WHERE native_id=%s", (f"{LEAD}:2024",)), 0)


class WaitingTests(DatabaseCase):
    """What a capture asks for when nothing is named. A refusal must not be repeated on every run."""
    def setUp(self):
        super().setUp()
        with db.connect(self.dsn) as conn:
            entities.add_organization(conn, "fiction", "Fiction", "Energy")
            conn.execute("INSERT INTO ingest_run(source, scope, capture_sha256) VALUES ('USAspending', '{}', %s)", ("0" * 64,))
        ingest.load(synthetic._mark(recipients.capture_families([(PLAIN, 2023)], synthetic._families)), self.dsn)
        with db.connect(self.dsn) as conn:
            entities.decide(conn, scheme="uei", identifier=PLAIN, org_id="fiction", decision="approved", relation="same_entity", valid_from=date(2023, 1, 1),
                            valid_to=date(2025, 12, 31), reviewer=synthetic.REVIEWER, evidence_url="https://example.invalid/x", rationale="Fictional decision.")
        ingest.load(later(recipients.capture_families([(PLAIN, 2024)], Source({PLAIN: ledger(1, 150)}))), self.dsn)

    def waiting(self, *args, **kwargs):
        with db.connect(self.dsn) as conn:
            return recipients.searchable(conn, *args, **kwargs)[0]

    def test_a_refused_year_waits_for_a_person(self):
        years = recipients.YEARS
        self.assertEqual(self.waiting([], years), [(PLAIN, 2025)])
        self.assertEqual(self.waiting([], years, retry=True), [(PLAIN, 2024), (PLAIN, 2025)])
        self.assertIn((PLAIN, 2024), self.waiting([PLAIN], years))  # Named by a person, it is asked for again.

    def test_the_command_says_what_it_left_out(self):
        asked = []

        def run(*args):
            with patch.dict("os.environ", FISCALIQ_DATABASE_URL=self.dsn), patch.object(cli, "_write", lambda *a: None), \
                    patch.object(cli.recipients, "capture_families", lambda wanted, transport: asked.append(wanted)), contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main(["capture-families", "unused", *args])
            return out.getvalue()
        self.assertIn(f"Left out 1 refused before: {PLAIN}:2024. Name them or use --retry-refused", run())
        self.assertEqual(run("--retry-refused") + run(PLAIN, "--year", "2024"), "")
        self.assertEqual(asked, [[(PLAIN, 2025)], [(PLAIN, 2024), (PLAIN, 2025)], [(PLAIN, 2024)]])

    def test_profiles_and_awards_follow_the_same_rule(self):
        def unlisted(url, body=None):
            return json.dumps(dict(results=[], page_metadata=dict(hasNext=False))).encode()
        with db.connect(self.dsn) as conn:
            self.assertEqual(recipients.unnamed(conn), [PLAIN])
        ingest.load(later(recipients.capture_profiles([PLAIN], unlisted)), self.dsn)
        with db.connect(self.dsn) as conn:
            self.assertEqual((recipients.unnamed(conn), recipients.unnamed(conn, retry=True)), ([], [PLAIN]))


del ApiCase, DatabaseCase
