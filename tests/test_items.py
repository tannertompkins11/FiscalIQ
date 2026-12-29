"""Evidence items: what a saved case can hold, and how it learns that something changed. Fictional records only."""
from datetime import date
from decimal import Decimal

from fiscaliq import db, entities, ingest, reconcile, synthetic
from .test_database import URL
from .test_funding import AWARD
from .test_quarter_lines import ORG, LineCase, money_lines

KINDS = ("action", "report", "contribution", "funding", "citation")


class ItemTests(LineCase):
    def find(self, status=200, org=ORG, **params):
        response = self.client.get(f"/api/organizations/{org}/items", params=params)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def again(self, *refs, status=200):
        response = self.client.get("/api/items", params=dict(ref=refs))
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def everything(self, limit=100, **params):
        found = []
        while True:
            page = self.find(limit=limit, offset=len(found), **params)
            found += page["items"]
            if len(found) >= page["total"]:
                self.assertEqual(len(found), page["total"])
                return found

    def test_items_are_the_records_behind_the_totals(self):
        with db.connect(self.dsn) as conn:
            panel, funding = reconcile.panel(conn), reconcile.funding(conn)
        for kind, measure in (("action", "obligations"), ("report", "lobbying"), ("contribution", "contributions")):
            items = [i for i in self.everything(kind=kind) if i["measure"] != "Lobbying income, outside firm"]
            for year in (2023, 2024, 2025):
                cents = sum(int(Decimal(i["amount"]) * 100) for i in items if i["on_date"].startswith(str(year)))
                self.assertEqual(cents, panel.loc[(ORG, year), measure])
        self.assertEqual(sum(int(Decimal(i["amount"]) * 100) for i in self.everything(kind="funding")), sum(v for k, v in funding.items() if k[0] == ORG))

    def test_every_item_can_be_asked_for_again_with_the_same_seal(self):
        items = self.everything(limit=7, basis=["documented", "assumed", "doubtful"])
        self.assertEqual({i["kind"] for i in items}, set(KINDS))
        refs = [i["ref"] for i in items]
        self.assertEqual(len(set(refs)), len(refs))
        for n in range(0, len(items), 50):
            reply = self.again(*refs[n:n + 50])
            self.assertEqual(reply["dataset"], "synthetic")
            self.assertEqual([r["item"] for r in reply["items"]], items[n:n + 50])
        for item in items:
            self.assertTrue(item["source"]["public_url"].startswith("https://example.invalid/") and len(item["source"]["payload_sha256"]) == 64)

    def test_filters(self):
        spring = self.everything(since="2024-04-01", until="2024-06-30")
        self.assertTrue(spring and all("2024-04-01" <= i["on_date"] <= "2024-06-30" for i in spring))
        negative = self.everything(largest="-0.01")
        self.assertTrue(negative and all(Decimal(i["amount"]) < 0 for i in negative))
        self.assertTrue(all(AWARD in i["title"] for i in self.everything(text=AWARD.lower())))
        self.assertEqual({i["kind"] for i in self.everything(kind=["action", "citation"])}, {"action", "citation"})
        # Wildcards are read as plain characters.
        self.assertEqual((self.find(text="%")["total"], self.find(text="a_e")["total"], self.find(text="\\")["total"]), (0, 0, 0))
        self.assertEqual(self.find(offset=5000)["items"], [])
        self.find(422, kind="total")
        self.find(422, since="soon")
        self.find(404, org="nobody")

    def test_doubtful_matches_need_to_be_asked_for(self):
        plain = self.find(kind="citation", limit=100)
        self.assertEqual((plain["doubtful"], {i["basis"] for i in plain["items"]}), (4, {"documented", "assumed"}))
        doubtful = self.everything(basis="doubtful")
        self.assertEqual((len(doubtful), {i["basis"] for i in doubtful}), (4, {"doubtful"}))
        self.assertTrue(all(i["doubts"] and i["amount"] is None for i in doubtful))

    def funding(self):
        return next(i for i in self.everything(kind="funding", text=AWARD) if i["on_date"] == "2024-06-30")

    def test_a_seal_follows_the_fact_and_not_the_retrieval(self):
        self.refund(AWARD, money_lines("5.00", "-1.00", activity="0002"))
        saved = self.funding()
        self.assertEqual((saved["amount"], saved["reversals"]["source_reductions"], [p["positions"] for p in saved["pages"]]), ("4.00", "-1.00", [[1, 2]]))
        # Another line on the same award revises the record, but not this fact.
        self.refund(AWARD, money_lines("5.00", "-1.00", activity="0002") + money_lines("2.00", activity="0003"), "2100-01-02T00:00:00+00:00")
        now, = self.again(saved["ref"])["items"]
        self.assertEqual((now["item"]["seal"], now["item"]["source"]["retrieved_at"] != saved["source"]["retrieved_at"]), (saved["seal"], True))
        # The same net amount from other rows is a different fact.
        self.refund(AWARD, money_lines("6.00", "-2.00", activity="0002"), "2100-01-03T00:00:00+00:00")
        now, = self.again(saved["ref"])["items"]
        self.assertEqual((now["item"]["amount"], now["item"]["seal"] == saved["seal"]), ("4.00", False))

    def test_unknown_reversals_are_null_in_an_item(self):
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE award_funding_line SET source_rows=NULL, source_reductions=NULL")
        self.assertEqual(self.funding()["reversals"], dict(source_rows=None, source_reductions=None, source_increases=None, reversals_known=False))

    def test_withdrawn_approval_makes_items_unavailable(self):
        action = self.everything(kind="action")[0]["ref"]
        with db.connect(self.dsn) as conn:
            old = conn.execute("SELECT review_id FROM approved_mapping WHERE identifier='TESTUEI00001'").fetchone()["review_id"]
            entities.revoke(conn, old, reviewer=synthetic.REVIEWER, evidence_url=URL, rationale="Fictional decision")
        self.assertEqual(self.again(action)["items"], [dict(ref=action, available=False, item=None)])

    def test_unapproved_and_foreign_references_reveal_nothing(self):
        hidden = self.one("SELECT transaction_id FROM award_action WHERE recipient_uei NOT IN (SELECT identifier FROM approved_mapping WHERE scheme='uei') LIMIT 1")
        own = self.everything(kind="action")[0]["id"]
        for ref in (f"{ORG}|action|{hidden}", f"arcwell-union|action|{own}", f"{ORG}|report|{own}", f"{ORG}|password|x", f"{ORG}|action|' OR 1=1 --"):
            self.assertEqual(self.again(ref)["items"], [dict(ref=ref, available=False, item=None)])
        self.again("x", status=422)
        self.again(*["a|b|c"] * 51, status=422)
        self.again(status=422)


del LineCase
