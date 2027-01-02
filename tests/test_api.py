"""HTTP API over the fictional dataset in real PostgreSQL."""
from decimal import Decimal
import os
from unittest.mock import patch

from fastapi.testclient import TestClient

from fiscaliq.api import app
from pipeline import generate
from .support import DatabaseCase


class ApiCase(DatabaseCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, FISCALIQ_DATABASE_URL=self.dsn)
        env.start()
        self.addCleanup(env.stop)


class ApiTests(ApiCase):
    seeded = True

    def setUp(self):
        super().setUp()
        self.client = self.enterContext(TestClient(app))

    def get(self, path, status=200, **params):
        response = self.client.get("/api/" + path, params=params)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_meta_names_the_dataset(self):
        meta = self.get("meta")
        self.assertEqual(meta["dataset"], "synthetic")
        self.assertEqual({s["source"] for s in meta["sources"]}, {"LDA", "FEC", "Congress", "USAspending", "GovInfo"})
        self.assertGreater({q["id"]: q["records"] for q in meta["quality"]}["unmapped_contract_actions"], 0)

    def test_totals_and_filters(self):
        want = [r for r in generate() if r["year"] == 2025 and r["sector"] == "Energy"]
        rows, totals = self.get("organizations", year=2025, sector="Energy"), self.get("totals", year=2025, sector="Energy")
        self.assertEqual({r["name"] for r in rows}, {r["org"] for r in want})
        for measure in ("obligations", "lobbying", "contributions"):
            self.assertEqual(Decimal(totals[measure]), sum(r[measure] for r in want))
            self.assertIsInstance(totals[measure], str)
        for params in (dict(year=2022), dict(sector="Other")):
            self.get("organizations", 422, **params)

    def test_records_add_up_with_lineage(self):
        for measure in ("obligations", "lobbying", "contributions"):
            want = next(r for r in generate() if r["org"] == "Meridian Vale" and r["year"] == 2024)
            rows = self.get("organizations/meridian-vale/records", year=2024, measure=measure)
            self.assertEqual(sum(Decimal(r["amount"]) for r in rows), want[measure])
            self.assertTrue(all(r["public_url"].startswith("https://example.invalid/") and r["payload_sha256"] for r in rows))
            part = self.get("organizations/meridian-vale/records", year=2024, measure=measure, limit=1, offset=1)
            self.assertEqual(part, rows[1:2])

    def test_quarters(self):
        rows = self.get("organizations/crest-bay/quarters")
        self.assertEqual(len(rows), 12)
        self.assertIsNone(rows[2]["lobbying_ttm"])
        self.assertEqual(Decimal(rows[3]["lobbying_ttm"]), 700000)
        self.get("organizations/none/quarters", 404)

    def test_unapproved_entities_never_appear(self):
        seen = [self.client.get("/api/meta").text]
        for year in (2023, 2024, 2025):
            for org in self.get("organizations", year=year):
                seen.append(self.client.get("/api/graph", params=dict(type="organization", id=org["org_id"], year=year, depth=3, limit=300)).text)
        for hidden in ("ARCWELL UNION FOUNDATION", "TESTUEI00009", '"2077"', "C99900009"):  # Quoted: a timestamp can contain the bare digits.
            self.assertNotIn(hidden, "".join(seen))
        for kind, key in (("recipient", "TESTUEI00009"), ("committee", "C99900009"), ("lda_client", "2077"), ("organization", "none")):
            self.get("graph", 404, type=kind, id=key)

    def test_graph_steps_basis_and_evidence(self):
        one = self.get("graph", type="organization", id="meridian-vale", year=2024)
        self.assertEqual({e["basis"] for e in one["edges"]}, {"reviewed"})
        two = self.get("graph", type="organization", id="meridian-vale", year=2024, depth=2)
        kinds = {e["kind"]: e for e in two["edges"]}
        self.assertEqual({"contract_obligation", "reported_issue", "cited_bill", "pac_contribution"} - set(kinds), set())
        nodes = {(n["type"], n["id"]) for n in two["nodes"]}
        for e in two["edges"]:
            self.assertLessEqual({(e["src_type"], e["src_id"]), (e["dst_type"], e["dst_id"])}, nodes)
            proof = self.get("evidence", year=2024, **{k: e[k] for k in ("src_type", "src_id", "dst_type", "dst_id", "kind")})
            self.assertEqual(len(proof), e["records"])
            if e["amount"]:
                self.assertEqual(sum(Decimal(p["amount"]) for p in proof), Decimal(e["amount"]))
            if e["basis"] == "reviewed":
                self.assertEqual(proof[0]["reviewer"], "a reviewer")
            self.assertTrue(all(p["rationale"] for p in proof))
        inferred = [e for e in two["edges"] if e["inferred_records"] == e["records"]]
        self.assertTrue(all(e["basis"] == "inferred" for e in inferred))
        self.assertTrue(inferred and all("S. 99001" in p["rationale"] for e in inferred for p in self.get(
            "evidence", year=2024, **{k: e[k] for k in ("src_type", "src_id", "dst_type", "dst_id", "kind")})))

    def test_partial_assumptions_remain_visible(self):
        result = self.get("graph", type="organization", id="meridian-vale", year=2024, depth=2)
        mixed = [e for e in result["edges"] if 0 < e["inferred_records"] < e["records"]]
        self.assertTrue(mixed)
        for edge in mixed:
            self.assertEqual(edge["basis"], "inferred")
            proof = self.get("evidence", year=2024, **{k: edge[k] for k in
                             ("src_type", "src_id", "dst_type", "dst_id", "kind")})
            self.assertEqual({p["basis"] for p in proof}, {"documented", "inferred"})

    def test_shared_bill_connects_clients(self):
        result = self.get("graph", type="bill", id="118-hr-90001", year=2024)
        self.assertEqual({n["id"] for n in result["nodes"] if n["type"] == "lda_client"}, {"2001", "2005"})

    def test_node_limit(self):
        result = self.get("graph", type="organization", id="meridian-vale", year=2024, depth=3, limit=10)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["nodes"]), 10)

    def test_read_only(self):
        for method in ("post", "put", "patch", "delete"):
            self.assertEqual(getattr(self.client, method)("/api/organizations").status_code, 405)

    def test_static_files_are_limited(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/app.js").status_code, 200)
        for path in ("/pipeline.py", "/.git/config", "/..%2fREADME.md"):
            self.assertIn(self.client.get(path).status_code, (404, 422))


class ProductionGateTests(ApiCase):
    kind = "production"

    def test_requires_owner_approval(self):
        with self.assertRaisesRegex(RuntimeError, "owner approval"), TestClient(app):
            pass
        with patch.dict(os.environ, FISCALIQ_ALLOW_PRODUCTION="owner-approved"), TestClient(app) as client:
            self.assertEqual(client.get("/api/meta").json()["dataset"], "production")
