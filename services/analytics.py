"""Predictive stockout analytics and FEFO expiry/wastage intelligence."""

from datetime import date, timedelta
import math
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from config import Config


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in kilometers between two coordinates."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return round(2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a)), 1)


def _get_ref_date(ref_date: Optional[date] = None) -> date:
    return ref_date or date.today()


def get_consumption_stats(
    conn: sqlite3.Connection,
    facility_id: int,
    medicine_id: int,
    lookback_days: int = Config.CONSUMPTION_LOOKBACK_DAYS,
    ref_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Compute historical daily consumption stats for a facility-medicine pair."""
    today = _get_ref_date(ref_date)
    start_date = (today - timedelta(days=lookback_days)).isoformat()
    end_date = today.isoformat()

    rows = conn.execute(
        """
        SELECT consumption_date, quantity_used
        FROM consumption_history
        WHERE facility_id = ? AND medicine_id = ?
          AND consumption_date >= ? AND consumption_date <= ?
        ORDER BY consumption_date ASC
        """,
        (facility_id, medicine_id, start_date, end_date),
    ).fetchall()

    if not rows:
        return {
            "avg_daily_consumption": 0.0,
            "recent_7d_avg": 0.0,
            "prior_avg": 0.0,
            "trend_pct": 0.0,
            "total_30d_used": 0,
            "days_observed": 0,
            "series": [],
        }

    total_used = sum(r["quantity_used"] for r in rows)
    days_observed = len(rows)
    avg_daily = round(total_used / days_observed, 2)

    recent_cutoff = (today - timedelta(days=7)).isoformat()
    recent_rows = [r for r in rows if r["consumption_date"] > recent_cutoff]
    prior_rows = [r for r in rows if r["consumption_date"] <= recent_cutoff]

    recent_avg = (
        round(sum(r["quantity_used"] for r in recent_rows) / len(recent_rows), 2)
        if recent_rows
        else avg_daily
    )
    prior_avg = (
        round(sum(r["quantity_used"] for r in prior_rows) / len(prior_rows), 2)
        if prior_rows
        else avg_daily
    )

    trend_pct = (
        round(((recent_avg - prior_avg) / prior_avg) * 100.0, 1)
        if prior_avg > 0
        else 0.0
    )

    return {
        "avg_daily_consumption": avg_daily,
        "recent_7d_avg": recent_avg,
        "prior_avg": prior_avg,
        "trend_pct": trend_pct,
        "total_30d_used": total_used,
        "days_observed": days_observed,
        "series": [
            {"date": r["consumption_date"], "quantity": r["quantity_used"]} for r in rows
        ],
    }


_EMPTY_CONSUMPTION_STATS: Dict[str, Any] = {
    "avg_daily_consumption": 0.0,
    "recent_7d_avg": 0.0,
    "prior_avg": 0.0,
    "trend_pct": 0.0,
    "total_30d_used": 0,
    "days_observed": 0,
}


def _load_bulk_consumption_stats(
    conn: sqlite3.Connection,
    facility_id: Optional[int] = None,
    medicine_id: Optional[int] = None,
    lookback_days: int = Config.CONSUMPTION_LOOKBACK_DAYS,
    ref_date: Optional[date] = None,
) -> Dict[Tuple[int, int], Dict[str, Any]]:
    """Aggregate historical consumption stats in a single SQL query without daily series."""
    today = _get_ref_date(ref_date)
    start_date = (today - timedelta(days=lookback_days)).isoformat()
    end_date = today.isoformat()
    recent_cutoff = (today - timedelta(days=7)).isoformat()

    filters = ["consumption_date >= ?", "consumption_date <= ?"]
    params: List[Any] = [
        recent_cutoff,
        recent_cutoff,
        recent_cutoff,
        recent_cutoff,
        start_date,
        end_date,
    ]
    if facility_id is not None:
        filters.append("facility_id = ?")
        params.append(facility_id)
    if medicine_id is not None:
        filters.append("medicine_id = ?")
        params.append(medicine_id)

    rows = conn.execute(
        f"""
        SELECT
            facility_id,
            medicine_id,
            SUM(quantity_used) AS total_used,
            COUNT(*) AS days_observed,
            SUM(CASE WHEN consumption_date > ? THEN quantity_used ELSE 0 END) AS recent_sum,
            SUM(CASE WHEN consumption_date > ? THEN 1 ELSE 0 END) AS recent_count,
            SUM(CASE WHEN consumption_date <= ? THEN quantity_used ELSE 0 END) AS prior_sum,
            SUM(CASE WHEN consumption_date <= ? THEN 1 ELSE 0 END) AS prior_count
        FROM consumption_history
        WHERE {' AND '.join(filters)}
        GROUP BY facility_id, medicine_id
        """,
        params,
    ).fetchall()

    stats_by_pair: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for r in rows:
        days_observed = r["days_observed"]
        if days_observed <= 0:
            continue
        total_used = r["total_used"]
        avg_daily = round(total_used / days_observed, 2)

        recent_count = r["recent_count"]
        prior_count = r["prior_count"]
        recent_avg = (
            round(r["recent_sum"] / recent_count, 2)
            if recent_count > 0
            else avg_daily
        )
        prior_avg = (
            round(r["prior_sum"] / prior_count, 2)
            if prior_count > 0
            else avg_daily
        )
        trend_pct = (
            round(((recent_avg - prior_avg) / prior_avg) * 100.0, 1)
            if prior_avg > 0
            else 0.0
        )

        stats_by_pair[(r["facility_id"], r["medicine_id"])] = {
            "avg_daily_consumption": avg_daily,
            "recent_7d_avg": recent_avg,
            "prior_avg": prior_avg,
            "trend_pct": trend_pct,
            "total_30d_used": total_used,
            "days_observed": days_observed,
        }

    return stats_by_pair


def _load_bulk_batch_totals(
    conn: sqlite3.Connection,
    today_iso: str,
    facility_id: Optional[int] = None,
    medicine_id: Optional[int] = None,
) -> Dict[Tuple[int, int], Dict[str, int]]:
    """Aggregate usable stock, expired stock, and valid batch count in one SQL query."""
    filters = ["quantity > 0"]
    params: List[Any] = [today_iso, today_iso, today_iso]
    if facility_id is not None:
        filters.append("facility_id = ?")
        params.append(facility_id)
    if medicine_id is not None:
        filters.append("medicine_id = ?")
        params.append(medicine_id)

    rows = conn.execute(
        f"""
        SELECT
            facility_id,
            medicine_id,
            SUM(CASE WHEN expiry_date > ? THEN quantity ELSE 0 END) AS usable_stock,
            SUM(CASE WHEN expiry_date <= ? THEN quantity ELSE 0 END) AS expired_stock,
            SUM(CASE WHEN expiry_date > ? THEN 1 ELSE 0 END) AS valid_batch_count
        FROM inventory_batches
        WHERE {' AND '.join(filters)}
        GROUP BY facility_id, medicine_id
        """,
        params,
    ).fetchall()

    return {
        (r["facility_id"], r["medicine_id"]): {
            "usable_stock": r["usable_stock"] or 0,
            "expired_stock": r["expired_stock"] or 0,
            "valid_batch_count": r["valid_batch_count"] or 0,
        }
        for r in rows
    }


def _load_active_pairs(
    conn: sqlite3.Connection,
    facility_id: Optional[int] = None,
    medicine_id: Optional[int] = None,
) -> List[sqlite3.Row]:
    """Return distinct (facility, medicine) pairs that have inventory or consumption."""
    filters = []
    params: List[Any] = []
    if facility_id is not None:
        filters.append("p.facility_id = ?")
        params.append(facility_id)
    if medicine_id is not None:
        filters.append("p.medicine_id = ?")
        params.append(medicine_id)

    where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""

    query = f"""
        WITH pairs AS (
            SELECT facility_id, medicine_id FROM inventory_batches
            UNION
            SELECT facility_id, medicine_id FROM consumption_history
        )
        SELECT
            f.id AS facility_id,
            f.name AS facility_name,
            f.code AS facility_code,
            f.facility_type,
            f.city,
            f.latitude,
            f.longitude,
            f.cold_chain_capable,
            m.id AS medicine_id,
            m.name AS medicine_name,
            m.sku,
            m.category,
            m.unit,
            m.unit_cost,
            m.supplier_lead_time_days,
            m.safety_stock_days,
            m.requires_cold_chain,
            m.criticality
        FROM pairs p
        JOIN facilities f ON f.id = p.facility_id
        JOIN medicines m ON m.id = p.medicine_id
        {where_clause}
        ORDER BY f.name ASC, m.name ASC
    """
    return conn.execute(query, params).fetchall()


def compute_stockout_predictions(
    conn: sqlite3.Connection,
    facility_id: Optional[int] = None,
    medicine_id: Optional[int] = None,
    ref_date: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """Predict days until stockout and risk levels with full transparent reasoning."""
    today = _get_ref_date(ref_date)
    today_iso = today.isoformat()
    pairs = _load_active_pairs(conn, facility_id=facility_id, medicine_id=medicine_id)
    batch_totals_map = _load_bulk_batch_totals(
        conn, today_iso, facility_id=facility_id, medicine_id=medicine_id
    )
    stats_map = _load_bulk_consumption_stats(
        conn, facility_id=facility_id, medicine_id=medicine_id, ref_date=today
    )

    results: List[Dict[str, Any]] = []
    for pair in pairs:
        fid = pair["facility_id"]
        mid = pair["medicine_id"]

        batch_totals = batch_totals_map.get((fid, mid))
        usable_stock = batch_totals["usable_stock"] if batch_totals else 0
        expired_stock = batch_totals["expired_stock"] if batch_totals else 0
        valid_batch_count = batch_totals["valid_batch_count"] if batch_totals else 0
        total_stock = usable_stock + expired_stock

        stats = stats_map.get((fid, mid), _EMPTY_CONSUMPTION_STATS)
        avg_daily = stats["avg_daily_consumption"]
        lead_time = pair["supplier_lead_time_days"]
        safety_days = pair["safety_stock_days"]

        if avg_daily > 0:
            days_left = round(usable_stock / avg_daily, 1)
            safety_stock_units = int(round(avg_daily * safety_days))
        else:
            days_left = None
            safety_stock_units = 0

        # Risk classification logic
        if avg_daily <= 0:
            risk_level = "Healthy" if usable_stock > 0 else "No Demand"
            risk_score = 10
        elif usable_stock == 0 or days_left <= Config.CRITICAL_DAYS_THRESHOLD or days_left < lead_time:
            risk_level = "Critical"
            risk_score = 95 if usable_stock == 0 else max(75, int(100 - days_left * 2))
        elif days_left <= max(Config.HIGH_RISK_DAYS_THRESHOLD, safety_days):
            risk_level = "High"
            risk_score = max(55, int(80 - days_left))
        elif days_left <= Config.MODERATE_RISK_DAYS_THRESHOLD:
            risk_level = "Moderate"
            risk_score = 40
        else:
            risk_level = "Healthy"
            risk_score = 15

        is_surplus = (
            avg_daily > 0
            and days_left is not None
            and days_left > (safety_days + 14)
        )

        # Build clear, human-readable reasoning
        if avg_daily <= 0:
            reasoning = (
                f"No consumption recorded over the last {Config.CONSUMPTION_LOOKBACK_DAYS} days. "
                f"Usable stock stands at {usable_stock:,} {pair['unit']}."
            )
        else:
            stockout_date = (today + timedelta(days=int(math.floor(days_left)))).isoformat()
            trend_desc = (
                f"Recent 7-day demand ({stats['recent_7d_avg']}/day) is "
                f"{abs(stats['trend_pct'])}% {'higher' if stats['trend_pct'] > 0 else 'lower'} than prior days."
                if abs(stats["trend_pct"]) >= 3.0
                else "Demand has remained stable over the past 30 days."
            )
            expired_note = (
                f" Excluded {expired_stock:,} expired {pair['unit']} from usable stock."
                if expired_stock > 0
                else ""
            )
            lead_note = (
                f" Remaining coverage ({days_left}d) is BELOW supplier lead time ({lead_time}d), "
                f"so a new supplier order alone will not arrive before stockout (~{stockout_date})."
                if days_left < lead_time
                else f" Coverage ({days_left}d) vs supplier lead time ({lead_time}d) and safety target ({safety_days}d)."
            )
            reasoning = (
                f"Usable stock is {usable_stock:,} {pair['unit']} across "
                f"{valid_batch_count} valid batch(es).{expired_note} "
                f"At a {stats['days_observed']}-day average consumption of {avg_daily} {pair['unit']}/day, "
                f"stock will deplete in ~{days_left} days ({stockout_date}). "
                f"{lead_note} {trend_desc}"
            )

        results.append(
            {
                "facility_id": fid,
                "facility_name": pair["facility_name"],
                "facility_code": pair["facility_code"],
                "facility_type": pair["facility_type"],
                "cold_chain_capable": bool(pair["cold_chain_capable"]),
                "medicine_id": mid,
                "medicine_name": pair["medicine_name"],
                "sku": pair["sku"],
                "category": pair["category"],
                "unit": pair["unit"],
                "unit_cost": pair["unit_cost"],
                "requires_cold_chain": bool(pair["requires_cold_chain"]),
                "criticality": pair["criticality"],
                "supplier_lead_time_days": lead_time,
                "safety_stock_days": safety_days,
                "safety_stock_units": safety_stock_units,
                "usable_stock": usable_stock,
                "expired_stock": expired_stock,
                "total_stock": total_stock,
                "avg_daily_consumption": avg_daily,
                "recent_7d_avg": stats["recent_7d_avg"],
                "trend_pct": stats["trend_pct"],
                "days_until_stockout": days_left,
                "risk_level": risk_level,
                "risk_score": risk_score,
                "is_surplus": is_surplus,
                "reasoning": reasoning,
            }
        )

    # Sort highest risk first
    risk_order = {"Critical": 0, "High": 1, "Moderate": 2, "Healthy": 3, "No Demand": 4}
    results.sort(
        key=lambda x: (
            risk_order.get(x["risk_level"], 5),
            x["days_until_stockout"] if x["days_until_stockout"] is not None else 9999,
        )
    )
    return results


def compute_expiry_intelligence(
    conn: sqlite3.Connection,
    facility_id: Optional[int] = None,
    medicine_id: Optional[int] = None,
    ref_date: Optional[date] = None,
    include_reasoning: bool = True,
) -> Dict[str, Any]:
    """Detect batches expiring in 30/60/90 days and estimate FEFO potential wastage."""
    today = _get_ref_date(ref_date)

    filters = ["b.quantity > 0"]
    params: List[Any] = []
    if facility_id is not None:
        filters.append("b.facility_id = ?")
        params.append(facility_id)
    if medicine_id is not None:
        filters.append("b.medicine_id = ?")
        params.append(medicine_id)

    rows = conn.execute(
        f"""
        SELECT
            b.id AS batch_id,
            b.facility_id,
            f.name AS facility_name,
            f.code AS facility_code,
            b.medicine_id,
            m.name AS medicine_name,
            m.sku,
            m.unit,
            m.unit_cost,
            b.batch_number,
            b.quantity,
            b.expiry_date,
            b.received_date
        FROM inventory_batches b
        JOIN facilities f ON f.id = b.facility_id
        JOIN medicines m ON m.id = b.medicine_id
        WHERE {' AND '.join(filters)}
        ORDER BY b.facility_id ASC, b.medicine_id ASC, b.expiry_date ASC
        """,
        params,
    ).fetchall()

    stats_map = _load_bulk_consumption_stats(
        conn, facility_id=facility_id, medicine_id=medicine_id, ref_date=today
    )

    # Group by (facility_id, medicine_id) to simulate FEFO consumption across batches
    grouped: Dict[Tuple[int, int], List[sqlite3.Row]] = {}
    for row in rows:
        key = (row["facility_id"], row["medicine_id"])
        grouped.setdefault(key, []).append(row)

    evaluated_batches: List[Dict[str, Any]] = []
    bucket_counts = {"expired": 0, "within_30": 0, "within_60": 0, "within_90": 0, "healthy": 0}
    bucket_units = {"expired": 0, "within_30": 0, "within_60": 0, "within_90": 0, "healthy": 0}
    total_wastage_units = 0
    total_wastage_value = 0.0

    for (fid, mid), batch_list in grouped.items():
        stats = stats_map.get((fid, mid), _EMPTY_CONSUMPTION_STATS)
        avg_daily = stats["avg_daily_consumption"]
        days_consumed_so_far = 0.0

        for b in batch_list:
            exp_date = date.fromisoformat(b["expiry_date"])
            days_to_expiry = (exp_date - today).days
            qty = b["quantity"]
            reasoning = ""

            if days_to_expiry <= 0:
                bucket = "Expired"
                bucket_key = "expired"
                expected_consumed = 0
                potential_wastage = qty
                if include_reasoning:
                    reasoning = (
                        f"Batch {b['batch_number']} expired {abs(days_to_expiry)} day(s) ago on "
                        f"{b['expiry_date']}. All {qty:,} {b['unit']} are non-usable and must be quarantined/disposed."
                    )
            else:
                if days_to_expiry <= 30:
                    bucket = "Expiring <= 30d"
                    bucket_key = "within_30"
                elif days_to_expiry <= 60:
                    bucket = "Expiring 31-60d"
                    bucket_key = "within_60"
                elif days_to_expiry <= 90:
                    bucket = "Expiring 61-90d"
                    bucket_key = "within_90"
                else:
                    bucket = "Healthy (>90d)"
                    bucket_key = "healthy"

                if avg_daily > 0:
                    available_window = max(0.0, float(days_to_expiry) - days_consumed_so_far)
                    expected_consumed = min(qty, int(round(avg_daily * available_window)))
                    potential_wastage = max(0, qty - expected_consumed)
                    days_consumed_so_far += expected_consumed / avg_daily
                    if include_reasoning:
                        reasoning = (
                            f"Expires in {days_to_expiry} days ({b['expiry_date']}). "
                            f"Under FEFO consumption at {avg_daily} {b['unit']}/day, this facility is expected "
                            f"to consume ~{expected_consumed:,} {b['unit']} before expiry, leaving "
                            f"{potential_wastage:,} {b['unit']} at wastage risk."
                        )
                else:
                    expected_consumed = 0
                    potential_wastage = qty
                    if include_reasoning:
                        reasoning = (
                            f"Expires in {days_to_expiry} days ({b['expiry_date']}), with zero recent "
                            f"consumption recorded—all {qty:,} {b['unit']} face expiry wastage unless redistributed."
                        )

            wastage_val = round(potential_wastage * b["unit_cost"], 2)
            bucket_counts[bucket_key] += 1
            bucket_units[bucket_key] += qty
            if days_to_expiry <= 90:
                total_wastage_units += potential_wastage
                total_wastage_value = round(total_wastage_value + wastage_val, 2)

            evaluated_batches.append(
                {
                    "batch_id": b["batch_id"],
                    "facility_id": fid,
                    "facility_name": b["facility_name"],
                    "facility_code": b["facility_code"],
                    "medicine_id": mid,
                    "medicine_name": b["medicine_name"],
                    "sku": b["sku"],
                    "unit": b["unit"],
                    "unit_cost": b["unit_cost"],
                    "batch_number": b["batch_number"],
                    "quantity": qty,
                    "expiry_date": b["expiry_date"],
                    "days_to_expiry": days_to_expiry,
                    "bucket": bucket,
                    "bucket_key": bucket_key,
                    "avg_daily_consumption": avg_daily,
                    "expected_consumed_before_expiry": expected_consumed,
                    "potential_wastage_units": potential_wastage,
                    "potential_wastage_value": wastage_val,
                    "reasoning": reasoning,
                }
            )

    evaluated_batches.sort(key=lambda x: x["days_to_expiry"])

    return {
        "batches": evaluated_batches,
        "summary": {
            "bucket_counts": bucket_counts,
            "bucket_units": bucket_units,
            "expiring_soon_count": (
                bucket_counts["within_30"] + bucket_counts["within_60"] + bucket_counts["within_90"]
            ),
            "total_wastage_units": total_wastage_units,
            "total_wastage_value": total_wastage_value,
        },
    }
