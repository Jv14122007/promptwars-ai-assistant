# MedSupply – Predict, Plan, Prevent

> **PromptWars Hackathon MVP** — An explainable, AI-powered medicine supply intelligence platform built with Python Flask, SQLite, Bootstrap 5, and Chart.js.

## 1. Problem Statement
Healthcare networks frequently experience simultaneous medicine shortages at peripheral clinics and surplus or near-expiry stock at central depots or larger hospitals. Without unified visibility into consumption velocity, supplier lead times, and batch-level expiry dates, facilities face preventable stockouts, emergency procurement costs, and avoidable wastage.

## 2. Solution Overview
**MedSupply – Predict, Plan, Prevent** provides healthcare supply coordinators with a centralized, transparent decision-support command center that:
- **Predicts** upcoming medicine stockouts using historical daily consumption and valid usable stock.
- **Identifies** batches expiring within 30, 60, and 90 days and estimates FEFO wastage risk.
- **Recommends** inter-facility stock transfers while protecting donor safety stock and respecting cold-chain and transport distance constraints — always requiring **human approval** before any movement.
- **Plans** external supplier purchase orders factored by lead time, safety stock, and potential internal transfer offsets.
- **Explains** every single alert and recommendation with deterministic, auditable math (no external paid AI APIs or black-box models).

---

## 3. Features & Pages

1. **Dashboard (`/`)**
   - Live KPIs: Total Medicines Tracked, Facilities Monitored, Medicines at Risk of Stockout, Medicines Expiring Soon (<=90d), Recommended Transfers.
   - Interactive Chart.js visualizations: **Stockout Forecast vs. Supplier Lead Time** and **Facility Usable Stock & Risk Profile**.
   - Facility inventory summary table and prioritized **AI Recommendations Panel**.
2. **Inventory Management (`/inventory`)**
   - Full CRUD management of medicine batches (Add, Edit, Delete) with input validation.
   - Filter by Facility, Medicine, or search Batch Number / SKU.
   - Real-time expiry countdown badges (`Expired`, `<=30d`, `<=60d`, `<=90d`, `Valid`).
3. **Predictive Stockout Intelligence (`/stockout`)**
   - Computes 30-day average daily consumption, 7-day demand trend, usable stock (excluding expired batches), and estimated days until stockout.
   - Classifies items into `Critical`, `High`, `Moderate`, or `Healthy/Surplus` with step-by-step reasoning and an interactive 30-day daily consumption trend chart modal.
4. **Expiry Intelligence (`/expiry`)**
   - Segments batches into `Expired`, `<=30 days`, `31–60 days`, `61–90 days`, and `>90 days`.
   - Simulates First-Expired, First-Out (FEFO) consumption to estimate potential wastage units and financial value at risk.
5. **Smart Redistribution (`/redistribution`)**
   - Matches surplus facilities with shortage facilities.
   - Configurable constraints: Max Distance (km), Min/Max Transfer Quantity, Min Shelf Life (days), Donor Buffer Days, and Cold-Chain compatibility check.
   - **Human-in-the-loop workflow:** Transfers are never auto-executed; reviewers explicitly `Approve` or `Reject` recommendations, and approved transfers are dispatched on explicit human confirmation.
6. **Procurement Planning (`/procurement`)**
   - Calculates suggested purchase quantities using reorder points, lead-time demand, safety stock, and configurable target coverage days.
   - Shows both Gross Order Quantity and Net Order Quantity after accounting for recommended internal transfers.
7. **AI Decision Intelligence (`/intelligence`)**
   - Displays the complete transparent rulebook (exact formulas and thresholds) alongside a filterable, prioritized Explainable Decision Feed.

---

## 4. Architecture & Project Structure

```text
promptwars-ai-assistant/
├── app.py                   # Flask app factory, error handlers, startup DB initialization
├── config.py                # Thresholds, default constraints, and disclaimer configuration
├── database.py              # SQLite schema creation and 35-day simulated data seeder
├── requirements.txt         # Lightweight Python dependencies (Flask, pytest)
├── .gitignore               # Excludes virtualenvs, *.db files, __pycache__, etc.
├── README.md                # Documentation
├── routes/
│   ├── pages.py             # Server-rendered HTML page routes
│   └── api.py               # JSON REST API endpoints with validation
├── services/
│   ├── analytics.py         # Stockout prediction & FEFO expiry/wastage calculations
│   ├── redistribution.py    # Constraint-aware transfer matching & human approval workflow
│   ├── procurement.py       # Reorder-point & lead-time procurement calculations
│   └── decision_engine.py   # Dashboard KPI aggregator & explainable rule feed
├── templates/               # Bootstrap 5 + Chart.js Jinja2 templates
├── static/
│   ├── css/style.css        # Navy/cyan healthcare analytics dashboard theme
│   └── js/app.js            # Shared fetch, toast, and UI utilities
└── tests/                   # Unit and API integration tests
```

---

## 5. Algorithms & Formulas

### A. Predictive Stockout Engine (`services/analytics.py`)
- **Usable Stock:** Sum of batch quantities where `expiry_date > today`. Expired batches are excluded.
- **Average Daily Consumption ($\bar{D}$):** Total units consumed over the 30-day lookback window divided by days observed.
- **Days Until Stockout:** $\text{Usable Stock} / \bar{D}$.
- **Risk Classification:**
  - `Critical`: `Usable Stock == 0` (with demand > 0), `Days Left <= 7`, or `Days Left < Supplier Lead Time`.
  - `High`: `Days Left <= max(14, Safety Stock Days)`.
  - `Moderate`: `Days Left <= 21`.
  - `Healthy / Surplus`: `Days Left > 21` (flagged `Surplus` when `Days Left > Safety Stock Days + 14`).

### B. FEFO Expiry & Wastage Estimation (`services/analytics.py`)
- Batches for each `(facility, medicine)` pair are sorted by `expiry_date ASC`.
- Earlier-expiring batches consume the facility's daily consumption capacity first:
  - $\text{Available Window}_i = \max(0, \text{Days to Expiry}_i - \text{Days Consumed by Earlier Batches})$
  - $\text{Expected Consumed}_i = \min(\text{Qty}_i, \bar{D} \times \text{Available Window}_i)$
  - $\text{Potential Wastage}_i = \max(0, \text{Qty}_i - \text{Expected Consumed}_i)$

### C. Smart Redistribution (`services/redistribution.py`)
- **Donor Safety Floor:** $\lceil \bar{D} \times \max(\text{Safety Stock Days}, \text{Donor Buffer Days}) \rceil$. Donors never drop below this floor.
- **Transport Constraints:** Haversine distance $\le \text{Max Distance (km)}$, optional cold-chain facility check, minimum remaining shelf life $\ge \text{Min Expiry Buffer Days}$, and min/max transfer quantity bounds.
- **Human Governance:** Recommendations remain advisory until an authorized human logs `Approved` (and subsequently dispatches) or `Rejected`.

### D. Procurement Planning (`services/procurement.py`)
- $\text{Lead-Time Demand} = \lceil \bar{D} \times \text{Lead Time Days} \rceil$
- $\text{Safety Stock} = \lceil \bar{D} \times \text{Safety Stock Days} \rceil$
- $\text{Reorder Point} = \text{Lead-Time Demand} + \text{Safety Stock}$
- When $\text{Usable Stock} \le \text{Reorder Point}$:
  - $\text{Target Stock} = \lceil \bar{D} \times (\text{Target Coverage Days} + \text{Lead Time Days}) \rceil$
  - $\text{Suggested Order Qty} = \text{Target Stock} - \text{Usable Stock}$
  - $\text{Net Order Qty} = \max(0, \text{Suggested Order Qty} - \text{Inbound Recommended Transfers})$

---

## 6. Simulated Demo Data & Assumptions
- **Demo Data:** Automatically seeded on first startup (`medsupply.db`) with **4 healthcare facilities** (`DEPOT-01`, `HOSP-01`, `CLINIC-01`, `PHC-01`), **10 essential medicines**, multiple inventory batches spanning expired, 30-, 60-, 90-, and >90-day expiry horizons, **35 days** of historical consumption data, and varied supplier lead times (3–14 days).
- **No Real Patient Data:** Zero patient records or PHI are stored or processed.
- **Disclaimer:** All recommendations are operational decision support generated by transparent deterministic rules and require authorized human review before execution.

---

## 7. Setup, Run & Test Instructions

### Prerequisites
- Python 3.10+

### Installation
```bash
pip install -r requirements.txt
```

### Run the Application
```bash
python app.py
```
Then open **http://127.0.0.1:5000** in your browser. The SQLite database (`medsupply.db`) initializes and seeds simulated demo data automatically on first launch.

### Run Tests
Using Python's built-in `unittest` runner:
```bash
python -m unittest discover -s tests -v
```
Or with `pytest`:
```bash
pytest -v
```
