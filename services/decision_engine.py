"""Transparent, rule-based AI Decision Intelligence aggregator."""

from datetime import date
import sqlite3
from typing import Any, Dict, List, Optional

from services.analytics import (
    compute_expiry_intelligence,
    compute_stockout_predictions,
)
from services.procurement import generate_procurement_plan
from services.redistribution import generate_redistribution_recommendations


EXPLAINABLE_RULES = [
    {
        "domain": "Stockout Prediction",
        "rule_name": "Usable Stock & Lead-Time Coverage Check",
        "formula": "Days Remaining = Usable Stock (expiry > today) / 30-Day Avg Daily Consumption",
        "thresholds": "Critical: <= 7d or < Supplier Lead Time | High: <= max(14d, Safety Days) | Moderate: <= 21d",
        "transparency_note": "Deterministic calculation from SQLite batch records and 30-day consumption logs; no external AI API.",
    },
    {
        "domain": "Expiry & Wastage",
        "rule_name": "FEFO Batch Consumption Simulation",
        "formula": "Potential Wastage = Batch Qty - min(Batch Qty, Avg Daily Usage * Available FEFO Window)",
        "thresholds": "Buckets: Expired (<=0d), <=30d, 31-60d, 61-90d, Healthy (>90d)",
        "transparency_note": "Batches are ordered earliest-expiry-first per facility so earlier batches absorb consumption capacity first.",
    },
    {
        "domain": "Smart Redistribution",
        "rule_name": "Safety-Protected Surplus Matching",
        "formula": "Donor Surplus = Usable Stock - (Avg Daily * max(Safety Days, Donor Buffer Days))",
        "thresholds": "Respects Haversine max distance, cold-chain capability, min/max transfer qty, and min shelf life.",
        "transparency_note": "All recommended transfers require explicit human approval before inventory moves.",
    },
    {
        "domain": "Procurement Planning",
        "rule_name": "Reorder Point & Lead-Time Coverage Formula",
        "formula": "Order Qty = ceil(Avg Daily * (Target Days + Lead Time)) - Usable Stock",
        "thresholds": "Triggered when Usable Stock <= (Lead-Time Demand + Safety Stock)",
        "transparency_note": "Also computes net purchase quantity if internal redistribution transfers are approved.",
    },
]


def get_dashboard_overview(
    conn: sqlite3.Connection,
    ref_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Assemble KPI metrics, charts data, facility summaries, and top AI recommendations."""
    today = ref_date or date.today()
    predictions = compute_stockout_predictions(conn, ref_date=today)
    expiry_data = compute_expiry_intelligence(conn, ref_date=today)
    redist_data = generate_redistribution_recommendations(conn, ref_date=today)
    procurement_data = generate_procurement_plan(conn, ref_date=today)

    total_medicines = conn.execute("SELECT COUNT(*) AS cnt FROM medicines").fetchone()["cnt"]
    total_facilities = conn.execute("SELECT COUNT(*) AS cnt FROM facilities").fetchone()["cnt"]

    at_risk_pairs = [p for p in predictions if p["risk_level"] in ("Critical", "High")]
    at_risk_med_ids = {p["medicine_id"] for p in at_risk_pairs}
    expiring_soon_batches = [
        b for b in expiry_data["batches"] if 0 < b["days_to_expiry"] <= 90
    ]
    expiring_med_ids = {b["medicine_id"] for b in expiring_soon_batches}

    # Facility overview breakdown
    facilities = conn.execute("SELECT * FROM facilities ORDER BY id ASC").fetchall()
    facility_overview = []
    for f in facilities:
        fid = f["id"]
        f_preds = [p for p in predictions if p["facility_id"] == fid]
        f_expiring = [
            b for b in expiry_data["batches"]
            if b["facility_id"] == fid and 0 < b["days_to_expiry"] <= 90
        ]
        facility_overview.append(
            {
                "facility_id": fid,
                "name": f["name"],
                "code": f["code"],
                "facility_type": f["facility_type"],
                "city": f["city"],
                "cold_chain_capable": bool(f["cold_chain_capable"]),
                "total_usable_units": sum(p["usable_stock"] for p in f_preds),
                "inventory_value": round(
                    sum(p["usable_stock"] * p["unit_cost"] for p in f_preds), 2
                ),
                "critical_count": sum(1 for p in f_preds if p["risk_level"] == "Critical"),
                "high_risk_count": sum(1 for p in f_preds if p["risk_level"] == "High"),
                "surplus_count": sum(1 for p in f_preds if p["is_surplus"]),
                "expiring_batches_count": len(f_expiring),
            }
        )

    # Stockout forecast chart (top 10 lowest days_until_stockout pairs)
    forecast_items = [
        p for p in predictions if p["days_until_stockout"] is not None
    ][:10]

    # Top unified AI recommendations for dashboard panel
    top_recommendations = build_decision_feed(
        predictions=predictions,
        expiry_data=expiry_data,
        redist_data=redist_data,
        procurement_data=procurement_data,
    )[:8]

    return {
        "kpis": {
            "total_medicines": total_medicines,
            "facilities_monitored": total_facilities,
            "medicines_at_risk": len(at_risk_med_ids),
            "at_risk_facility_pairs": len(at_risk_pairs),
            "medicines_expiring_soon": len(expiring_med_ids),
            "expiring_batches_90d": len(expiring_soon_batches),
            "recommended_transfers": redist_data["summary"]["total_recommended"],
            "procurement_orders_needed": procurement_data["summary"]["total_items"],
            "potential_wastage_value": expiry_data["summary"]["total_wastage_value"],
        },
        "forecast_chart": [
            {
                "label": f"{p['medicine_name'].split(' ')[0]} ({p['facility_code']})",
                "full_label": f"{p['medicine_name']} @ {p['facility_name']}",
                "days_left": p["days_until_stockout"],
                "lead_time": p["supplier_lead_time_days"],
                "risk_level": p["risk_level"],
            }
            for p in forecast_items
        ],
        "facility_overview": facility_overview,
        "expiry_buckets": expiry_data["summary"]["bucket_counts"],
        "ai_recommendations": top_recommendations,
    }


def build_decision_feed(
    conn: Optional[sqlite3.Connection] = None,
    predictions: Optional[List[Dict[str, Any]]] = None,
    expiry_data: Optional[Dict[str, Any]] = None,
    redist_data: Optional[Dict[str, Any]] = None,
    procurement_data: Optional[Dict[str, Any]] = None,
    category_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Produce a unified, explainable AI decision feed across all 4 intelligence pillars."""
    if conn is not None:
        predictions = predictions or compute_stockout_predictions(conn)
        expiry_data = expiry_data or compute_expiry_intelligence(conn)
        redist_data = redist_data or generate_redistribution_recommendations(conn)
        procurement_data = procurement_data or generate_procurement_plan(conn)

    feed: List[Dict[str, Any]] = []

    for p in (predictions or []):
        if p["risk_level"] in ("Critical", "High"):
            feed.append(
                {
                    "domain": "Stockout Risk",
                    "severity": p["risk_level"],
                    "priority_rank": 1 if p["risk_level"] == "Critical" else 2,
                    "title": f"{p['medicine_name']} at {p['facility_name']} ({p['days_until_stockout']}d left)",
                    "action_hint": "Review redistribution or place urgent order",
                    "explanation": p["reasoning"],
                    "link": "/stockout",
                    "metrics": {
                        "Usable Stock": f"{p['usable_stock']:,} {p['unit']}",
                        "Daily Avg": f"{p['avg_daily_consumption']}/day",
                        "Lead Time": f"{p['supplier_lead_time_days']}d",
                    },
                }
            )

    for r in (redist_data or {}).get("recommendations", []):
        feed.append(
            {
                "domain": "Redistribution",
                "severity": "Actionable",
                "priority_rank": 1 if r["dest_risk_level"] == "Critical" else 2,
                "title": (
                    f"Transfer {r['recommended_qty']:,} {r['unit']} of {r['medicine_name']} "
                    f"({r['source_code']} -> {r['dest_code']})"
                ),
                "action_hint": "Requires human approval on Smart Redistribution page",
                "explanation": r["reason"],
                "link": "/redistribution",
                "metrics": {
                    "Quantity": f"{r['recommended_qty']:,} {r['unit']}",
                    "Distance": f"{r['distance_km']} km",
                    "Status": r["status"],
                },
            }
        )

    for b in (expiry_data or {}).get("batches", []):
        if b["days_to_expiry"] <= 60 and b["potential_wastage_units"] > 0:
            feed.append(
                {
                    "domain": "Expiry Risk",
                    "severity": "Critical" if b["days_to_expiry"] <= 30 else "High",
                    "priority_rank": 1 if b["days_to_expiry"] <= 30 else 3,
                    "title": (
                        f"Batch {b['batch_number']} ({b['medicine_name']}) at {b['facility_code']} "
                        f"expires in {b['days_to_expiry']}d"
                    ),
                    "action_hint": "Prioritize FEFO dispensing or transfer excess",
                    "explanation": b["reasoning"],
                    "link": "/expiry",
                    "metrics": {
                        "Batch Qty": f"{b['quantity']:,} {b['unit']}",
                        "Est. Wastage": f"{b['potential_wastage_units']:,} {b['unit']}",
                        "Wastage Value": f"${b['potential_wastage_value']:,.2f}",
                    },
                }
            )

    for pr in (procurement_data or {}).get("recommendations", []):
        feed.append(
            {
                "domain": "Procurement",
                "severity": pr["urgency"],
                "priority_rank": 2 if pr["urgency"] == "Immediate" else 3,
                "title": (
                    f"Order {pr['suggested_order_qty']:,} {pr['unit']} of {pr['medicine_name']} "
                    f"for {pr['facility_code']}"
                ),
                "action_hint": f"Supplier lead time {pr['supplier_lead_time_days']}d",
                "explanation": pr["reasoning"],
                "link": "/procurement",
                "metrics": {
                    "Order Qty": f"{pr['suggested_order_qty']:,} {pr['unit']}",
                    "Net After Transfer": f"{pr['net_order_qty']:,} {pr['unit']}",
                    "Est. Cost": f"${pr['estimated_cost']:,.2f}",
                },
            }
        )

    if category_filter and category_filter != "All":
        feed = [item for item in feed if item["domain"] == category_filter]

    feed.sort(key=lambda x: (x["priority_rank"], x["domain"]))
    return feed
