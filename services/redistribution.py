"""Smart redistribution engine with configurable transport constraints and human approval."""

from datetime import date, datetime
import math
import sqlite3
from typing import Any, Dict, List, Optional

from config import Config
from services.analytics import (
    compute_expiry_intelligence,
    compute_stockout_predictions,
    haversine_km,
)


def parse_constraints(raw: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Normalize and validate configurable transport & safety constraints."""
    raw = raw or {}

    def _float(key: str, default: float, min_val: float, max_val: float) -> float:
        try:
            val = float(raw.get(key, default))
        except (TypeError, ValueError):
            val = default
        return max(min_val, min(max_val, val))

    def _int(key: str, default: int, min_val: int, max_val: int) -> int:
        try:
            val = int(raw.get(key, default))
        except (TypeError, ValueError):
            val = default
        return max(min_val, min(max_val, val))

    cold_raw = raw.get("respect_cold_chain", Config.DEFAULT_RESPECT_COLD_CHAIN)
    if isinstance(cold_raw, str):
        respect_cold = cold_raw.lower() in ("1", "true", "yes", "on")
    else:
        respect_cold = bool(cold_raw)

    return {
        "max_distance_km": _float("max_distance_km", Config.DEFAULT_MAX_DISTANCE_KM, 5.0, 2000.0),
        "min_transfer_qty": _int("min_transfer_qty", Config.DEFAULT_MIN_TRANSFER_QTY, 1, 500),
        "max_transfer_qty": _int("max_transfer_qty", Config.DEFAULT_MAX_TRANSFER_QTY, 10, 50000),
        "min_expiry_buffer_days": _int(
            "min_expiry_buffer_days", Config.DEFAULT_MIN_EXPIRY_BUFFER_DAYS, 1, 365
        ),
        "donor_buffer_days": _int(
            "donor_buffer_days", Config.DEFAULT_DONOR_TARGET_BUFFER_DAYS, 7, 90
        ),
        "respect_cold_chain": respect_cold,
    }


def generate_redistribution_recommendations(
    conn: sqlite3.Connection,
    constraints: Optional[Dict[str, Any]] = None,
    ref_date: Optional[date] = None,
    predictions: Optional[List[Dict[str, Any]]] = None,
    expiry_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Match surplus facilities with shortage facilities respecting all constraints.

    Recommendations are NEVER auto-executed; they are returned for human review.
    """
    cfg = parse_constraints(constraints)
    today = ref_date or date.today()
    today_iso = today.isoformat()

    if predictions is None:
        predictions = compute_stockout_predictions(conn, ref_date=today)
    if expiry_data is None:
        expiry_data = compute_expiry_intelligence(
            conn, ref_date=today, include_reasoning=False
        )

    # Facility coordinate lookup
    fac_rows = conn.execute(
        "SELECT id, name, code, latitude, longitude, cold_chain_capable FROM facilities"
    ).fetchall()
    fac_map = {r["id"]: dict(r) for r in fac_rows}

    # Existing active or recently rejected decisions to annotate / avoid duplicate noise
    decision_rows = conn.execute(
        """
        SELECT td.*, m.name AS medicine_name, m.unit,
               sf.name AS source_facility_name, sf.code AS source_code,
               df.name AS dest_facility_name, df.code AS dest_code
        FROM transfer_decisions td
        JOIN medicines m ON m.id = td.medicine_id
        JOIN facilities sf ON sf.id = td.source_facility_id
        JOIN facilities df ON df.id = td.dest_facility_id
        ORDER BY td.id DESC
        """
    ).fetchall()
    decision_history = [dict(r) for r in decision_rows]
    reviewed_pairs = {
        (r["medicine_id"], r["source_facility_id"], r["dest_facility_id"])
        for r in decision_rows
        if r["status"] in ("Approved", "Rejected")
    }

    # Map valid donor batches sorted FEFO (copy only mutable/needed fields)
    batches_by_pair: Dict[tuple, List[Dict[str, Any]]] = {}
    for b in expiry_data["batches"]:
        if b["days_to_expiry"] >= cfg["min_expiry_buffer_days"] and b["quantity"] > 0:
            key = (b["facility_id"], b["medicine_id"])
            batches_by_pair.setdefault(key, []).append(
                {
                    "batch_id": b["batch_id"],
                    "batch_number": b["batch_number"],
                    "expiry_date": b["expiry_date"],
                    "days_to_expiry": b["days_to_expiry"],
                    "quantity": b["quantity"],
                    "potential_wastage_units": b["potential_wastage_units"],
                }
            )

    # Group predictions by medicine_id
    by_med: Dict[int, List[Dict[str, Any]]] = {}
    for p in predictions:
        by_med.setdefault(p["medicine_id"], []).append(p)

    recommendations: List[Dict[str, Any]] = []
    skipped_constraints: List[Dict[str, Any]] = []

    for mid, med_records in by_med.items():
        # Identify recipients in shortage (Critical or High, or days_left < max(lead_time, safety_days))
        recipients = []
        donors = []

        for rec in med_records:
            avg_daily = rec["avg_daily_consumption"]
            days_left = rec["days_until_stockout"]
            target_days = max(rec["safety_stock_days"], rec["supplier_lead_time_days"], 14)

            if avg_daily > 0 and days_left is not None and (
                rec["risk_level"] in ("Critical", "High") or days_left < rec["supplier_lead_time_days"]
            ):
                deficit = max(0, int(math.ceil(avg_daily * target_days - rec["usable_stock"])))
                if deficit >= cfg["min_transfer_qty"]:
                    recipients.append({"rec": rec, "remaining_need": deficit})
            elif rec["usable_stock"] > 0:
                donor_floor_days = max(rec["safety_stock_days"], cfg["donor_buffer_days"])
                donor_safety_units = int(math.ceil(avg_daily * donor_floor_days))
                excess = rec["usable_stock"] - donor_safety_units
                if excess >= cfg["min_transfer_qty"]:
                    donors.append(
                        {
                            "rec": rec,
                            "safety_floor": donor_safety_units,
                            "available_surplus": excess,
                        }
                    )

        # Prioritize most urgent recipients first
        recipients.sort(
            key=lambda x: (
                x["rec"]["days_until_stockout"]
                if x["rec"]["days_until_stockout"] is not None
                else 999
            )
        )
        # Prioritize donors with largest excess
        donors.sort(key=lambda x: x["available_surplus"], reverse=True)

        for r_item in recipients:
            dest = r_item["rec"]
            dest_fac = fac_map[dest["facility_id"]]

            for d_item in donors:
                if r_item["remaining_need"] < cfg["min_transfer_qty"]:
                    break
                if d_item["available_surplus"] < cfg["min_transfer_qty"]:
                    continue

                src = d_item["rec"]
                if src["facility_id"] == dest["facility_id"]:
                    continue

                src_fac = fac_map[src["facility_id"]]
                dist_km = haversine_km(
                    src_fac["latitude"],
                    src_fac["longitude"],
                    dest_fac["latitude"],
                    dest_fac["longitude"],
                )

                # Check transport constraints
                if dist_km > cfg["max_distance_km"]:
                    skipped_constraints.append(
                        {
                            "medicine_name": dest["medicine_name"],
                            "source": src["facility_code"],
                            "destination": dest["facility_code"],
                            "constraint": f"Distance {dist_km} km exceeds max {cfg['max_distance_km']} km",
                        }
                    )
                    continue

                if (
                    cfg["respect_cold_chain"]
                    and dest["requires_cold_chain"]
                    and not dest_fac["cold_chain_capable"]
                ):
                    skipped_constraints.append(
                        {
                            "medicine_name": dest["medicine_name"],
                            "source": src["facility_code"],
                            "destination": dest["facility_code"],
                            "constraint": "Destination lacks cold-chain storage capability",
                        }
                    )
                    continue

                # Select FEFO donor batch(es)
                donor_batches = batches_by_pair.get((src["facility_id"], mid), [])
                if not donor_batches:
                    continue

                # Prefer soonest-to-expire valid batch that recipient can use before expiry
                selected_batch = None
                for b in donor_batches:
                    if b["quantity"] <= 0:
                        continue
                    # Ensure batch won't expire before recipient consumes it
                    max_consumable_at_dest = int(
                        math.floor(dest["avg_daily_consumption"] * b["days_to_expiry"])
                    )
                    if max_consumable_at_dest >= cfg["min_transfer_qty"]:
                        selected_batch = b
                        break

                if not selected_batch:
                    continue

                transfer_qty = min(
                    r_item["remaining_need"],
                    d_item["available_surplus"],
                    selected_batch["quantity"],
                    cfg["max_transfer_qty"],
                )

                if transfer_qty < cfg["min_transfer_qty"]:
                    continue

                # Update remaining pools for greedy multi-match allocation
                r_item["remaining_need"] -= transfer_qty
                d_item["available_surplus"] -= transfer_qty
                selected_batch["quantity"] -= transfer_qty

                new_dest_days = round(
                    (dest["usable_stock"] + transfer_qty) / dest["avg_daily_consumption"], 1
                )
                donor_after_stock = src["usable_stock"] - transfer_qty
                donor_after_days = (
                    round(donor_after_stock / src["avg_daily_consumption"], 1)
                    if src["avg_daily_consumption"] > 0
                    else None
                )

                pair_key = (mid, src["facility_id"], dest["facility_id"])
                already_reviewed = pair_key in reviewed_pairs

                wastage_saved = min(
                    transfer_qty, selected_batch.get("potential_wastage_units", 0)
                )
                wastage_note = (
                    f" Also rescues {wastage_saved:,} {dest['unit']} from potential expiry wastage."
                    if wastage_saved > 0
                    else ""
                )

                reason = (
                    f"{dest['facility_name']} has {dest['usable_stock']:,} {dest['unit']} "
                    f"({dest['days_until_stockout']}d supply, {dest['risk_level']} risk). "
                    f"{src['facility_name']} holds {src['usable_stock']:,} {dest['unit']} "
                    f"(safety floor: {d_item['safety_floor']:,} {dest['unit']}). "
                    f"Transferring {transfer_qty:,} {dest['unit']} from batch {selected_batch['batch_number']} "
                    f"(exp {selected_batch['expiry_date']}, {dist_km} km route) extends destination "
                    f"coverage to ~{new_dest_days}d while keeping donor at "
                    f"{donor_after_days if donor_after_days is not None else 'healthy'}d.{wastage_note}"
                )

                recommendations.append(
                    {
                        "medicine_id": mid,
                        "medicine_name": dest["medicine_name"],
                        "sku": dest["sku"],
                        "unit": dest["unit"],
                        "requires_cold_chain": dest["requires_cold_chain"],
                        "source_facility_id": src["facility_id"],
                        "source_facility_name": src["facility_name"],
                        "source_code": src["facility_code"],
                        "source_usable_stock": src["usable_stock"],
                        "source_safety_floor": d_item["safety_floor"],
                        "source_days_after": donor_after_days,
                        "dest_facility_id": dest["facility_id"],
                        "dest_facility_name": dest["facility_name"],
                        "dest_code": dest["facility_code"],
                        "dest_usable_stock": dest["usable_stock"],
                        "dest_days_before": dest["days_until_stockout"],
                        "dest_days_after": new_dest_days,
                        "dest_risk_level": dest["risk_level"],
                        "batch_id": selected_batch["batch_id"],
                        "batch_number": selected_batch["batch_number"],
                        "batch_expiry": selected_batch["expiry_date"],
                        "days_to_expiry": selected_batch["days_to_expiry"],
                        "recommended_qty": transfer_qty,
                        "distance_km": dist_km,
                        "estimated_value": round(transfer_qty * dest["unit_cost"], 2),
                        "wastage_rescued_units": wastage_saved,
                        "status": "Already Reviewed" if already_reviewed else "Pending Human Approval",
                        "requires_human_approval": True,
                        "reason": reason,
                    }
                )

    return {
        "constraints": cfg,
        "recommendations": recommendations,
        "skipped_by_constraints": skipped_constraints,
        "decision_history": decision_history,
        "summary": {
            "total_recommended": len(recommendations),
            "pending_review_count": sum(
                1 for r in recommendations if r["status"] == "Pending Human Approval"
            ),
            "total_units_recommended": sum(r["recommended_qty"] for r in recommendations),
            "total_wastage_rescued": sum(r["wastage_rescued_units"] for r in recommendations),
            "approved_count": sum(1 for d in decision_history if d["status"] == "Approved"),
            "executed_count": sum(1 for d in decision_history if d["status"] == "Executed"),
            "rejected_count": sum(1 for d in decision_history if d["status"] == "Rejected"),
        },
        "generated_on": today_iso,
    }


def record_transfer_decision(
    conn: sqlite3.Connection,
    medicine_id: int,
    source_facility_id: int,
    dest_facility_id: int,
    batch_id: Optional[int],
    quantity: int,
    status: str,
    reason: str,
    decided_by: str,
    reviewer_note: str = "",
) -> int:
    """Record a human approval or rejection for a recommended transfer."""
    if status not in ("Approved", "Rejected"):
        raise ValueError("Human decision status must be 'Approved' or 'Rejected'.")
    if quantity <= 0:
        raise ValueError("Transfer quantity must be positive.")
    if source_facility_id == dest_facility_id:
        raise ValueError("Source and destination facilities must be different.")

    now_str = datetime.now().isoformat(timespec="seconds")
    cur = conn.execute(
        """
        INSERT INTO transfer_decisions
            (medicine_id, source_facility_id, dest_facility_id, batch_id,
             quantity, status, reason, reviewer_note, decided_by, created_at, decided_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            medicine_id,
            source_facility_id,
            dest_facility_id,
            batch_id,
            quantity,
            status,
            reason,
            reviewer_note,
            decided_by,
            now_str,
            now_str,
        ),
    )
    conn.commit()
    return cur.lastrowid


def execute_approved_transfer(
    conn: sqlite3.Connection,
    decision_id: int,
    executed_by: str,
) -> Dict[str, Any]:
    """Execute an approved transfer atomically, preventing duplicate dispatch."""

    try:
        # Acquire the write lock before checking approval status.
        conn.execute("BEGIN IMMEDIATE")

        decision = conn.execute(
            "SELECT * FROM transfer_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()

        if not decision:
            raise ValueError("Transfer decision record not found.")

        if decision["status"] != "Approved":
            raise ValueError(
                f"Only 'Approved' transfers can be dispatched "
                f"(current status: {decision['status']})."
            )

        qty_to_move = decision["quantity"]
        batch_id = decision["batch_id"]
        now_str = datetime.now().isoformat(timespec="seconds")
        today_iso = date.today().isoformat()

        # Locate the source batch.
        if batch_id:
            src_batch = conn.execute(
                """
                SELECT * FROM inventory_batches
                WHERE id = ? AND facility_id = ? AND medicine_id = ?
                """,
                (
                    batch_id,
                    decision["source_facility_id"],
                    decision["medicine_id"],
                ),
            ).fetchone()
        else:
            src_batch = conn.execute(
                """
                SELECT * FROM inventory_batches
                WHERE facility_id = ?
                  AND medicine_id = ?
                  AND quantity >= ?
                  AND expiry_date > ?
                ORDER BY expiry_date ASC
                LIMIT 1
                """,
                (
                    decision["source_facility_id"],
                    decision["medicine_id"],
                    qty_to_move,
                    today_iso,
                ),
            ).fetchone()

        if not src_batch or src_batch["quantity"] < qty_to_move:
            raise ValueError(
                "Insufficient stock remaining in source batch to dispatch transfer."
            )

        # Deduct stock only if sufficient quantity still exists.
        update_stock = conn.execute(
            """
            UPDATE inventory_batches
            SET quantity = quantity - ?
            WHERE id = ? AND quantity >= ?
            """,
            (qty_to_move, src_batch["id"], qty_to_move),
        )

        if update_stock.rowcount != 1:
            raise ValueError("Source stock changed. Please review the transfer again.")

        transfer_batch_num = f"{src_batch['batch_number']}-TR"

        # Create the destination batch.
        conn.execute(
            """
            INSERT INTO inventory_batches
                (facility_id, medicine_id, batch_number, quantity,
                 expiry_date, received_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision["dest_facility_id"],
                decision["medicine_id"],
                transfer_batch_num,
                qty_to_move,
                src_batch["expiry_date"],
                today_iso,
                now_str,
            ),
        )

        note_suffix = f" [Dispatched by {executed_by} on {today_iso}]"

        # Change status only if it is still Approved.
        update_decision = conn.execute(
            """
            UPDATE transfer_decisions
            SET status = 'Executed',
                reviewer_note = COALESCE(reviewer_note, '') || ?,
                decided_at = ?
            WHERE id = ? AND status = 'Approved'
            """,
            (note_suffix, now_str, decision_id),
        )

        if update_decision.rowcount != 1:
            raise ValueError("Transfer has already been processed.")

        conn.commit()

        return {
            "decision_id": decision_id,
            "status": "Executed",
            "transferred_qty": qty_to_move,
            "new_batch_number": transfer_batch_num,
        }

    except Exception:
        conn.rollback()
        raise