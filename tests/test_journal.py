"""Large captures over several sessions. Fictional records only."""
import contextlib
from datetime import date
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from fiscaliq import cli, ingest, spending
from fiscaliq.journal import JournaledCapture, Paused, SourceChanged
from fiscaliq.transport import SourceError
from .test_api import ApiCase
from .test_exact_sources import paged
from .test_funding import AWARD, by_type, edited
from .test_laws import later
from .test_quarter_lines import money_lines


def rows(count):
    return [r for n in range(count) for r in money_lines(f"{n % 7 - 2}.{n % 90 + 10}", activity=f"{n % 40:04}", period=9 if n < count // 2 else 12)]


class JournalCase(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "private" / "x.journal"
        self.calls = 0

    def counted(self, transport):
        def run(url, body=None):
            self.calls += 1
            return transport(url, body)
        return run

    def session(self, transport, budget=1000, awards=(AWARD,)):
        made = []

        def capture(*given):
            made.append(spending.journal(self.path, budget)(*given))
            return made[0]
        try:
            return spending.capture_funding(awards, self.counted(transport), capture)
        finally:
            for item in made:
                item.close()

    def finish(self, transport, budget):
        for sessions in range(1, 500):
            try:
                return self.session(transport, budget), sessions
            except Paused:
                pass
        self.fail("Never finished")


class JournalTests(JournalCase):
    def test_more_rows_than_one_sitting_allows(self):
        source = paged(rows(2350))
        with self.assertRaisesRegex(ValueError, "resumable"):
            spending.capture_funding([AWARD], source)
        capture, sessions = self.finish(source, 5)
        self.assertGreater(sessions, 4)
        award, = by_type(capture, "award_funding")
        self.assertEqual(sum(r["source_rows"] for r in award["lines"]), 2350)
        self.assertEqual(sum(Decimal(r["obligation"]) for r in award["lines"]), Decimal(award["account_obligation"]))
        self.assertEqual(capture["checks"]["sessions"], sessions)
        used = [p["request"]["page"] for p in capture["pages"] if p["public_url"] == spending.FUNDING and p["request"]["limit"] == 100]
        self.assertEqual(used, list(range(1, 25)))

    def test_sessions_give_the_same_records_as_one_sitting(self):
        source = paged(rows(730))
        whole = spending.capture_funding([AWARD], source)
        parts, _ = self.finish(source, 1)
        self.assertEqual(parts["records"], whole["records"])
        self.assertEqual([(p["public_url"], p.get("request"), p["payload_sha256"]) for p in parts["pages"]],
                         [(p["public_url"], p.get("request"), p["payload_sha256"]) for p in whole["pages"]])

    def test_saved_pages_are_not_asked_for_again(self):
        source = paged(rows(2350))
        with self.assertRaises(Paused):
            self.session(source, 10)
        self.calls = 0
        checks = self.session(source)["checks"]
        # The 10 saved responses are asked for once more, by the final check. One extra: the last of them, before going on.
        self.assertEqual(self.calls, checks["responses"] - 10 + 1 + checks["rechecked"])
        self.assertEqual(checks["rechecked"], checks["responses"])

    def test_a_failure_keeps_what_was_read(self):
        source, fail = paged(rows(900)), [True]

        def flaky(url, body=None):
            if body and body.get("page") == 6 and fail:
                raise SourceError("api.usaspending.gov unreachable")
            return source(url, body)
        with self.assertRaises(SourceError):
            self.session(flaky)
        fail.clear()
        self.calls = 0
        checks = self.session(flaky)["checks"]
        self.assertEqual(checks["sessions"], 2)
        self.assertEqual(self.calls, checks["responses"] - 6 + 1 + checks["rechecked"])  # The award and 5 pages were saved.

    def test_a_torn_last_line_is_dropped(self):
        source = paged(rows(900))
        with self.assertRaises(Paused):
            self.session(source, 5)
        with self.path.open("ab") as out:
            out.write(b'{"kind":"response","page":{"public')
        self.assertEqual(sum(r["source_rows"] for r in by_type(self.session(source), "award_funding")[0]["lines"]), 900)

    def test_damage_anywhere_else_is_refused(self):
        source = paged(rows(900))
        with self.assertRaises(Paused):
            self.session(source, 6)
        good = self.path.read_bytes().splitlines(keepends=True)
        amount = next(n for n, line in enumerate(good) if b"transaction_obligated_amount" in line)
        for name, lines in dict(edited=[*good[:amount], good[amount].replace(b'"transaction_obligated_amount":"', b'"transaction_obligated_amount":"1', 1), *good[amount + 1:]],
                                removed=good[:amount] + good[amount + 1:], swapped=[*good[:-2], good[-1], good[-2]], repeated=good + [good[-1]],
                                noise=[good[0], b"[]\n", *good[1:]], header=good[1:]).items():
            with self.subTest(name), self.assertRaisesRegex(SourceError, "start again"):
                self.path.write_bytes(b"".join(lines))
                self.session(source)

    def test_a_journal_serves_one_capture_only(self):
        with self.assertRaises(Paused):
            self.session(paged(rows(900)), 3)
        with self.assertRaisesRegex(SourceError, "another capture"):
            self.session(paged(rows(900)), awards=(AWARD, "CONT_AWD_SIM_1_2023"))

    def test_two_sessions_cannot_share_a_journal(self):
        scope = ("USAspending", dict(awards=[AWARD]), None)
        with spending.journal(self.path, 1)(*scope), self.assertRaisesRegex(SourceError, "Another session"):
            spending.journal(self.path, 1)(*scope)

    def test_any_change_at_the_source_stops_the_capture(self):
        before = rows(900)
        first = [dict(before[0], transaction_obligated_amount="123.45"), *before[1:]]
        for name, after in dict(new_rows_at_the_end=before + money_lines("5.00", period=12), first_page=first, fewer=before[:-1],
                                last_saved=[*before[:350], dict(before[350], transaction_obligated_amount="0.01"), *before[351:]]).items():
            with self.subTest(name):
                self.path.unlink(missing_ok=True)
                with self.assertRaises(Paused):
                    self.session(paged(before), 5)
                with self.assertRaisesRegex(SourceChanged, "start again"):
                    self.session(paged(after))

    def test_a_change_during_the_last_session_is_seen_too(self):
        states = [paged(rows(900)), paged(rows(900) + money_lines("1.00", period=12))]

        def moving(url, body=None):
            return states["/federal_accounts/" in url or self.calls > 11](url, body)
        with self.assertRaises(SourceChanged):
            self.session(moving)

    def test_a_metadata_change_that_is_not_kept_is_no_change(self):
        source = paged(rows(900))
        with self.assertRaises(Paused):
            self.session(source, 5)
        noisy = paged(rows(900), change=lambda url, page: page.update(messages=["new banner"]))
        self.assertEqual(self.session(noisy)["checks"]["sessions"], 2)

    def test_only_needed_fields_are_saved_and_privately(self):
        def personal(url, page):
            for row in page.get("results", []):
                row["awarding_agency_name"] = "SECRET"
            if "recipient" in page:
                page["recipient"].update(recipient_name="SECRET", location=dict(address_line1="SECRET"))
                page.update(description="SECRET", executive_details=dict(officers=[dict(name="SECRET")]))
        capture = self.session(paged(rows(300), change=personal))
        self.assertNotIn("SECRET", self.path.read_text() + json.dumps(capture))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(ValueError, "outside the repository"):
            spending.journal(Path(spending.__file__).parent.parent / "x.journal", 1)("USAspending", {}, None)

    def test_a_contract_break_is_not_saved(self):
        source = paged(rows(900), change=lambda url, page: page.pop("page_metadata", None))
        for _ in range(2):
            with self.assertRaises(SourceError):
                self.session(source)
        self.assertEqual(sum(b"response" in line for line in self.path.read_bytes().splitlines()), 1)

    def test_windows_go_on_too(self):
        plan = "TESTUEI00001", date(2024, 1, 1), date(2024, 3, 31)
        whole = spending.capture_window(*plan, edited(lambda url, page: None))
        for _ in range(20):
            capture = spending.journal(self.path, 1)
            made = []
            try:
                parts = spending.capture_window(*plan, edited(lambda url, page: None), lambda *a: made.append(capture(*a)) or made[0])
                break
            except Paused:
                pass
            finally:
                made[0].close()
        self.assertEqual(parts["records"], whole["records"])

    def test_limits_still_end(self):
        with patch.dict(JournaledCapture.limits, pages=3), self.assertRaisesRegex(ValueError, "Page budget"):
            self.session(paged(rows(900)))


class CommandTests(ApiCase, JournalCase):
    seeded = True

    def setUp(self):
        ApiCase.setUp(self)
        JournalCase.setUp(self)

    def run_cli(self, *args, source):
        with patch.object(cli, "HttpTransport", lambda **_: source), contextlib.redirect_stdout(io.StringIO()) as out:
            code = cli.main(["capture-funding", str(self.directory), AWARD, "--resumable", *args])
        return code, out.getvalue()

    def files(self, pattern):
        return sorted(self.directory.glob(pattern))

    def test_pause_go_on_and_load(self):
        source = paged(rows(1500))
        code, said = self.run_cli("--budget", "9", source=source)
        self.assertEqual((code, self.files("*.staging.json")), (3, []))
        self.assertIn("Nothing can be loaded yet", said)
        with self.assertRaisesRegex(SystemExit, "unfinished"):
            cli.main(["ingest", str(self.files("*.journal")[0])])
        self.assertEqual(self.run_cli(source=source)[0], 0)
        self.assertEqual((len(self.files("*.journal")), len(self.files("*.journal.finished"))), (0, 1))
        capture = json.loads(self.files("*.staging.json")[0].read_text())
        self.assertEqual(ingest.load(later(capture), self.dsn)["revised"], 2)
        self.assertEqual(self.one("SELECT sum(source_rows) FROM award_funding_line WHERE award_id=%s", (AWARD,)), 1500)
        self.assertEqual(self.one("""SELECT sum(cardinality(s.positions)) FROM funding_line_source s JOIN award_funding f ON f.evidence=s.evidence
            WHERE f.award_id=%s""", (AWARD,)), 1500)
        self.assertEqual(self.one("SELECT difference FROM award_funding_reconciliation WHERE award_id=%s", (AWARD,)), 0)
        self.assertEqual(self.one("SELECT count(DISTINCT payload_sha256) FROM source_page g JOIN funding_line_source s ON s.page_id=g.id JOIN award_funding f ON f.evidence=s.evidence WHERE f.award_id=%s", (AWARD,)),
                         len({p["page"] for r in capture["records"] for line in r.get("line_sources", ()) for p in line}))

    def test_restart_sets_the_old_pages_aside(self):
        self.run_cli("--budget", "5", source=paged(rows(900)))
        with self.assertRaisesRegex(SystemExit, "--restart"):
            self.run_cli(source=paged(rows(901)))
        self.assertEqual(self.run_cli("--restart", source=paged(rows(901)))[0], 0)
        self.assertEqual(len(self.files("*.set-aside-*")), 1)

    def test_awards_must_be_named(self):
        with self.assertRaisesRegex(SystemExit, "Name the awards"):
            cli.main(["capture-funding", str(self.directory), "--resumable"])
