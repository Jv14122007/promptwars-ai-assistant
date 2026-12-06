"""SQLite database initialization and simulated demo data seeder."""

from datetime import date, datetime, timedelta
import math
import os
import sqlite3
from typing import Optional

from config import Config


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS facilities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    code TEXT NOT NULL UNIQUE,
    facility_type TEXT NOT NULL,
    city TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    cold_chain_capable INTEGER NOT NULL DEFAULT 1,
    bed_capacity INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS medicines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    sku TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    unit TEXT NOT NULL,
    unit_cost REAL NOT NULL,
    supplier_lead_time_days INTEGER NOT NULL,
    safety_stock_days INTEGER NOT NULL DEFAULT 10,
    requires_cold_chain INTEGER NOT NULL DEFAULT 0,
    criticality TEXT NOT NULL DEFAULT 'High'
);

CREATE TABLE IF NOT EXISTS inventory_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    batch_number TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity >= 0),
    expiry_date TEXT NOT NULL,
    received_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS consumption_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    consumption_date TEXT NOT NULL,
    quantity_used INTEGER NOT NULL CHECK(quantity_used >= 0),
    UNIQUE(facility_id, medicine_id, consumption_date)
);

CREATE TABLE IF NOT EXISTS transfer_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    source_facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    dest_facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    batch_id INTEGER REFERENCES inventory_batches(id) ON DELETE SET NULL,
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    status TEXT NOT NULL CHECK(status IN ('Pending', 'Approved', 'Rejected', 'Executed')),
    reason TEXT NOT NULL,
    reviewer_note TEXT DEFAULT '',
    decided_by TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS procurement_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    recommended_qty INTEGER NOT NULL CHECK(recommended_qty > 0),
    approved_qty INTEGER,
    status TEXT NOT NULL CHECK(status IN ('Pending', 'Approved', 'Dismissed')),
    reason TEXT NOT NULL,
    decided_by TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_batches_fac_med_qty
    ON inventory_batches(facility_id, medicine_id, quantity);
CREATE INDEX IF NOT EXISTS idx_batches_expiry
    ON inventory_batches(expiry_date);
CREATE INDEX IF NOT EXISTS idx_consumption_date_pair
    ON consumption_history(consumption_date, facility_id, medicine_id);
CREATE INDEX IF NOT EXISTS idx_transfer_status
    ON transfer_decisions(status);
CREATE INDEX IF NOT EXISTS idx_procurement_fac_med
    ON procurement_decisions(facility_id, medicine_id);
"""


def get_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    """Create a SQLite connection with Row factory and foreign keys enabled."""
    path = db_path or Config.DATABASE_PATH
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Optional[str] = None, seed: bool = True) -> None:
    """Initialize SQLite schema and populate simulated data if empty."""
    resolved_path = db_path or Config.DATABASE_PATH
    conn = get_connection(resolved_path)
    try:
        if resolved_path not in (":memory:", "NUL") and not resolved_path.startswith("file:"):
            try:
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.execute("PRAGMA synchronous = NORMAL;")
            except sqlite3.OperationalError:
                pass
        conn.executescript(SCHEMA_SQL)
        conn.commit()
        if seed:
            conn.execute("BEGIN IMMEDIATE;")
            count = conn.execute("SELECT COUNT(*) AS cnt FROM facilities").fetchone()["cnt"]
            if count == 0:
                seed_demo_data(conn)
            else:
                conn.commit()
    finally:
        conn.close()


def reset_demo_data(db_path: Optional[str] = None) -> None:
    """Clear all tables and re-seed fresh simulated demo data."""
    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            DELETE FROM transfer_decisions;
            DELETE FROM procurement_decisions;
            DELETE FROM consumption_history;
            DELETE FROM inventory_batches;
            DELETE FROM medicines;
            DELETE FROM facilities;
            DELETE FROM sqlite_sequence;
            """
        )
        conn.commit()
        seed_demo_data(conn)
    finally:
        conn.close()


def seed_demo_data(conn: sqlite3.Connection, ref_date: Optional[date] = None) -> None:
    """Populate realistic simulated healthcare supply data (35 days history)."""
    today = ref_date or date.today()
    now_str = datetime.now().isoformat(timespec="seconds")

    # 1. Facilities (4 healthcare facilities across a regional network)
    facilities = [
        (
            "Central Regional Medical Depot",
            "DEPOT-01",
            "Regional Depot",
            "Chennai Central",
            13.0827,
            80.2707,
            1,
            0,
        ),
        (
            "Metro General Hospital",
            "HOSP-01",
            "Tertiary Hospital",
            "Adyar",
            13.0012,
            80.2565,
            1,
            450,
        ),
        (
            "District Community Clinic",
            "CLINIC-01",
            "Community Clinic",
            "Tambaram",
            12.9249,
            80.1000,
            1,
            120,
        ),
        (
            "Rural Primary Health Center",
            "PHC-01",
            "Primary Health Center",
            "Chengalpattu",
            12.6921,
            79.9760,
            0,
            35,
        ),
    ]
    conn.executemany(
        """
        INSERT INTO facilities
            (name, code, facility_type, city, latitude, longitude, cold_chain_capable, bed_capacity)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        facilities,
    )

    facility_rows = conn.execute("SELECT id, code FROM facilities").fetchall()
    fac_id = {row["code"]: row["id"] for row in facility_rows}

    # 2. Medicines (10 essential medicines with varied lead times and cold-chain flags)
    medicines = [
        ("Amoxicillin 500mg", "MED-AMX500", "Antibiotic", "tablets", 0.18, 5, 10, 0, "Critical"),
        ("Insulin Glargine 100U/mL", "MED-INSGL", "Endocrine", "pens", 12.50, 10, 14, 1, "Critical"),
        ("Paracetamol 500mg", "MED-PCM500", "Analgesic", "tablets", 0.05, 3, 7, 0, "Standard"),
        ("Azithromycin 250mg", "MED-AZM250", "Antibiotic", "tablets", 0.45, 7, 10, 0, "High"),
        ("Metformin 500mg", "MED-MET500", "Antidiabetic", "tablets", 0.08, 6, 10, 0, "High"),
        ("Ceftriaxone 1g Vial", "MED-CEF1G", "Injectable Antibiotic", "vials", 3.20, 9, 12, 0, "Critical"),
        ("Oral Rehydration Salts (ORS)", "MED-ORS01", "Hydration", "packets", 0.25, 4, 10, 0, "High"),
        ("Salbutamol Inhaler 100mcg", "MED-SALB", "Respiratory", "inhalers", 4.80, 8, 12, 0, "Critical"),
        ("Epinephrine 1mg/mL", "MED-EPIN", "Emergency", "ampoules", 5.50, 14, 15, 0, "Critical"),
        ("Oxytocin 10 IU/mL", "MED-OXYT", "Maternal Care", "ampoules", 1.90, 12, 14, 1, "Critical"),
    ]
    conn.executemany(
        """
        INSERT INTO medicines
            (name, sku, category, unit, unit_cost, supplier_lead_time_days,
             safety_stock_days, requires_cold_chain, criticality)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        medicines,
    )

    med_rows = conn.execute("SELECT id, sku FROM medicines").fetchall()
    med_id = {row["sku"]: row["id"] for row in med_rows}

    # 3. Daily baseline consumption rates per (facility_code, medicine_sku)
    # Carefully calibrated to demonstrate shortages, surpluses, wastage, and procurements.
    daily_rates = {
        # Amoxicillin 500mg: PHC-01 short, DEPOT-01 surplus
        ("DEPOT-01", "MED-AMX500"): 55,
        ("HOSP-01", "MED-AMX500"): 80,
        ("CLINIC-01", "MED-AMX500"): 40,
        ("PHC-01", "MED-AMX500"): 45,
        # Insulin Glargine (cold-chain): CLINIC-01 short, DEPOT-01 surplus
        ("DEPOT-01", "MED-INSGL"): 10,
        ("HOSP-01", "MED-INSGL"): 18,
        ("CLINIC-01", "MED-INSGL"): 9,
        # Paracetamol 500mg: generally healthy, PHC has 90-day batch fully consumed
        ("DEPOT-01", "MED-PCM500"): 70,
        ("HOSP-01", "MED-PCM500"): 110,
        ("CLINIC-01", "MED-PCM500"): 55,
        ("PHC-01", "MED-PCM500"): 35,
        # Azithromycin 250mg: CLINIC-01 has 60-day expiring wastage, PHC has expired batch
        ("DEPOT-01", "MED-AZM250"): 20,
        ("HOSP-01", "MED-AZM250"): 30,
        ("CLINIC-01", "MED-AZM250"): 6,
        ("PHC-01", "MED-AZM250"): 12,
        # Metformin 500mg: HOSP-01 has 30-day expiring batch (wastage!), CLINIC-01 moderate
        ("DEPOT-01", "MED-MET500"): 40,
        ("HOSP-01", "MED-MET500"): 25,
        ("CLINIC-01", "MED-MET500"): 32,
        ("PHC-01", "MED-MET500"): 20,
        # Ceftriaxone 1g Vial: CLINIC-01 short, HOSP-01 surplus
        ("DEPOT-01", "MED-CEF1G"): 16,
        ("HOSP-01", "MED-CEF1G"): 20,
        ("CLINIC-01", "MED-CEF1G"): 14,
        ("PHC-01", "MED-CEF1G"): 8,
        # ORS Packets: DEPOT-01 has 30-day expiring batch, PHC-01 low stock
        ("DEPOT-01", "MED-ORS01"): 20,
        ("HOSP-01", "MED-ORS01"): 35,
        ("CLINIC-01", "MED-ORS01"): 25,
        ("PHC-01", "MED-ORS01"): 30,
        # Salbutamol Inhaler: HOSP-01 high risk, DEPOT-01 surplus
        ("DEPOT-01", "MED-SALB"): 8,
        ("HOSP-01", "MED-SALB"): 14,
        ("CLINIC-01", "MED-SALB"): 7,
        ("PHC-01", "MED-SALB"): 5,
        # Epinephrine 1mg/mL: HOSP-01 & CLINIC-01 critical, network-wide low -> procurement!
        ("DEPOT-01", "MED-EPIN"): 6,
        ("HOSP-01", "MED-EPIN"): 5,
        ("CLINIC-01", "MED-EPIN"): 3,
        ("PHC-01", "MED-EPIN"): 2,
        # Oxytocin 10 IU/mL (cold-chain): HOSP-01 critical, network tight -> procurement!
        ("DEPOT-01", "MED-OXYT"): 8,
        ("HOSP-01", "MED-OXYT"): 10,
        ("CLINIC-01", "MED-OXYT"): 5,
    }

    # Generate 35 days of realistic deterministic consumption logs
    consumption_rows = []
    for (f_code, m_sku), base_rate in daily_rates.items():
        fid = fac_id[f_code]
        mid = med_id[m_sku]
        for day_offset in range(35, 0, -1):
            c_date = today - timedelta(days=day_offset)
            # Weekday/weekend seasonality + deterministic wave
            weekday_factor = 0.82 if c_date.weekday() >= 5 else 1.06
            wave = 1.0 + 0.12 * math.sin((day_offset + fid * 3 + mid * 2) * 0.65)
            # Slight upward demand trend in recent 10 days for critical shortages
            trend = 1.08 if day_offset <= 10 and f_code in ("PHC-01", "CLINIC-01") else 1.0
            qty = max(1, int(round(base_rate * weekday_factor * wave * trend)))
            consumption_rows.append((fid, mid, c_date.isoformat(), qty))

    conn.executemany(
        """
        INSERT INTO consumption_history (facility_id, medicine_id, consumption_date, quantity_used)
        VALUES (?, ?, ?, ?)
        """,
        consumption_rows,
    )

    # 4. Inventory Batches (facility_code, med_sku, batch_number, qty, expiry_offset_days, received_offset_days)
    batches_spec = [
        # Amoxicillin 500mg
        ("DEPOT-01", "MED-AMX500", "AMX-2601A", 1400, 145, -45),
        ("DEPOT-01", "MED-AMX500", "AMX-2604B", 1100, 240, -15),
        ("HOSP-01", "MED-AMX500", "AMX-2602H", 1950, 120, -30),
        ("CLINIC-01", "MED-AMX500", "AMX-2603C", 780, 95, -25),
        ("PHC-01", "MED-AMX500", "AMX-2512P", 155, 85, -40),  # ~3.3 days -> CRITICAL!

        # Insulin Glargine (cold-chain)
        ("DEPOT-01", "MED-INSGL", "INS-901A", 220, 110, -35),
        ("DEPOT-01", "MED-INSGL", "INS-904B", 230, 180, -12),
        ("HOSP-01", "MED-INSGL", "INS-902H", 380, 95, -28),
        ("CLINIC-01", "MED-INSGL", "INS-903C", 32, 65, -20),   # ~3.5 days -> CRITICAL!

        # Paracetamol 500mg
        ("DEPOT-01", "MED-PCM500", "PCM-401A", 2600, 190, -30),
        ("HOSP-01", "MED-PCM500", "PCM-402H", 2900, 160, -25),
        ("CLINIC-01", "MED-PCM500", "PCM-403C", 1300, 130, -20),
        ("PHC-01", "MED-PCM500", "PCM-404P", 650, 76, -50),   # 90-day bucket, consumed in ~19d -> 0 wastage

        # Azithromycin 250mg
        ("DEPOT-01", "MED-AZM250", "AZM-301A", 650, 165, -30),
        ("HOSP-01", "MED-AZM250", "AZM-302H", 720, 140, -22),
        ("CLINIC-01", "MED-AZM250", "AZM-309C", 440, 46, -60),   # 60-day bucket -> potential wastage!
        ("PHC-01", "MED-AZM250", "AZM-299P", 30, -4, -180),   # ALREADY EXPIRED (excluded from usable stock)
        ("PHC-01", "MED-AZM250", "AZM-310P", 240, 115, -18),

        # Metformin 500mg
        ("DEPOT-01", "MED-MET500", "MET-501A", 1450, 175, -35),
        ("HOSP-01", "MED-MET500", "MET-502H", 960, 22, -90),   # 30-day bucket -> ~410 wastage!
        ("HOSP-01", "MED-MET500", "MET-508H", 500, 150, -15),
        ("CLINIC-01", "MED-MET500", "MET-503C", 290, 95, -20),   # ~9 days left (needs stock!)
        ("PHC-01", "MED-MET500", "MET-504P", 510, 120, -25),

        # Ceftriaxone 1g Vial
        ("DEPOT-01", "MED-CEF1G", "CEF-601A", 420, 155, -32),
        ("HOSP-01", "MED-CEF1G", "CEF-602H", 450, 110, -28),
        ("HOSP-01", "MED-CEF1G", "CEF-605H", 420, 190, -10),   # Large surplus at HOSP-01!
        ("CLINIC-01", "MED-CEF1G", "CEF-603C", 46, 80, -20),    # ~3.2 days -> CRITICAL!
        ("PHC-01", "MED-CEF1G", "CEF-604P", 210, 105, -22),

        # ORS Packets
        ("DEPOT-01", "MED-ORS01", "ORS-701A", 1050, 26, -75),  # 30-day bucket -> wastage risk!
        ("DEPOT-01", "MED-ORS01", "ORS-706A", 900, 160, -14),
        ("HOSP-01", "MED-ORS01", "ORS-702H", 890, 135, -30),
        ("CLINIC-01", "MED-ORS01", "ORS-703C", 640, 120, -25),
        ("PHC-01", "MED-ORS01", "ORS-704P", 145, 95, -18),   # ~4.7 days -> CRITICAL!

        # Salbutamol Inhaler
        ("DEPOT-01", "MED-SALB", "SAL-801A", 390, 185, -30),
        ("HOSP-01", "MED-SALB", "SAL-802H", 84, 115, -24),    # ~6 days -> CRITICAL (<8d lead time)
        ("CLINIC-01", "MED-SALB", "SAL-803C", 185, 140, -18),
        ("PHC-01", "MED-SALB", "SAL-804P", 125, 130, -16),

        # Epinephrine 1mg/mL (Network-wide tight -> Procurement needed!)
        ("DEPOT-01", "MED-EPIN", "EPI-101A", 110, 140, -30),
        ("HOSP-01", "MED-EPIN", "EPI-102H", 26, 95, -25),     # ~5.2 days (lead time 14d!)
        ("CLINIC-01", "MED-EPIN", "EPI-103C", 17, 105, -20),    # ~5.6 days (lead time 14d!)
        ("PHC-01", "MED-EPIN", "EPI-104P", 44, 120, -15),

        # Oxytocin 10 IU/mL (Cold-chain, HOSP-01 tight -> Procurement needed!)
        ("DEPOT-01", "MED-OXYT", "OXY-201A", 135, 130, -25),
        ("HOSP-01", "MED-OXYT", "OXY-202H", 48, 52, -30),     # ~4.8 days (lead time 12d!) + 60d bucket
        ("CLINIC-01", "MED-OXYT", "OXY-203C", 125, 115, -18),
    ]

    batch_rows = []
    for f_code, m_sku, b_num, qty, exp_off, rec_off in batches_spec:
        exp_date = (today + timedelta(days=exp_off)).isoformat()
        rec_date = (today + timedelta(days=rec_off)).isoformat()
        batch_rows.append((fac_id[f_code], med_id[m_sku], b_num, qty, exp_date, rec_date, now_str))

    conn.executemany(
        """
        INSERT INTO inventory_batches
            (facility_id, medicine_id, batch_number, quantity, expiry_date, received_date, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        batch_rows,
    )
    conn.commit()
