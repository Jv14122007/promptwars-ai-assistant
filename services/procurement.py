"""Procurement planning engine using lead time, consumption, and usable stock."""

from datetime import date
import math
import sqlite3
from typing import Any, Dict, List, Optional

from config import Config
from services.analytics import compute_stockout_predictions
from services.redistribution import generate_redistribution_recommendations


def generate_procurement_plan(
    conn: sqlite3.Connection,
    target_coverage_days: int = Config.DEFAULT_TARGET_COVERAGE_DAYS,
    facility_id: Optional[int] = None,
    ref_date: Optional[date] = None,
    predictions: Optional[List[Dict[str, Any]]] = None,
    redist_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Calculate suggested purchase quantities with transparent mathematical explanations."""
    target_days = max(7, min(180, int(target_coverage_days)))
    today = ref_date or date.today()

    if predictions is None:
        if facility_id is None:
            predictions = compute_stockout_predictions(conn, ref_date=today)
            if redist_data is None:
                redist_data = generate_redistribution_recommendations(
                    conn, ref_date=today, predictions=predictions
                )
        else:
            if redist_data is None:
                all_predictions = compute_stockout_predictions(conn, ref_date=today)
                redist_data = generate_redistribution_recommendations(
                    conn, ref_date=today, predictions=all_predictions
                )
                predictions = [p for p in all_predictions if p["facility_id"] == facility_id]
            else:
                predictions = compute_stockout_predictions(
                    conn, facility_id=facility_id, ref_date=today
                )
    elif redist_data is None:
        if facility_id is None:
            redist_data = generate_redistribution_recommendations(
                conn, ref_date=today, predictions=predictions
            )
        else:
            redist_data = generate_redistribution_recommendations(conn, ref_date=today)

    redist = redist_data

    # Map inbound recommended transfers per (dest_facility_id, medicine_id)
    inbound_map: Dict[tuple, int] = {}
    for rec in redist["recommendations"]:
        if rec["status"] == "Pending Human Approval":
            key = (rec["dest_facility_id"], rec["medicine_id"])
            inbound_map[key] = inbound_map.get(key, 0) + rec["recommended_qty"]

    recommendations: List[Dict[str, Any]] = []
    total_estimated_spend = 0.0
    net_estimated_spend = 0.0

    for p in predictions:
        avg_daily = p["avg_daily_consumption"]
        if avg_daily <= 0:
            continue

        lead_time = p["supplier_lead_time_days"]
        safety_days = p["safety_stock_days"]
        usable_stock = p["usable_stock"]

        lead_time_demand = int(math.ceil(avg_daily * lead_time))
        safety_stock = int(math.ceil(avg_daily * safety_days))
        reorder_point = lead_time_demand + safety_stock
        target_stock = int(math.ceil(avg_daily * (target_days + lead_time)))

        # Trigger procurement if usable stock is at or below reorder point
        if usable_stock > reorder_point:
            continue

        suggested_qty = max(1, target_stock - usable_stock)
        inbound_qty = inbound_map.get((p["facility_id"], p["medicine_id"]), 0)
        net_order_qty = max(0, suggested_qty - inbound_qty)

        est_cost = round(suggested_qty * p["unit_cost"], 2)
        net_cost = round(net_order_qty * p["unit_cost"], 2)
        total_estimated_spend = round(total_estimated_spend + est_cost, 2)
        net_estimated_spend = round(net_estimated_spend + net_cost, 2)

        days_left = p["days_until_stockout"] or 0.0
        if days_left < lead_time or usable_stock == 0:
            urgency = "Immediate"
        elif days_left <= safety_days:
            urgency = "Urgent"
        else:
            urgency = "Planned"

        inbound_note = (
            f" Note: {inbound_qty:,} {p['unit']} are recommended via internal redistribution; "
            f"if approved, net external purchase drops to {net_order_qty:,} {p['unit']} (${net_cost:,.2f})."
            if inbound_qty > 0
            else " No sufficient internal surplus is available for transfer, so external procurement is required."
        )

        reasoning = (
            f"Reorder triggered because usable stock ({usable_stock:,} {p['unit']}, {days_left}d) "
            f"is at/below reorder point ({reorder_point:,} {p['unit']} = {lead_time}d lead-time demand "
            f"[{lead_time_demand:,}] + {safety_days}d safety stock [{safety_stock:,}]). "
            f"To achieve {target_days}d post-delivery coverage plus {lead_time}d supplier lead time "
            f"(target {target_stock:,} {p['unit']} at {avg_daily}/day), purchase {suggested_qty:,} {p['unit']} "
            f"(est. ${est_cost:,.2f}).{inbound_note}"
        )

        recommendations.append(
            {
                "facility_id": p["facility_id"],
                "facility_name": p["facility_name"],
                "facility_code": p["facility_code"],
                "medicine_id": p["medicine_id"],
                "medicine_name": p["medicine_name"],
                "sku": p["sku"],
                "unit": p["unit"],
                "unit_cost": p["unit_cost"],
                "criticality": p["criticality"],
                "usable_stock": usable_stock,
                "avg_daily_consumption": avg_daily,
                "days_until_stockout": days_left,
                "supplier_lead_time_days": lead_time,
                "safety_stock_days": safety_days,
                "lead_time_demand": lead_time_demand,
                "safety_stock_units": safety_stock,
                "reorder_point": reorder_point,
                "target_stock": target_stock,
                "suggested_order_qty": suggested_qty,
                "inbound_transfer_qty": inbound_qty,
                "net_order_qty": net_order_qty,
                "estimated_cost": est_cost,
                "net_estimated_cost": net_cost,
                "urgency": urgency,
                "reasoning": reasoning,
            }
        )

    urgency_order = {"Immediate": 0, "Urgent": 1, "Planned": 2}
    recommendations.sort(
        key=lambda x: (urgency_order.get(x["urgency"], 3), x["days_until_stockout"])
    )

    return {
        "target_coverage_days": target_days,
        "recommendations": recommendations,
        "summary": {
            "total_items": len(recommendations),
            "immediate_count": sum(1 for r in recommendations if r["urgency"] == "Immediate"),
            "urgent_count": sum(1 for r in recommendations if r["urgency"] == "Urgent"),
            "planned_count": sum(1 for r in recommendations if r["urgency"] == "Planned"),
            "total_estimated_spend": total_estimated_spend,
            "net_estimated_spend": net_estimated_spend,
            "potential_savings_from_redistribution": round(
                total_estimated_spend - net_estimated_spend, 2
            ),
        },
    }
