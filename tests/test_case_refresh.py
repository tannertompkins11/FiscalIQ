"""Synthetic case warnings follow the exact award or recipient window."""
from fastapi.testclient import TestClient
from fiscaliq import db, ingest, synthetic
from fiscaliq.api import app
from .test_api import ApiCase
from .test_refreshes import AWARD, UEI, T, funding, window, miscounted


class CaseRefreshTests(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app))
        with db.connect(self.dsn) as conn:
            self.org = conn.execute("SELECT org_id FROM approved_mapping WHERE scheme='uei' AND identifier=%s", (UEI,)).fetchone()["org_id"]

    def items(self, kind):
        return self.client.get(f"/api/organizations/{self.org}/items", params=dict(kind=kind, limit=100)).json()["items"]

    def test_unchanged_facts_still_warn_until_strictly_later_recovery(self):
        original = next(i for i in self.items("funding") if i["award_id"] == AWARD)
        ingest.load(funding(synthetic._unclear), self.dsn)

        def check():
            return self.client.get("/api/items", params=dict(ref=original["ref"])).json()["items"][0]["item"]

        item = check()
        self.assertEqual(item["seal"], original["seal"])
        self.assertEqual(item["refresh"]["reason"], "award_control_unclear")
        self.assertTrue(item["refresh"]["withheld_at"].startswith("2100-01-01T00:00:00"))
        self.assertTrue(all(not i["refresh"] for i in self.items("action")))
        ingest.load(funding(when=T(1)), self.dsn)
        self.assertIsNotNone(check()["refresh"])
        ingest.load(funding(when=T(2)), self.dsn)
        self.assertIsNone(check()["refresh"])

    def test_search_warning_is_limited_to_actions_inside_the_window(self):
        ingest.load(window(miscounted), self.dsn)
        items = self.items("action")
        expected = [i["ref"] for i in items if "2024-01-01" <= i["on_date"] <= "2024-03-31"]
        self.assertTrue(expected)
        self.assertLess(len(expected), len(items))
        self.assertEqual([i["ref"] for i in items if i["refresh"]], expected)
        self.assertTrue(all(not i["refresh"] for i in self.items("funding")))
