"""Adversarial synthetic source responses for the January paging audit."""
from datetime import timedelta
import json
from unittest import TestCase
from unittest.mock import patch

from fiscaliq import recipients, spending
from fiscaliq.transport import SourceError
from .test_paging import START, END, UEI, action, contracts, member

OLD = START - timedelta(days=1)
AWARD = "CONT_AWD_SIM_ONE"


class HistoryTests(TestCase):
    def window(self, given, edit, size=10):
        def spoil(url, body, page):
            if url == spending.HISTORY:
                edit(body, page)
        with patch.object(spending, "PER_PAGE", size):
            return spending.capture_window(UEI, START, END, contracts(given, spoil))

    def test_fetch_no_extra_page_but_check_order_after_cutoff(self):
        def edit(body, page):
            self.assertEqual(body["page"], 1)
            page["results"][-1]["action_date"] = str(START)
        given = [action(1, 1, award=AWARD)] + [action(n, 0, OLD, award=AWARD) for n in range(2, 20)]
        with self.assertRaisesRegex(SourceError, "out of order"):
            self.window(given, edit)

    def test_short_page_even_if_it_reaches_the_cutoff(self):
        def edit(body, page):
            page["results"].pop()
        given = [action(1, 1, award=AWARD)] + [action(n, 0, OLD, award=AWARD) for n in range(2, 20)]
        with self.assertRaisesRegex(SourceError, "not full"):
            self.window(given, edit)

    def tied(self, older=20):
        return ([action(n, n, END if n < 7 else START, award=AWARD) for n in range(14)]
                + [action(20+n, 0, OLD, award=AWARD) for n in range(older)])

    def test_cutoff_reread_metadata_must_match(self):
        def edit(body, page):
            if body["limit"] == 7:
                page["page_metadata"]["hasNext"] = False
        with self.assertRaisesRegex(SourceError, "changed while reading"):
            self.window(self.tied(), edit)

    def test_valid_cutoff_at_page_boundary_does_not_scan_old_pages(self):
        requests = []
        result = self.window(self.tied(), lambda b, p: requests.append((b["limit"], b["page"])))
        self.assertEqual(requests, [(10, 1), (10, 2), (7, 2)])
        self.assertEqual(len(result["records"]), 15)

    def test_same_day_substitution_does_not_replace_seen_actions(self):
        def edit(body, page):
            if body["limit"] == 7:
                for row in page["results"]:
                    row["id"] += "_NEW"
        with self.assertRaisesRegex(SourceError, "changed while reading"):
            self.window(self.tied(), edit)


class SearchTests(TestCase):
    def test_parent_search_cannot_lose_an_observed_award_during_split(self):
        given = [action(n, 0, START + timedelta(days=n*10)) for n in range(6)]

        def edit(url, body, page):
            if url == spending.SEARCH and body["page"] == 1:
                span = body["filters"]["time_period"][0]
                if span == dict(start_date=str(START), end_date=str(END)):
                    page["results"][0] = dict(page["results"][0], generated_internal_id="CONT_AWD_SIM_LOST")

        with patch.object(spending, "PER_PAGE", 5), self.assertRaisesRegex(SourceError, "changed while reading"):
            spending.capture_window(UEI, START, END, contracts(given, edit))


class FamilyTests(TestCase):
    def capture(self, rows, extra=False):
        def transport(url, body):
            if url == recipients.TOTAL:
                return json.dumps(dict(results=[dict(aggregated_amount=0, time_period=dict(calendar_year="2024"))])).encode()
            start = (body["page"] - 1) * body["limit"]
            end = start + body["limit"]
            return json.dumps(dict(results=rows[start:end], page_metadata=dict(page=body["page"], hasNext=end < len(rows) + extra))).encode()
        with patch.object(recipients, "PER_PAGE", 3):
            return recipients.capture_families([(UEI, 2024)], transport)

    def test_unique_ids_on_two_identical_passes_are_no_independent_count(self):
        result = self.capture([member(n, 0) for n in range(4)])
        self.assertEqual(result["records"], [])
        self.assertEqual(result["withheld"][0]["reason"], "family_rows_not_separable")

    def test_promised_page_cannot_be_empty(self):
        with self.assertRaises(SourceError):
            self.capture([member(n, 1-n) for n in range(3)], extra=True)
