"""Targeted tests for query efficiency, indexes, and exact parity of optimized analytics."""

from datetime import date, timedelta
import os
import tempfile
import unittest

from database import get_connection, init_db
from services.analytics import (
    _load_bulk_consumption_stats,
    compute_expiry_intelligence,
    compute_stockout_predictions,
    get_consumption_stats,
)
from services.decision_engine import build_decision_feed, get_dashboard_overview
from services.procurement import generate_procurement_plan
from services.redistribution import generate_redistribution_recommendations


class TestEfficiencyAndParity(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_eff.db")
        init_db(self.db_path, seed=True)
        self.conn = get_connection(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp_dir.cleanup()

    def test_indexes_and_wal_mode_created(self):
        rows = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%'"
        ).fetchall()
        names = {r["name"] for r in rows}
        self.assertTrue(
            {
                "idx_batches_fac_med_qty",
                "idx_batches_expiry",
                "idx_consumption_date_pair",
                "idx_transfer_status",
                "idx_procurement_fac_med",
            }.issubset(names)
        )
        mode = self.conn.execute("PRAGMA journal_mode;").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")

    def test_bulk_consumption_stats_matches_single_pair_stats_and_edge_cases(self):
        today = date.today()
        # Add edge-case facility/medicine consumption scenarios:
        # 1) Only recent-7d consumption (prior_count == 0)
        # 2) Only older >7d consumption (recent_count == 0)
        fac_id = self.conn.execute("SELECT id FROM facilities LIMIT 1").fetchone()["id"]
        self.conn.execute(
            "INSERT INTO medicines (name, sku, category, unit, unit_cost, supplier_lead_time_days) "
            "VALUES ('Edge Recent', 'MED-EDGER', 'Test', 'tabs', 1.0, 5)"
        )
        m_recent = self.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        self.conn.execute(
            "INSERT INTO medicines (name, sku, category, unit, unit_cost, supplier_lead_time_days) "
            "VALUES ('Edge Prior', 'MED-EDGEP', 'Test', 'tabs', 1.0, 5)"
        )
        m_prior = self.conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        self.conn.execute(
            "INSERT INTO consumption_history (facility_id, medicine_id, consumption_date, quantity_used) "
            "VALUES (?, ?, ?, 15)",
            (fac_id, m_recent, (today - timedelta(days=2)).isoformat()),
        )
        self.conn.execute(
            "INSERT INTO consumption_history (facility_id, medicine_id, consumption_date, quantity_used) "
            "VALUES (?, ?, ?, 20)",
            (fac_id, m_prior, (today - timedelta(days=15)).isoformat()),
        )
        self.conn.commit()

        bulk = _load_bulk_consumption_stats(self.conn, ref_date=today)
        pairs = self.conn.execute(
            "SELECT DISTINCT facility_id, medicine_id FROM consumption_history"
        ).fetchall()

        for row in pairs:
            fid, mid = row["facility_id"], row["medicine_id"]
            single = get_consumption_stats(self.conn, fid, mid, ref_date=today)
            b = bulk[(fid, mid)]
            for field in (
                "avg_daily_consumption",
                "recent_7d_avg",
                "prior_avg",
                "trend_pct",
                "total_30d_used",
                "days_observed",
            ):
                self.assertEqual(b[field], single[field], f"Mismatch on ({fid},{mid}).{field}")

    def test_precomputed_pipeline_parity(self):
        preds = compute_stockout_predictions(self.conn)
        exp_full = compute_expiry_intelligence(self.conn, include_reasoning=True)
        exp_fast = compute_expiry_intelligence(self.conn, include_reasoning=False)

        # Summary and wastage metrics must match regardless of include_reasoning
        self.assertEqual(exp_full["summary"], exp_fast["summary"])
        for bf, bs in zip(exp_full["batches"], exp_fast["batches"]):
            self.assertEqual(bf["potential_wastage_units"], bs["potential_wastage_units"])
            self.assertEqual(
                bf["expected_consumed_before_expiry"], bs["expected_consumed_before_expiry"]
            )
            self.assertEqual(bs["reasoning"], "")

        # Redistribution standalone vs precomputed
        redist_standalone = generate_redistribution_recommendations(self.conn)
        redist_precomputed = generate_redistribution_recommendations(
            self.conn, predictions=preds, expiry_data=exp_fast
        )
        self.assertEqual(redist_standalone, redist_precomputed)

        # Procurement standalone vs precomputed (unfiltered and filtered by facility_id)
        proc_standalone = generate_procurement_plan(self.conn)
        proc_precomputed = generate_procurement_plan(
            self.conn, predictions=preds, redist_data=redist_precomputed
        )
        self.assertEqual(proc_standalone, proc_precomputed)

        phc_id = self.conn.execute("SELECT id FROM facilities WHERE code='PHC-01'").fetchone()["id"]
        proc_filtered = generate_procurement_plan(self.conn, facility_id=phc_id)
        self.assertTrue(all(r["facility_id"] == phc_id for r in proc_filtered["recommendations"]))
        expected_phc = [
            r for r in proc_standalone["recommendations"] if r["facility_id"] == phc_id
        ]
        self.assertEqual(proc_filtered["recommendations"], expected_phc)

    def test_query_count_eliminates_n_plus_one_and_cascade(self):
        count = [0]
        self.conn.set_trace_callback(lambda _sql: count.__setitem__(0, count[0] + 1))

        count[0] = 0
        compute_stockout_predictions(self.conn)
        self.assertLessEqual(count[0], 4, f"Expected bulk queries for stockout, got {count[0]}")

        count[0] = 0
        compute_expiry_intelligence(self.conn)
        self.assertLessEqual(count[0], 3, f"Expected bulk queries for expiry, got {count[0]}")

        count[0] = 0
        overview = get_dashboard_overview(self.conn)
        self.assertLessEqual(count[0], 12, f"Expected single-pass dashboard queries, got {count[0]}")
        self.assertGreater(overview["kpis"]["total_medicines"], 0)
        self.assertGreater(len(overview["facility_overview"]), 0)

        count[0] = 0
        stockout_feed = build_decision_feed(conn=self.conn, category_filter="Stockout Risk")
        self.assertLessEqual(count[0], 4, f"Expected filtered feed queries, got {count[0]}")
        self.assertTrue(all(item["domain"] == "Stockout Risk" for item in stockout_feed))

        self.conn.set_trace_callback(None)


if __name__ == "__main__":
    unittest.main()
