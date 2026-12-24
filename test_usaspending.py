"""Only fictional data. No network calls."""
from dataclasses import replace
from datetime import date
import json
from unittest import TestCase
from unittest.mock import Mock

from usaspending import AGENCY, BASE, HISTORY, SEARCH, Review, Reviewed, capture, dollars

DAY = date(2024, 12, 31)
UEI = "TEST00000001"
AWARD = "CONT_AWD_SIMULATED"
APPROVAL = Review(UEI, "SIM", 7, DAY, DAY, "Fictional Reviewer", True)


def page(rows, n=1, more=False):
    return dict(results=rows, page_metadata=dict(page=n, hasNext=more, next=n+1 if more else None))


def hit(mod="P1", amount=-45.25):
    return {"generated_internal_id": AWARD, "Action Date": str(DAY), "Mod": mod,
            "Recipient UEI": UEI, "Transaction Amount": amount, "Awarding Agency": AGENCY}


def action(mod="P1", amount="-45.25"):
    return dict(id="CONT_TX_SIM_" + mod, action_date=str(DAY), modification_number=mod,
                type="D", federal_action_obligation=amount, description="discard")


class SpendingTests(TestCase):
    def setUp(self):
        self.recipient = dict(recipient_uei=UEI, business_categories=["Nonprofit Organization"],
                              recipient_name="discard")
        self.search = page([hit()])
        self.history = page([action()])

    def sample(self):
        bodies = [self.search, dict(recipient=self.recipient), self.history]
        return capture(DAY, Mock(side_effect=[json.dumps(b).encode() for b in bodies]))

    def test_paged_signed_actions_single_award(self):
        bodies = [page([hit()], more=True), page([hit("P2", 200)], 2),
                  dict(recipient=self.recipient), page([action()], more=True),
                  page([action("P2", 200)], 2)]
        fetch = Mock(side_effect=[json.dumps(b).encode() for b in bodies])
        sample = capture(DAY, fetch)
        self.assertEqual([c.args[0] for c in fetch.call_args_list],
                         [SEARCH, SEARCH, BASE+"awards/"+AWARD+"/", HISTORY, HISTORY])
        self.assertEqual([p["request"]["page"] for p in sample["pages"] if p["request"]],
                         [1, 2, 1, 2])
        self.assertNotIn("discard", json.dumps(sample))
        self.assertEqual(sample["status"], "unreviewed")
        rows = Reviewed(sample, [APPROVAL]).stage(2024)
        self.assertEqual([r["contract_action"]["obligation"] for r in rows], ["-45.25", "200.00"])
        self.assertEqual(rows[1]["provenance"]["payload_sha256"], sample["pages"][4]["payload_sha256"])
        self.assertEqual(rows[0]["review_evidence"], 7)
        self.assertEqual(rows[0]["contract_action"]["org_id"], "SIM")

    def test_empty_vs_unavailable(self):
        self.search = page([])
        self.assertEqual(self.sample()["candidates"], [])
        with self.assertRaises(TimeoutError):
            capture(DAY, Mock(side_effect=TimeoutError))

    def test_bad_pages(self):
        for bad in (page([], more=True), page([hit()], 2), page([hit()], more=1),
                    dict(page([hit()]), results={})):
            self.search = bad
            with self.assertRaises(ValueError):
                self.sample()

    def test_page_cap(self):
        with self.assertRaises(ValueError):
            capture(DAY, lambda url, q: json.dumps(page([hit()], q["page"], True)).encode())

    def test_amount_precision(self):
        for bad in ("1.001", "NaN", "Infinity", "1e5", True, None, 10**16):
            with self.assertRaises(ValueError):
                dollars(bad)

    def test_missing_or_ambiguous_history(self):
        for history in ([], [action(), action()], [action("P2")], [action(amount=45.25)],
                        [dict(action(), type="02")], [dict(action(), action_date="2025-01-01")]):
            self.history = page(history)
            with self.assertRaises(ValueError):
                self.sample()

    def test_duplicate_search_hit(self):
        self.search = page([hit(), hit()])
        with self.assertRaisesRegex(ValueError, "Repeated"):
            self.sample()

    def test_unverified_recipient(self):
        for key, value in [("recipient_uei", "TEST00000002"), ("business_categories", [])]:
            original = self.recipient[key]
            self.recipient[key] = value
            with self.assertRaises(ValueError):
                self.sample()
            self.recipient[key] = original

    def test_exact_dated_review(self):
        sample = self.sample()
        for reviews in ([], [APPROVAL, APPROVAL], [replace(APPROVAL, uei="TEST00000002")],
                        [replace(APPROVAL, reviewer=" ")], [replace(APPROVAL, approved=False)], [replace(APPROVAL, evidence_id=0)],
                        [replace(APPROVAL, valid_from=date(2025, 1, 1))]):
            with self.assertRaises(ValueError):
                Reviewed(sample, reviews).stage(2024)

    def test_scope(self):
        with self.assertRaises(ValueError):
            capture(date(2026, 1, 1), Mock())
        with self.assertRaises(ValueError):
            Reviewed(self.sample(), [APPROVAL]).stage(2023)
        self.search = page([{**hit(), "Awarding Agency": "Other"}])
        with self.assertRaises(ValueError):
            self.sample()
