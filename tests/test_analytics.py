"""Unit tests for stockout prediction and FEFO expiry/wastage analytics."""

from datetime import date, timedelta
import os
import tempfile
import unittest

from database import get_connection, init_db
from services.analytics import (
    compute_expiry_intelligence,
    compute_stockout_predictions,
    get_consumption_stats,
)


class TestAnalytics(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_medsupply.db")
        init_db(self.db_path, seed=True)
        self.conn = get_connection(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp_dir.cleanup()

    def test_seeded_data_meets_minimum_requirements(self):
        fac_count = self.conn.execute("SELECT COUNT(*) FROM facilities").fetchone()[0]
        med_count = self.conn.execute("SELECT COUNT(*) FROM medicines").fetchone()[0]
        days_count = self.conn.execute(
            "SELECT COUNT(DISTINCT consumption_date) FROM consumption_history"
        ).fetchone()[0]

        self.assertGreaterEqual(fac_count, 3)
        self.assertGreaterEqual(med_count, 8)
        self.assertGreaterEqual(days_count, 30)

    def test_usable_stock_excludes_expired_batches(self):
        # PHC-01 has an expired batch (AZM-299P, 30 units) and valid batch (AZM-310P, 240 units)
        phc = self.conn.execute("SELECT id FROM facilities WHERE code='PHC-01'").fetchone()["id"]
        azm = self.conn.execute("SELECT id FROM medicines WHERE sku='MED-AZM250'").fetchone()["id"]
        preds = compute_stockout_predictions(self.conn, facility_id=phc, medicine_id=azm)
        self.assertEqual(len(preds), 1)
        p = preds[0]
        self.assertEqual(p["usable_stock"], 240)
        self.assertEqual(p["expired_stock"], 30)
        self.assertIn("Excluded 30 expired", p["reasoning"])

    def test_stockout_prediction_math_and_risk_classification(self):
        phc = self.conn.execute("SELECT id FROM facilities WHERE code='PHC-01'").fetchone()["id"]
        amx = self.conn.execute("SELECT id FROM medicines WHERE sku='MED-AMX500'").fetchone()["id"]
        preds = compute_stockout_predictions(self.conn, facility_id=phc, medicine_id=amx)
        p = preds[0]
        stats = get_consumption_stats(self.conn, phc, amx)
        expected_days = round(p["usable_stock"] / stats["avg_daily_consumption"], 1)

        self.assertEqual(p["avg_daily_consumption"], stats["avg_daily_consumption"])
        self.assertEqual(p["days_until_stockout"], expected_days)
        self.assertEqual(p["risk_level"], "Critical")
        self.assertTrue(len(p["reasoning"]) > 20)

    def test_expiry_buckets_and_fefo_wastage_calculation(self):
        data = compute_expiry_intelligence(self.conn)
        buckets = data["summary"]["bucket_counts"]
        self.assertGreaterEqual(buckets["expired"], 1)
        self.assertGreaterEqual(buckets["within_30"], 1)
        self.assertGreaterEqual(buckets["within_60"], 1)
        self.assertGreaterEqual(buckets["within_90"], 1)
        self.assertGreater(data["summary"]["total_wastage_units"], 0)

        # Verify Metformin batch at HOSP-01 (960 units, 22d expiry, ~25/day -> wastage > 0)
        met_batches = [
            b for b in data["batches"] if b["batch_number"] == "MET-502H"
        ]
        self.assertEqual(len(met_batches), 1)
        self.assertEqual(met_batches[0]["bucket_key"], "within_30")
        self.assertGreater(met_batches[0]["potential_wastage_units"], 0)

    def test_zero_consumption_batch_expiry_handles_gracefully(self):
        today = date.today()
        fac_id = self.conn.execute("SELECT id FROM facilities LIMIT 1").fetchone()["id"]
        self.conn.execute(
            """
            INSERT INTO medicines (name, sku, category, unit, unit_cost, supplier_lead_time_days)
            VALUES ('Test Drug', 'MED-TEST0', 'Test', 'vials', 1.0, 5)
            """
        )
        med_id = self.conn.execute("SELECT id FROM medicines WHERE sku='MED-TEST0'").fetchone()["id"]
        self.conn.execute(
            """
            INSERT INTO inventory_batches
                (facility_id, medicine_id, batch_number, quantity, expiry_date, received_date, created_at)
            VALUES (?, ?, 'TST-01', 50, ?, ?, ?)
            """,
            (fac_id, med_id, (today + timedelta(days=20)).isoformat(), today.isoformat(), "2026-01-01"),
        )
        self.conn.commit()

        preds = compute_stockout_predictions(self.conn, facility_id=fac_id, medicine_id=med_id)
        self.assertIsNone(preds[0]["days_until_stockout"])
        self.assertEqual(preds[0]["risk_level"], "Healthy")

        exp = compute_expiry_intelligence(self.conn, facility_id=fac_id, medicine_id=med_id)
        self.assertEqual(exp["batches"][0]["potential_wastage_units"], 50)


if __name__ == "__main__":
    unittest.main()
