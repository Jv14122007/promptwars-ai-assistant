"""Unit tests for smart redistribution constraints, human approval, and procurement."""

import os
import tempfile
import unittest

from database import get_connection, init_db
from services.procurement import generate_procurement_plan
from services.redistribution import (
    execute_approved_transfer,
    generate_redistribution_recommendations,
    record_transfer_decision,
)


class TestRedistributionAndProcurement(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_medsupply.db")
        init_db(self.db_path, seed=True)
        self.conn = get_connection(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp_dir.cleanup()

    def test_redistribution_respects_donor_safety_stock(self):
        data = generate_redistribution_recommendations(self.conn)
        recs = data["recommendations"]
        self.assertGreater(len(recs), 0)

        for r in recs:
            remaining_at_donor = r["source_usable_stock"] - r["recommended_qty"]
            self.assertGreaterEqual(
                remaining_at_donor,
                r["source_safety_floor"],
                f"Donor safety floor violated for {r['medicine_name']} from {r['source_code']}",
            )
            self.assertTrue(r["requires_human_approval"])

    def test_max_distance_constraint_filters_far_transfers(self):
        tight = generate_redistribution_recommendations(
            self.conn, constraints={"max_distance_km": 12.0}
        )
        for r in tight["recommendations"]:
            self.assertLessEqual(r["distance_km"], 12.0)
        self.assertGreater(len(tight["skipped_by_constraints"]), 0)

    def test_cold_chain_constraint_blocks_non_cold_chain_facility(self):
        # Add a critical shortage of Insulin (cold-chain) at PHC-01 (no cold chain)
        phc_id = self.conn.execute("SELECT id FROM facilities WHERE code='PHC-01'").fetchone()["id"]
        ins_id = self.conn.execute("SELECT id FROM medicines WHERE sku='MED-INSGL'").fetchone()["id"]
        # Seed consumption at PHC-01 for Insulin with near-zero stock
        self.conn.execute(
            """
            INSERT INTO consumption_history (facility_id, medicine_id, consumption_date, quantity_used)
            VALUES (?, ?, date('now', '-1 day'), 10)
            """,
            (phc_id, ins_id),
        )
        self.conn.commit()

        data = generate_redistribution_recommendations(
            self.conn, constraints={"respect_cold_chain": True}
        )
        # Ensure no cold-chain Insulin transfer is recommended to PHC-01
        phc_ins_recs = [
            r
            for r in data["recommendations"]
            if r["dest_facility_id"] == phc_id and r["medicine_id"] == ins_id
        ]
        self.assertEqual(len(phc_ins_recs), 0)
        cold_blocks = [
            s
            for s in data["skipped_by_constraints"]
            if s["destination"] == "PHC-01" and "cold-chain" in s["constraint"].lower()
        ]
        self.assertGreater(len(cold_blocks), 0)

    def test_human_approval_required_before_inventory_changes(self):
        data = generate_redistribution_recommendations(self.conn)
        rec = data["recommendations"][0]

        src_before = self.conn.execute(
            "SELECT quantity FROM inventory_batches WHERE id = ?", (rec["batch_id"],)
        ).fetchone()["quantity"]

        # Step 1: Record human approval -> inventory must NOT move yet
        decision_id = record_transfer_decision(
            conn=self.conn,
            medicine_id=rec["medicine_id"],
            source_facility_id=rec["source_facility_id"],
            dest_facility_id=rec["dest_facility_id"],
            batch_id=rec["batch_id"],
            quantity=rec["recommended_qty"],
            status="Approved",
            reason=rec["reason"],
            decided_by="Dr. Test Reviewer",
        )

        src_after_approval = self.conn.execute(
            "SELECT quantity FROM inventory_batches WHERE id = ?", (rec["batch_id"],)
        ).fetchone()["quantity"]
        self.assertEqual(src_before, src_after_approval)

        # Step 2: Explicit execution moves stock atomically
        exec_res = execute_approved_transfer(self.conn, decision_id, "Logistics Lead")
        self.assertEqual(exec_res["status"], "Executed")

        src_after_exec = self.conn.execute(
            "SELECT quantity FROM inventory_batches WHERE id = ?", (rec["batch_id"],)
        ).fetchone()["quantity"]
        self.assertEqual(src_after_exec, src_before - rec["recommended_qty"])

        # Destination now has the transferred batch
        dest_batch = self.conn.execute(
            "SELECT * FROM inventory_batches WHERE facility_id = ? AND batch_number = ?",
            (rec["dest_facility_id"], exec_res["new_batch_number"]),
        ).fetchone()
        self.assertIsNotNone(dest_batch)
        self.assertEqual(dest_batch["quantity"], rec["recommended_qty"])

        # Step 3: Re-executing the same transfer must be rejected
        with self.assertRaises(ValueError):
            execute_approved_transfer(self.conn, decision_id, "Logistics Lead")

        # Source stock must remain unchanged after the rejected attempt
        src_after_second_exec = self.conn.execute(
            "SELECT quantity FROM inventory_batches WHERE id = ?",
            (rec["batch_id"],),
        ).fetchone()["quantity"]

        self.assertEqual(src_after_second_exec, src_after_exec)

        # Exactly one destination batch must exist
        dest_count = self.conn.execute(
            "SELECT COUNT(*) FROM inventory_batches "
            "WHERE facility_id = ? AND batch_number = ?",
            (rec["dest_facility_id"], exec_res["new_batch_number"]),
        ).fetchone()[0]

        self.assertEqual(dest_count, 1)

        # Transfer decision must remain Executed
        status = self.conn.execute(
            "SELECT status FROM transfer_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()["status"]

        self.assertEqual(status, "Executed")

    def test_procurement_plan_uses_lead_time_and_inbound_transfers(self):
        plan = generate_procurement_plan(self.conn, target_coverage_days=30)
        recs = plan["recommendations"]
        self.assertGreater(len(recs), 0)

        for item in recs:
            self.assertLessEqual(item["usable_stock"], item["reorder_point"])
            self.assertEqual(
                item["suggested_order_qty"],
                item["target_stock"] - item["usable_stock"],
            )
            self.assertEqual(
                item["net_order_qty"],
                max(0, item["suggested_order_qty"] - item["inbound_transfer_qty"]),
            )
            self.assertIn("reorder point", item["reasoning"].lower())


if __name__ == "__main__":
    unittest.main()
