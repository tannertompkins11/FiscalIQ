"""A refused supporting record is told apart from a refused award update, and every support is cited. Fictional records only."""
import json
from unittest.mock import patch

from fastapi.testclient import TestClient

from fiscaliq import db, entities, ingest, laws, reconcile, spending, synthetic
from fiscaliq.api import app
from .test_api import ApiCase
from .test_laws import later
from .test_refreshes import T

# In this file XC stands for the second simulated act, so two organizations hold links to two different laws.
CODES = dict(synthetic.FUND_CODES, XC=["Disaster P.L. 119-9901"])
XA_ORG, XC_ORG, AWARD = "TESTUEI00007", "TESTUEI00003", "CONT_AWD_SIM_7_2024"
WHY = dict(reviewer=synthetic.REVIEWER, rationale="Fictional decision for a test.")


def short(url, body=None):
    """The account list of a code, one dollar away from its own total."""
    page = json.loads(synthetic._laws(url, body))
    if url == laws.ACCOUNTS:
        page["totals"]["obligation"] += 1
    return json.dumps(page).encode()


def funding(source=synthetic._awards, when=T(1)):
    return later(spending.capture_funding([AWARD], source), when)


class SupportCase(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(synthetic, "FUND_CODES", CODES))
        self.client = self.enterContext(TestClient(app))
        self.codes(["XC"], "2099-01-01T00:00:00+00:00")
        with db.connect(self.dsn) as conn:
            self.orgs = {r["identifier"]: r for r in conn.execute("SELECT * FROM approved_mapping WHERE scheme='uei'")}
            self.decide(conn, "XC", "119-9901", "999-0001")

    def codes(self, codes, when, source=synthetic._laws):
        return ingest.load(later(laws.capture_codes(codes, source), when), self.dsn)

    def decide(self, conn, code, law, account, decision="approved"):
        laws.decide(conn, fund_code=code, law_id=law, federal_account=account, decision=decision, locator="Simulated section 1",
                    evidence_url=f"https://example.invalid/synthetic/law/{law}", **WHY)

    def items(self, uei, kind="funding", **params):
        return self.client.get(f"/api/organizations/{self.orgs[uei]['org_id']}/items", params=dict(kind=kind, limit=100, **params)).json()["items"]

    def linked(self, uei):
        return [i for i in self.items(uei) if i["law_status"] == "linked"]

    def again(self, ref):
        return self.client.get("/api/items", params=dict(ref=ref)).json()["items"][0]

    def agree(self):
        with db.connect(self.dsn) as conn:
            self.assertEqual(reconcile.support_differences(conn) + reconcile.law_differences(conn) + reconcile.refresh_differences(conn), [])

    @staticmethod
    def refused(item):
        return [(s["role"], s["native_id"], s["refresh"]["reason"], s["refresh"]["standing"]) for s in item["supports"] if s["refresh"]]


class ListingTests(SupportCase):
    WARNING = [("fund_code_accounts", "XA", "listing_total_differs", "earlier_snapshot")]

    def test_only_links_through_the_refused_listing_are_marked(self):
        before, other = self.linked(XA_ORG), self.linked(XC_ORG)
        self.assertTrue(before and other)
        self.assertEqual({i["law_id"] for i in other}, {"119-9901"})
        self.codes(["XA"], T(1), short)
        self.agree()
        now = {i["ref"]: i for i in self.items(XA_ORG)}
        for item in before:
            self.assertEqual(self.refused(now[item["ref"]]), self.WARNING)
            self.assertIsNone(now[item["ref"]]["refresh"])  # The award itself was not refused.
            self.assertEqual((now[item["ref"]]["seal"], now[item["ref"]]["amount"]), (item["seal"], item["amount"]))
        self.assertTrue(all(not self.refused(i) for i in now.values() if i["fund_code"] == "Q"))
        self.assertEqual([i["supports"] for i in self.linked(XC_ORG)], [i["supports"] for i in other])
        self.assertTrue(all(not self.refused(i) for i in other))

    def test_an_award_refusal_and_a_listing_refusal_stay_apart(self):
        def state():
            item = next(i for i in self.linked(XA_ORG) if i["award_id"] == AWARD)
            return item["refresh"] and item["refresh"]["reason"], self.refused(item)
        ingest.load(funding(synthetic._unclear), self.dsn)
        self.assertEqual(state(), ("award_control_unclear", []))
        self.codes(["XA"], T(1), short)
        self.assertEqual(state(), ("award_control_unclear", self.WARNING))
        ingest.load(funding(when=T(2)), self.dsn)
        self.assertEqual(state(), (None, self.WARNING))
        self.codes(["XA"], T(1))  # Read at the same moment, so nothing shows that it came later.
        self.assertEqual(state(), (None, self.WARNING))
        self.codes(["XA"], T(2))
        self.assertEqual(state(), (None, []))
        self.agree()

    def test_a_withdrawn_link_rests_on_no_listing(self):
        item = self.linked(XA_ORG)[0]
        self.codes(["XA"], T(1), short)
        with db.connect(self.dsn) as conn:
            self.decide(conn, "XA", "118-9901", item["federal_account"], "withdrawn")
        now = self.again(item["ref"])["item"]
        self.assertEqual((now["law_status"], now["law_id"], self.refused(now)), ("awaiting_review", None, []))
        self.assertEqual({s["role"] for s in now["supports"]}, {"award_control"})
        self.assertNotEqual(now["seal"], item["seal"])
        self.agree()
        # The reviewer still sees the refusal, and a new approval brings the warning back.
        with db.connect(self.dsn) as conn:
            self.assertTrue(all(r["listing_not_refreshed"] for r in laws.queue(conn) if r["fund_code"] == "XA"))
            self.decide(conn, "XA", "118-9901", item["federal_account"])
        self.assertEqual(self.refused(self.again(item["ref"])["item"]), self.WARNING)
        # Without an approved recipient nothing is said at all.
        with db.connect(self.dsn) as conn:
            entities.revoke(conn, self.orgs[XA_ORG]["review_id"], evidence_url="https://example.invalid/x", **WHY)
        self.assertEqual(self.again(item["ref"]), dict(ref=item["ref"], available=False, item=None))
        self.assertEqual(self.one("SELECT count(*) FROM funding_support WHERE org_id=%s", (self.orgs[XA_ORG]["org_id"],)), 0)
        self.agree()

    def test_recovery_with_other_contents_reopens_the_review(self):
        item = self.linked(XA_ORG)[0]
        self.codes(["XA"], T(1), short)

        def revised(url, body=None):
            page = json.loads(synthetic._laws(url, body))
            if url == laws.ACCOUNTS:
                for row in (page["results"][0], page["results"][0]["children"][0], page["totals"]):
                    row["obligation"] += 5
            return json.dumps(page).encode()
        self.codes(["XA"], T(2), revised)
        now = self.again(item["ref"])["item"]
        self.assertEqual((now["law_status"], self.refused(now)), ("review_outdated", []))
        self.agree()

    def test_a_listing_never_accepted_is_not_an_absent_account(self):
        with patch.object(synthetic, "FUND_CODES", dict(CODES, Q=["Emergency P.L. 118-9901"])):
            self.codes(["Q"], T(1), short)
        found = [i for i in self.items(XA_ORG) if i["fund_code"] == "Q"]
        self.assertEqual({i["law_status"] for i in found}, {"account_not_listed"})
        for item in found:
            self.assertEqual(self.refused(item), [("fund_code_accounts", "Q", "listing_total_differs", "never_loaded")])
            self.assertIsNone(next(s for s in item["supports"] if s["role"] == "fund_code_accounts")["source"])
        self.agree()

    def test_law_panels_mark_the_same_links(self):
        self.codes(["XA"], T(1), short)
        org = self.orgs[XA_ORG]["org_id"]
        for uei, marked in ((XA_ORG, True), (XC_ORG, False)):
            rows = [r for y in (2023, 2024, 2025) for r in self.client.get(f"/api/organizations/{self.orgs[uei]['org_id']}/laws", params=dict(fiscal_year=y)).json()["laws"]]
            self.assertTrue(rows)
            self.assertEqual({r["listing_refused_at"] is not None for r in rows}, {marked})
        chain = self.client.get(f"/api/organizations/{org}/chains/118-9901").json()["funding"]
        self.assertTrue(chain and all(r["listing_refused_at"].startswith("2100-01-01") for r in chain))
        account = self.linked(XA_ORG)[0]["federal_account"]
        proof = self.client.get("/api/evidence", params=dict(src_type="law", src_id="118-9901", dst_type="federal_account", dst_id=account, kind="law_account", year=2024)).json()
        self.assertEqual({s["record_type"]: bool(s["refused_at"]) for s in proof[0]["support"]}, dict(fund_code=False, fund_code_listing=True, enacted_law=False))
        quality = {q["id"]: q["records"] for q in self.client.get("/api/meta").json()["quality"]}
        self.assertEqual(quality["law_link_earlier_listing"], 2)


class CitationTests(SupportCase):
    def test_every_stated_fact_has_a_cited_record(self):
        for uei in self.orgs:
            for item in self.items(uei):
                roles = {s["role"]: s for s in item["supports"]}
                self.assertEqual(roles["award_control"]["native_id"], item["award_id"])
                if item["law_id"]:
                    self.assertEqual((roles["enactment"]["native_id"], roles["enactment"]["source"]["source"]), (item["law_id"], "Congress"))
                    self.assertEqual(set(roles), {"award_control", "fund_code", "fund_code_accounts", "enactment"})
            for item in self.items(uei, "contribution"):
                self.assertEqual({s["role"] for s in item["supports"]}, {"report_total", "recipient_name"})
            for item in self.items(uei, "citation", basis=["documented", "assumed", "doubtful"]):
                roles = {s["role"]: s["native_id"] for s in item["supports"]}
                self.assertEqual(roles.get("enactment"), item["law_id"])
                self.assertEqual("assumed_bill" in roles, item["basis"] != "documented")
                self.assertEqual("other_bill" in roles, any("-" in d for d in item["doubts"]))
        self.agree()

    def test_a_support_of_the_wrong_record_is_caught(self):
        with db.connect(self.dsn) as conn:
            conn.execute("UPDATE enacted_law SET evidence=(SELECT evidence FROM enacted_law WHERE law_id='119-9901') WHERE law_id='118-9901'")
            self.assertIn(("citation_support", "enacted_law", "118-9901"), {w[:3] for w in reconcile.support_differences(conn)})


del ApiCase, SupportCase
