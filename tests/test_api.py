"""Integration tests for Flask pages and REST API endpoints."""

from datetime import date, timedelta
import os
import tempfile
import unittest

from app import create_app


class TestFlaskAppAndAPI(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_api.db")
        self.app = create_app({"TESTING": True, "DATABASE_PATH": self.db_path})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_all_pages_render_200(self):
        for route in [
            "/",
            "/inventory",
            "/stockout",
            "/expiry",
            "/redistribution",
            "/procurement",
            "/intelligence",
        ]:
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, f"Route {route} failed")

    def test_inventory_crud_and_validation(self):
        # Invalid create -> 400
        bad = self.client.post(
            "/api/inventory",
            json={"facility_id": 1, "medicine_id": 1, "batch_number": "", "quantity": -5},
        )
        self.assertEqual(bad.status_code, 400)

        # Valid create -> 201
        exp = (date.today() + timedelta(days=90)).isoformat()
        created = self.client.post(
            "/api/inventory",
            json={
                "facility_id": 1,
                "medicine_id": 1,
                "batch_number": "TEST-BATCH-99",
                "quantity": 150,
                "expiry_date": exp,
            },
        )
        self.assertEqual(created.status_code, 201)
        batch_id = created.get_json()["id"]

        # Update -> 200
        updated = self.client.put(
            f"/api/inventory/{batch_id}",
            json={"quantity": 200, "batch_number": "TEST-BATCH-99R"},
        )
        self.assertEqual(updated.status_code, 200)

        # Filter verify
        listing = self.client.get("/api/inventory?q=TEST-BATCH-99R").get_json()
        self.assertEqual(listing["count"], 1)
        self.assertEqual(listing["batches"][0]["quantity"], 200)

        # Delete -> 200
        deleted = self.client.delete(f"/api/inventory/{batch_id}")
        self.assertEqual(deleted.status_code, 200)

    def test_core_intelligence_endpoints(self):
        for endpoint in [
            "/api/dashboard",
            "/api/stockout",
            "/api/expiry",
            "/api/redistribution",
            "/api/procurement",
            "/api/intelligence",
        ]:
            resp = self.client.get(endpoint)
            self.assertEqual(resp.status_code, 200, f"API {endpoint} failed")


if __name__ == "__main__":
    unittest.main()
