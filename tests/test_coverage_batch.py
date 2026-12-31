"""Check that the ledger and the profile use the same approved coverage."""
from fastapi.testclient import TestClient
from fiscaliq.api import app
from .test_api import ApiCase


class BatchCoverageTests(ApiCase):
    seeded = True

    def test_all_rows_match_individual_coverage(self):
        with TestClient(app) as client:
            records = client.get("/api/coverage").json()
            ids = [o["org_id"] for o in client.get("/api/organizations").json()]
            self.assertEqual(len(ids), 8)
            expected = [r for key in sorted(ids) for r in client.get(f"/api/organizations/{key}/coverage").json()]
            self.assertEqual(records, expected)

    def test_sector_boundaries(self):
        with TestClient(app) as client:
            rows = client.get("/api/coverage?sector=Healthcare").json()
            self.assertEqual(len(rows), 6)
            self.assertEqual({r["org_id"] for r in rows}, {"arcwell-union", "juniper-delta"})
            self.assertEqual(client.get("/api/coverage?sector=unknown").status_code, 422)
