"""Ties and moving pages in contract search, award history, recipient families and fund-code accounts. Fictional records only.

Every source here breaks ties in a different order on each page, as USAspending was seen to do. Where a plain
reading of the pages goes wrong, the test first shows that it does."""
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import patch

from fiscaliq import ingest, laws, recipients, spending, synthetic
from fiscaliq.transport import SourceError

UEI, OTHER = "TESTUEI00001", "TESTUEI00002"
START, END = date(2024, 1, 1), date(2024, 3, 31)


def action(n, amount, day="2024-02-15", uei=UEI, award=None, mod=None):
    return {"generated_internal_id": award or f"CONT_AWD_SIM_T{n}", "Action Date": str(day), "Mod": mod or f"P{n}", "Recipient UEI": uei,
            "Transaction Amount": str(amount), "Awarding Agency": "Fictional Department A"}


def contracts(given, spoil=lambda url, body, page: None):
    """Search, count, award pages and histories over one list of actions."""
    def transport(url, body=None):
        if url in (spending.SEARCH, spending.COUNT):
            span = body["filters"]["time_period"][0]
            page = synthetic.search_page(url, [r for r in given if span["start_date"] <= r["Action Date"] <= span["end_date"]], body)
        elif url == spending.HISTORY:
            own = [dict(id=f"CONT_TX_SIM_{n}", type="D", action_date=r["Action Date"], modification_number=r["Mod"], federal_action_obligation=r["Transaction Amount"])
                   for n, r in enumerate(given) if r["generated_internal_id"] == body["award_id"]]
            page = synthetic.served(own, body, lambda r: r["action_date"], descending=True)
        else:
            award = url.rstrip("/").split("/")[-1]
            owner = next(r["Recipient UEI"] for r in given if r["generated_internal_id"] == award)
            page = dict(generated_unique_award_id=award, recipient=dict(recipient_uei=owner, business_categories=["Limited Liability Corporation"]))
        spoil(url, body, page)
        return json.dumps(page).encode()
    return transport


def plain(given, body):
    return [r for n in range(1, 99) for r in synthetic.search_page(spending.SEARCH, given, dict(body, page=n))["results"]]


class SearchTests(TestCase):
    def window(self, given, size=100, **kwargs):
        with patch.object(spending, "PER_PAGE", size):
            return spending.capture_window(UEI, START, END, contracts(given, **kwargs))

    def kept(self, capture):
        return Counter((r["fields"]["award_id"], r["fields"]["modification"], r["fields"]["obligation"]) for r in capture["records"] if r["type"] == "award_action")

    def wanted(self, given):
        return Counter((r["generated_internal_id"], r["Mod"], format(Decimal(r["Transaction Amount"]), ".2f")) for r in given if r["Recipient UEI"] == UEI)

    def reason(self, capture):
        self.assertEqual(capture["records"], [])
        item, = capture["withheld"]
        self.assertEqual((item["type"], item["native_id"]), ("award_window", f"{UEI}:{START}:{END}"))
        return item["reason"]

    def test_tied_rows_over_several_pages_are_each_read_once(self):
        given = [action(n, 0) for n in range(7)] + [action(n, 5, "2024-02-20") for n in range(7, 15)] + [action(20, -3)]
        for sort in ("Action Date", "Transaction Amount"):
            read = plain(given, dict(sort=sort, order="asc", limit=10))
            self.assertEqual(len(read), len(given))
            self.assertNotEqual(Counter(r["Mod"] for r in read), Counter(r["Mod"] for r in given), sort)  # The fault is real.
        capture = self.window(given, 10)
        self.assertEqual(self.kept(capture), self.wanted(given))
        self.assertEqual(capture["withheld"], [])
        ingest._validate(capture)

    def test_a_lost_award_behind_a_repeated_related_recipient_is_found(self):
        """Each award seen still matches its own history. Only the source's count, or a settled reading, shows the gap."""
        given = [action(n, n - 6 if n < 6 else 0, uei=OTHER if n % 2 else UEI) for n in range(12)]

        def lose(url, body, page):
            if url == spending.SEARCH:
                page["results"] = [r for r in page["results"] if r["Mod"] != "P8"]
        capture = self.window(given, spoil=lose)
        self.assertEqual(self.reason(capture), "search_count_differs")
        self.assertEqual(self.kept(self.window(given, 8)), self.wanted(given))

    def test_a_group_no_page_can_hold_is_split_by_date(self):
        given = [action(n, 0, START + timedelta(days=n * 3)) for n in range(25)] + [action(40, 9)]
        capture = self.window(given, 10)
        self.assertEqual(self.kept(capture), self.wanted(given))
        window = next(r for r in capture["records"] if r["type"] == "award_window")
        self.assertEqual(window["page"], 0)
        self.assertEqual(capture["pages"][0]["request"]["filters"]["time_period"], [dict(start_date=str(START), end_date=str(END))])
        ingest._validate(capture)
        # The early half is empty here. The later half must still be read.
        late = [action(n, 0, date(2024, 3, 1) + timedelta(days=n)) for n in range(25)]
        self.assertEqual(self.kept(self.window(late, 10)), self.wanted(late))

    def test_one_day_with_too_many_equal_rows_is_withheld(self):
        self.assertEqual(self.reason(self.window([action(n, 0) for n in range(11)], 10)), "search_rows_not_separable")

    def test_a_group_that_fits_no_page_size_is_withheld_even_if_small(self):
        """Ten rows a page: places 7 to 14 cross a boundary for every size from 8 to 10."""
        given = [action(n, n - 6) for n in range(6)] + [action(n, 0) for n in range(6, 14)]
        self.assertEqual(self.reason(self.window(given, 10)), "search_rows_not_separable")

    def test_genuine_identical_rows_are_kept(self):
        given = [action(20 + n, -9 + n) for n in range(8)] + [action(1, 4, award="CONT_AWD_SIM_SAME", mod="P1") for _ in range(3)] + [action(n, 4) for n in range(2, 5)]
        capture = self.window(given, 10)
        self.assertEqual(self.kept(capture)["CONT_AWD_SIM_SAME", "P1", "4.00"], 3)
        self.assertEqual(self.kept(capture), self.wanted(given))

    def test_tied_dates_in_an_award_history(self):
        given = [action(n, n, "2024-02-15" if n < 7 else "2024-01-05", award="CONT_AWD_SIM_ONE") for n in range(14)] + [
            action(50 + n, 1, "2023-05-01", award="CONT_AWD_SIM_ONE") for n in range(20)]
        capture = self.window(given, 10)
        self.assertEqual(sum(self.kept(capture).values()), 14)
        busy = [action(n, n, award="CONT_AWD_SIM_ONE") for n in range(12)]
        self.assertEqual(self.reason(self.window(busy, 10)), "award_history_not_separable")

    def test_rows_that_move_while_reading_stop_the_capture(self):
        given = [action(n, n) for n in range(25)]

        def shift(url, body, page):
            if url == spending.SEARCH and body["page"] == 2:
                page["results"].insert(0, action(0, 0))
                page["results"].pop()
        with self.assertRaisesRegex(SourceError, "out of order"):
            self.window(given, 10, spoil=shift)

    def test_a_row_added_between_the_search_and_its_count(self):
        def grow(url, body, page):
            if url == spending.COUNT:
                page["results"]["contracts"] += 1
        self.assertEqual(self.reason(self.window([action(1, 5)], spoil=grow)), "search_count_differs")


def member(n, amount, **other):
    return dict(dict(recipient_id=f"sim-{n}-C", uei=f"TESTUEI{n:05}", name=f"FICTION {n}", amount=amount), **other)


class FamilyTests(TestCase):
    def capture(self, given, size=10, spoil=lambda url, body, page, calls: None, wanted=((UEI, 2024),)):
        calls = []

        def transport(url, body=None):
            calls.append(url)
            page = (dict(results=[dict(aggregated_amount=sum(r["amount"] for r in given), time_period=dict(calendar_year=str(y)))])
                    if url == recipients.TOTAL and (y := body["filters"]["time_period"][0]["start_date"][:4]) else synthetic.served(given, body, lambda r: r["amount"], descending=True))
            spoil(url, body, page, calls)
            return json.dumps(page).encode()
        with patch.object(recipients, "PER_PAGE", size):
            return recipients.capture_families(wanted, transport)

    def members(self, capture):
        record, = capture["records"]
        return {m["member_uei"]: m["obligation"] for m in record["fields"]["members"]}

    def reason(self, capture):
        self.assertEqual(capture["records"], [])
        return [(w["native_id"], w["reason"]) for w in capture["withheld"]]

    def test_zero_members_tied_over_a_page_break_are_all_listed(self):
        given = [member(n, 50 - n) for n in range(1, 9)] + [member(n, 0) for n in range(9, 15)] + [member(20, -4)]
        read = [r["recipient_id"] for n in (1, 2) for r in synthetic.served(given, dict(limit=10, page=n), lambda r: r["amount"], True)["results"]]
        self.assertLess(len(set(read)), len(given))  # A plain reading misses a recipient while every total holds.
        self.assertEqual(set(self.members(self.capture(given))), {r["uei"] for r in given})

    def test_a_named_member_cannot_hide_behind_a_row_without_identifier(self):
        """A repeated nameless row and a lost named one of equal amount: the sum holds and no identifier repeats."""
        given = [member(n, 50 - n) for n in range(1, 9)] + [member(n, 3, uei=None, recipient_id=None) if n % 2 else member(n, 3) for n in range(9, 15)]
        capture = self.capture(given)
        self.assertEqual(set(self.members(capture)), {r["uei"] for r in given if r["uei"]})
        self.assertEqual(capture["excluded"], {"member_without_identifier": 3})
        self.assertNotIn("FICTION", json.dumps(capture))

    def test_a_group_no_page_can_hold_is_withheld_and_the_rest_goes_on(self):
        tied = [member(n, 0, **(dict(uei=None, recipient_id=None) if n % 2 else {})) for n in range(1, 13)]
        self.assertEqual(self.reason(self.capture(tied)), [(f"{UEI}:2024", "family_rows_not_separable")])

        def one_year(url, body, page, calls):
            if url == recipients.TOTAL and body["filters"]["time_period"][0]["start_date"].startswith("2023"):
                page["results"][0]["aggregated_amount"] += 1
        capture = self.capture([member(1, 5)], spoil=one_year, wanted=[(UEI, 2023), (UEI, 2024)])
        self.assertEqual([r["native_id"] for r in capture["records"]], [f"{UEI}:2024"])
        self.assertEqual([(w["native_id"], w["reason"]) for w in capture["withheld"]], [(f"{UEI}:2023", "family_total_differs")])

    def test_a_zero_member_that_leaves_while_reading_is_noticed(self):
        """One row fewer before the page break moves a neighbour out of sight. Amounts and order stay plausible."""
        given = [member(n, 50 - n) for n in range(1, 13)] + [member(13, 0)]

        def leave(url, body, page, calls):
            if url == recipients.MEMBERS and len(calls) > 2 and body["page"] == 2:
                page["results"] = [r for r in page["results"] if r["amount"]]
        with self.assertRaisesRegex(SourceError, "changed while reading"):
            self.capture(given, spoil=leave)


class AccountTests(TestCase):
    def capture(self, count=5, spoil=lambda body, page: None):
        accounts = [dict(id=n, code=f"999-{n:04}", description=f"Simulated Account {n}", children=[
            dict(code=f"999-X-{n:04}-000", obligation=100, total_budgetary_resources=200)]) for n in range(1, count + 1)]

        def transport(url, body=None):
            if url != laws.ACCOUNTS:
                return synthetic._laws(url, body)
            size, number = body["pagination"]["limit"], body["pagination"]["page"]
            page = dict(results=[dict(a) for a in accounts[(number - 1) * size:number * size]], page_metadata=dict(page=number, total=count, hasNext=number * size < count),
                        totals=dict(obligation=100 * count, total_budgetary_resources=200 * count))
            spoil(body, page)
            return json.dumps(page).encode()
        with patch.object(laws, "PER_PAGE", 2):
            return laws.capture_codes(["XA"], transport)

    def test_every_page_is_read(self):
        listing = next(r["fields"] for r in self.capture()["records"] if r["type"] == "fund_code_listing")
        self.assertEqual(len(listing["accounts"]), 5)

    def test_pages_that_shift_stop_the_capture(self):
        def on(number, edit):
            return lambda body, page: edit(page) if body["pagination"]["page"] == number else None
        for spoil in (on(2, lambda p: p["results"].reverse()), on(2, lambda p: p["results"].pop()), on(2, lambda p: p["results"][0].update(id=1)),
                      on(3, lambda p: p["totals"].update(obligation=1)), on(3, lambda p: p["page_metadata"].update(total=6))):
            with self.assertRaises(SourceError):
                self.capture(spoil=spoil)

    def test_a_replaced_account_is_withheld_when_the_total_does_not_follow(self):
        def edit(body, page):
            for row in page["results"]:
                if row["id"] == 3:
                    row["children"] = [dict(row["children"][0], obligation=101)]
        capture = self.capture(spoil=edit)
        self.assertEqual([(w["type"], w["native_id"], w["reason"]) for w in capture["withheld"]], [("fund_code_listing", "XA", "listing_total_differs")])
        self.assertFalse(any(r["type"] == "fund_code_listing" for r in capture["records"]))
