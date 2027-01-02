"""Connector contracts. Fictional payloads only; no network."""
from io import BytesIO
import json
import os
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from fiscaliq import congress, fec, lda
from fiscaliq.transport import HttpTransport, SourceError, money


def filing(**changes):
    return dict(dict(filing_uuid="sim-1", filing_type="Q1", filing_year=2024, filing_period="first_quarter",
                     income=None, expenses="60000.00", dt_posted="2024-04-20T09:00:00-04:00",
                     registrant=dict(id=1, name="X"), client=dict(id=2, name="Sim  Client"),
                     lobbying_activities=[dict(general_issue_code_display="Energy", description="H.R. 90001 (118th)",
                                               lobbyists=[dict(lobbyist=dict(last_name="PRIVATE"))])]), **changes)


def server(*bodies):
    queue, urls = [json.dumps(b).encode() for b in bodies], []

    def transport(url):
        urls.append(url)
        return queue.pop(0)
    transport.urls = urls
    return transport


class Response(BytesIO):
    def __exit__(self, *a): pass
    def __enter__(self): return self


class TransportTests(TestCase):
    def client(self, *outcomes):
        self.requests, self.sleeps, outcomes = [], [], list(outcomes)

        def opener(request, timeout):
            self.requests.append(request)
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return Response(outcome)
        return HttpTransport(sleep=self.sleeps.append, clock=lambda: 0, opener=opener)

    def error(self, code, headers=None):
        return HTTPError("https://api.congress.gov/", code, "x", headers or {}, None)

    def test_key_only_in_header(self):
        with patch.dict(os.environ, FEC_API_KEY="test-secret"):
            self.client(b"{}")("https://api.open.fec.gov/v1/x")
        self.assertEqual(self.requests[0].get_header("X-api-key"), "test-secret")
        self.assertNotIn("secret", self.requests[0].full_url)
        with patch.dict(os.environ, FEC_API_KEY="test-secret"), self.assertRaises(SourceError) as caught:
            self.client(self.error(403))("https://api.open.fec.gov/v1/x")
        self.assertNotIn("secret", str(caught.exception))

    def test_only_official_https_hosts(self):
        for url in ("http://lda.gov/x", "https://lda.gov.example.com/", "https://user@lda.gov/", "file:///etc/passwd"):
            with self.assertRaises(SourceError):
                self.client()(url)

    def test_retries_transient_failures_only(self):
        ok = self.client(self.error(429, {"Retry-After": "7"}), URLError("x"), b"{}")
        self.assertEqual(ok("https://api.congress.gov/"), b"{}")
        self.assertIn(7, self.sleeps)
        with self.assertRaises(SourceError):
            self.client(self.error(404))("https://api.congress.gov/")
        with self.assertRaises(SourceError):
            self.client(self.error(429, {"Retry-After": "9000"}))("https://api.congress.gov/")
        with self.assertRaises(SourceError):
            self.client(*[self.error(503)] * 4)("https://api.congress.gov/")

    def test_money(self):
        self.assertEqual(money("-45.2"), "-45.20")
        for bad in (None, True, 1.5, "NaN", "1.001", "x", "1e20"):
            with self.assertRaises(SourceError):
                money(bad)


class LdaTests(TestCase):
    def run_one(self, *rows, **meta):
        return lda.capture("sim", 2024, server(dict(dict(count=len(rows), next=None, results=rows), **meta)))

    def test_projection_drops_people_and_text(self):
        sample = self.run_one(filing())
        fields = sample["records"][0]["fields"]
        self.assertNotIn("PRIVATE", json.dumps(sample))
        self.assertNotIn("description", json.dumps(sample))
        self.assertEqual((fields["amount_kind"], fields["amount"], fields["client_name"]),
                         ("in_house_expense", "60000.00", "Sim Client"))
        self.assertEqual(fields["citations"][0]["bill_id"], "118-hr-90001")

    def test_measure_separation(self):
        kinds = [self.run_one(filing(**c))["records"][0]["fields"]["amount_kind"] for c in (
            dict(), dict(expenses=None, income="5000"), dict(expenses=None))]
        self.assertEqual(kinds, ["in_house_expense", "outside_income", "not_reported"])
        with self.assertRaises(SourceError):
            self.run_one(filing(income="1.00"))
        with self.assertRaises(SourceError):
            self.run_one(filing(expenses="-1.00"))

    def test_filing_types(self):
        for kind, amended in (("Q1", False), ("Q1Y", False), ("1A", True), ("1@Y", True), ("1T", False)):
            self.assertIs(self.run_one(filing(filing_type=kind))["records"][0]["fields"]["amendment"], amended)
        self.assertEqual(self.run_one(filing(filing_type="RR"))["excluded"], {"not_a_quarterly_report": 1})
        with self.assertRaises(SourceError):
            self.run_one(filing(filing_type="Q2"))

    def test_incomplete_or_shifting_pages(self):
        with self.assertRaises(SourceError):
            self.run_one(filing(), count=2)
        with self.assertRaises(SourceError):
            lda.capture("sim", 2024, server(dict(count=2, next="n", results=[filing()]), dict(count=3, next=None, results=[])))

    def test_citation_boundaries(self):
        self.assertEqual(lda.citations("S. 22B and HR 77A", 2024), [])
        cite, = lda.citations("HR 77, 117th Street", 2024)
        self.assertFalse(cite["congress_stated"])
        self.assertEqual(cite["bill_id"], "118-hr-77")

    def test_citations(self):
        def ids(text, year=2024):
            return [(c["bill_id"], c["congress_stated"]) for c in lda.citations(text, year)]
        self.assertEqual(ids("H.R.1234, S. 56, H.J.Res. 7, S.Con.Res.8, H. Res. 9"),
                         [("118-hr-1234", False), ("118-s-56", False), ("118-hjres-7", False),
                          ("118-sconres-8", False), ("118-hres-9", False)])
        self.assertEqual(ids("H.R. 10 (117th Congress) and H.R. 10"), [("117-hr-10", True)])
        self.assertEqual(ids("H.R. 5 and H.R. 6, 118th Congress", 2025), [("118-hr-5", False), ("118-hr-6", True)])
        self.assertEqual(ids("HR 77", 2025), [("119-hr-77", False)])
        for noise in ("U.S. 101 corridor", "24 hr 7 days", "Section 232", "sections 5", "FY2024", "AS 9100", "H.R. 0", "S. 1,234,567 dollars"):
            self.assertEqual(ids(noise), [], noise)


def committee(key="C99900001", **changes):
    return dict(dict(committee_id=key, name="SIM PAC", cycle=2024, cycles=[2022, 2024], committee_type="Q", designation="B", organization_type="C",
                     affiliated_committee_name="SIM"), **changes)


def report(n=1, **changes):
    return dict(dict(committee_id="C99900001", file_number=n, report_type="M3", report_year=2024,
                     coverage_start_date="2024-02-01T00:00:00", coverage_end_date="2024-02-29T00:00:00",
                     most_recent=True, fed_candidate_committee_contributions_period=100), **changes)


def gift(n=1, **changes):
    return dict(dict(committee_id="C99900001", line_number="23", sub_id=str(n), file_number=1, entity_type="CCM",
                     recipient_committee_id="C99800001", recipient_committee=committee("C99800001", name="DEMO"),
                     recipient_name="PRIVATE", disbursement_date="2024-02-03", transaction_id=f"T{n}",
                     disbursement_amount=100, memo_code=None), **changes)


class FecTests(TestCase):
    def capture(self, reports, *pages, cycle=2024):
        self.server = server(dict(results=[committee()]), dict(results=reports, pagination=dict(pages=1)), *pages)
        return fec.capture("C99900001", cycle, self.server)

    def page(self, *rows, last=None):
        return dict(results=list(rows), pagination=dict(last_indexes=last))

    def test_missing_report_amount_is_not_zero(self):
        with self.assertRaises(SourceError):
            self.capture([report(fed_candidate_committee_contributions_period=None)], self.page())

    def test_keyset_paging(self):
        cursor = dict(last_index="100", last_disbursement_date="2024-02-03")
        sample = self.capture([report()], self.page(*[gift(i) for i in range(100)], last=cursor), self.page(gift(200)))
        self.assertIn("last_index=100&last_disbursement_date=2024-02-03", self.server.urls[-1])
        self.assertEqual(sum(r["type"] == "fec_disbursement" for r in sample["records"]), 101)
        with self.assertRaises(SourceError):
            self.capture([report()], self.page(*[gift(i) for i in range(100)]))
        with self.assertRaises(SourceError):
            self.capture([report()], self.page(gift(), gift()))

    def test_exclusions_are_counted_and_individuals_dropped(self):
        sample = self.capture([report(), report(2, coverage_start_date="2026-01-01", coverage_end_date="2026-01-31")],
                              self.page(gift(1, entity_type="IND"), gift(2, recipient_committee_id=None),
                                        gift(3, file_number=2), gift(4, file_number=9), gift(5, disbursement_date=None),
                                        gift(6, memo_code="X")))
        self.assertEqual(sample["excluded"], dict(report_after_2025=1, no_recipient_committee=2, transaction_after_2025=1,
                                                  report_not_listed=1, incomplete_transaction=1))
        kept = [r["fields"] for r in sample["records"] if r["type"] == "fec_disbursement"]
        self.assertEqual([(k["sub_id"], k["memo"]) for k in kept], [("6", True)])
        self.assertNotIn("PRIVATE", json.dumps(sample))

    def test_scope(self):
        with self.assertRaises(SourceError):
            self.capture([report()], self.page(gift(line_number="21B")))
        with self.assertRaises(SourceError):
            self.capture([report(committee_id="C00000009")])
        for args in (("C1", 2024), ("C99900001", 2022)):
            with self.assertRaises(SourceError):
                fec.capture(*args, server())


class CongressTests(TestCase):
    def test_status_and_identity(self):
        item = dict(congress=118, type="HR", number="90001", title="Simulated Act", introducedDate="2023-02-03")
        listing = dict(committees=[dict(systemCode="simx01", name="Sim", chamber="House")])
        row = congress.capture(["118-hr-90001"], server(dict(bill=item), listing))["records"][0]["fields"]
        self.assertIsNone(row["law_number"])
        law = dict(item, laws=[dict(type="Public Law", number="118-0")])
        self.assertEqual(congress.capture(["118-hr-90001"], server(dict(bill=law), listing))["records"][0]["fields"]["law_number"],
                         "Public Law 118-0")
        with self.assertRaises(SourceError):
            congress.capture(["118-hr-90001"], server(dict(bill=dict(item, number="2")), listing))
        with self.assertRaises(SourceError):
            congress.capture(["118-hr-1/../x"], server())
