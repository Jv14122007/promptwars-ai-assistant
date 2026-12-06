"""JSON REST API endpoints with validation and error handling."""

from datetime import date, datetime
from flask import Blueprint, current_app, jsonify, request

from database import get_connection, reset_demo_data
from services.analytics import (
    compute_expiry_intelligence,
    compute_stockout_predictions,
    get_consumption_stats,
)
from services.decision_engine import (
    EXPLAINABLE_RULES,
    build_decision_feed,
    get_dashboard_overview,
)
from services.procurement import generate_procurement_plan
from services.redistribution import (
    execute_approved_transfer,
    generate_redistribution_recommendations,
    parse_constraints,
    record_transfer_decision,
)

api_bp = Blueprint("api", __name__, url_prefix="/api")


def _conn():
    return get_connection(current_app.config.get("DATABASE_PATH"))


def _validate_iso_date(value: str, field_name: str) -> str:
    try:
        parsed = date.fromisoformat(str(value).strip())
        return parsed.isoformat()
    except ValueError:
        raise ValueError(f"'{field_name}' must be a valid YYYY-MM-DD date.")


def _validate_positive_int(value, field_name: str, allow_zero: bool = False) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{field_name}' must be a valid integer.")
    if allow_zero and num < 0:
        raise ValueError(f"'{field_name}' cannot be negative.")
    if not allow_zero and num <= 0:
        raise ValueError(f"'{field_name}' must be greater than zero.")
    return num


@api_bp.route("/dashboard", methods=["GET"])
def api_dashboard():
    conn = _conn()
    try:
        return jsonify(get_dashboard_overview(conn))
    finally:
        conn.close()


@api_bp.route("/facilities", methods=["GET"])
def api_facilities():
    conn = _conn()
    try:
        rows = conn.execute("SELECT * FROM facilities ORDER BY name ASC").fetchall()
        return jsonify({"facilities": [dict(r) for r in rows]})
    finally:
        conn.close()


@api_bp.route("/medicines", methods=["GET"])
def api_medicines():
    conn = _conn()
    try:
        rows = conn.execute("SELECT * FROM medicines ORDER BY name ASC").fetchall()
        return jsonify({"medicines": [dict(r) for r in rows]})
    finally:
        conn.close()


@api_bp.route("/inventory", methods=["GET"])
def api_inventory_list():
    conn = _conn()
    try:
        facility_id = request.args.get("facility_id", type=int)
        medicine_id = request.args.get("medicine_id", type=int)
        search = (request.args.get("q") or "").strip().lower()

        filters = []
        params = []
        if facility_id:
            filters.append("b.facility_id = ?")
            params.append(facility_id)
        if medicine_id:
            filters.append("b.medicine_id = ?")
            params.append(medicine_id)
        if search:
            filters.append("(LOWER(b.batch_number) LIKE ? OR LOWER(m.name) LIKE ? OR LOWER(f.name) LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like])

        where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""
        rows = conn.execute(
            f"""
            SELECT b.*, f.name AS facility_name, f.code AS facility_code,
                   m.name AS medicine_name, m.sku, m.unit, m.requires_cold_chain
            FROM inventory_batches b
            JOIN facilities f ON f.id = b.facility_id
            JOIN medicines m ON m.id = b.medicine_id
            {where_clause}
            ORDER BY b.expiry_date ASC, f.name ASC
            """,
            params,
        ).fetchall()

        today = date.today()
        items = []
        for r in rows:
            item = dict(r)
            days_to_expiry = (date.fromisoformat(r["expiry_date"]) - today).days
            item["days_to_expiry"] = days_to_expiry
            if r["quantity"] == 0:
                item["expiry_status"] = "Depleted"
            elif days_to_expiry <= 0:
                item["expiry_status"] = "Expired"
            elif days_to_expiry <= 30:
                item["expiry_status"] = "Expiring <=30d"
            elif days_to_expiry <= 60:
                item["expiry_status"] = "Expiring <=60d"
            elif days_to_expiry <= 90:
                item["expiry_status"] = "Expiring <=90d"
            else:
                item["expiry_status"] = "Valid"
            items.append(item)

        return jsonify({"batches": items, "count": len(items)})
    finally:
        conn.close()


@api_bp.route("/inventory", methods=["POST"])
def api_inventory_create():
    data = request.get_json(silent=True) or {}
    conn = _conn()
    try:
        facility_id = _validate_positive_int(data.get("facility_id"), "facility_id")
        medicine_id = _validate_positive_int(data.get("medicine_id"), "medicine_id")
        batch_number = str(data.get("batch_number") or "").strip()
        if not batch_number:
            raise ValueError("'batch_number' is required.")
        if len(batch_number) > 40:
            raise ValueError("'batch_number' must be 40 characters or fewer.")

        quantity = _validate_positive_int(data.get("quantity"), "quantity", allow_zero=True)
        expiry_date = _validate_iso_date(data.get("expiry_date") or "", "expiry_date")
        received_date = (
            _validate_iso_date(data["received_date"], "received_date")
            if data.get("received_date")
            else date.today().isoformat()
        )

        fac = conn.execute("SELECT id FROM facilities WHERE id = ?", (facility_id,)).fetchone()
        med = conn.execute("SELECT id FROM medicines WHERE id = ?", (medicine_id,)).fetchone()
        if not fac:
            return jsonify({"error": "Selected facility does not exist."}), 404
        if not med:
            return jsonify({"error": "Selected medicine does not exist."}), 404

        now_str = datetime.now().isoformat(timespec="seconds")
        cur = conn.execute(
            """
            INSERT INTO inventory_batches
                (facility_id, medicine_id, batch_number, quantity, expiry_date, received_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (facility_id, medicine_id, batch_number, quantity, expiry_date, received_date, now_str),
        )
        conn.commit()
        return jsonify({"message": "Inventory batch added.", "id": cur.lastrowid}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


@api_bp.route("/inventory/<int:batch_id>", methods=["PUT"])
def api_inventory_update(batch_id: int):
    data = request.get_json(silent=True) or {}
    conn = _conn()
    try:
        existing = conn.execute(
            "SELECT * FROM inventory_batches WHERE id = ?", (batch_id,)
        ).fetchone()
        if not existing:
            return jsonify({"error": "Inventory batch not found."}), 404

        facility_id = (
            _validate_positive_int(data["facility_id"], "facility_id")
            if "facility_id" in data
            else existing["facility_id"]
        )
        medicine_id = (
            _validate_positive_int(data["medicine_id"], "medicine_id")
            if "medicine_id" in data
            else existing["medicine_id"]
        )
        batch_number = str(
            data.get("batch_number", existing["batch_number"])
        ).strip()
        if not batch_number:
            raise ValueError("'batch_number' cannot be empty.")

        quantity = (
            _validate_positive_int(data["quantity"], "quantity", allow_zero=True)
            if "quantity" in data
            else existing["quantity"]
        )
        expiry_date = (
            _validate_iso_date(data["expiry_date"], "expiry_date")
            if "expiry_date" in data
            else existing["expiry_date"]
        )
        received_date = (
            _validate_iso_date(data["received_date"], "received_date")
            if "received_date" in data
            else existing["received_date"]
        )

        fac = conn.execute("SELECT id FROM facilities WHERE id = ?", (facility_id,)).fetchone()
        med = conn.execute("SELECT id FROM medicines WHERE id = ?", (medicine_id,)).fetchone()
        if not fac or not med:
            return jsonify({"error": "Invalid facility or medicine reference."}), 400

        conn.execute(
            """
            UPDATE inventory_batches
            SET facility_id = ?, medicine_id = ?, batch_number = ?,
                quantity = ?, expiry_date = ?, received_date = ?
            WHERE id = ?
            """,
            (facility_id, medicine_id, batch_number, quantity, expiry_date, received_date, batch_id),
        )
        conn.commit()
        return jsonify({"message": "Inventory batch updated.", "id": batch_id})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


@api_bp.route("/inventory/<int:batch_id>", methods=["DELETE"])
def api_inventory_delete(batch_id: int):
    conn = _conn()
    try:
        existing = conn.execute(
            "SELECT id FROM inventory_batches WHERE id = ?", (batch_id,)
        ).fetchone()
        if not existing:
            return jsonify({"error": "Inventory batch not found."}), 404
        conn.execute("DELETE FROM inventory_batches WHERE id = ?", (batch_id,))
        conn.commit()
        return jsonify({"message": "Inventory batch deleted.", "id": batch_id})
    finally:
        conn.close()


@api_bp.route("/stockout", methods=["GET"])
def api_stockout():
    conn = _conn()
    try:
        facility_id = request.args.get("facility_id", type=int)
        medicine_id = request.args.get("medicine_id", type=int)
        preds = compute_stockout_predictions(
            conn, facility_id=facility_id, medicine_id=medicine_id
        )
        return jsonify({"predictions": preds, "count": len(preds)})
    finally:
        conn.close()


@api_bp.route("/stockout/history/<int:facility_id>/<int:medicine_id>", methods=["GET"])
def api_consumption_history(facility_id: int, medicine_id: int):
    conn = _conn()
    try:
        stats = get_consumption_stats(conn, facility_id, medicine_id)
        return jsonify(stats)
    finally:
        conn.close()


@api_bp.route("/expiry", methods=["GET"])
def api_expiry():
    conn = _conn()
    try:
        facility_id = request.args.get("facility_id", type=int)
        medicine_id = request.args.get("medicine_id", type=int)
        return jsonify(
            compute_expiry_intelligence(conn, facility_id=facility_id, medicine_id=medicine_id)
        )
    finally:
        conn.close()


@api_bp.route("/redistribution", methods=["GET"])
def api_redistribution():
    conn = _conn()
    try:
        constraints = parse_constraints(request.args.to_dict())
        return jsonify(generate_redistribution_recommendations(conn, constraints=constraints))
    finally:
        conn.close()


@api_bp.route("/redistribution/decision", methods=["POST"])
def api_redistribution_decision():
    data = request.get_json(silent=True) or {}
    conn = _conn()
    try:
        medicine_id = _validate_positive_int(data.get("medicine_id"), "medicine_id")
        source_id = _validate_positive_int(data.get("source_facility_id"), "source_facility_id")
        dest_id = _validate_positive_int(data.get("dest_facility_id"), "dest_facility_id")
        batch_id = int(data["batch_id"]) if data.get("batch_id") else None
        quantity = _validate_positive_int(data.get("quantity"), "quantity")
        status = str(data.get("status") or "").strip()
        decided_by = str(data.get("decided_by") or "").strip()
        if not decided_by:
            raise ValueError("'decided_by' (reviewer name) is required for human approval.")
        reason = str(data.get("reason") or "Operational redistribution review").strip()
        reviewer_note = str(data.get("reviewer_note") or "").strip()

        decision_id = record_transfer_decision(
            conn=conn,
            medicine_id=medicine_id,
            source_facility_id=source_id,
            dest_facility_id=dest_id,
            batch_id=batch_id,
            quantity=quantity,
            status=status,
            reason=reason,
            decided_by=decided_by,
            reviewer_note=reviewer_note,
        )
        return jsonify(
            {
                "message": f"Transfer recommendation marked as {status} by {decided_by}.",
                "decision_id": decision_id,
                "status": status,
            }
        ), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


@api_bp.route("/redistribution/execute/<int:decision_id>", methods=["POST"])
def api_redistribution_execute(decision_id: int):
    data = request.get_json(silent=True) or {}
    conn = _conn()
    try:
        executed_by = str(data.get("executed_by") or "").strip()
        if not executed_by:
            raise ValueError("'executed_by' (authorized dispatcher name) is required.")
        result = execute_approved_transfer(conn, decision_id, executed_by)
        return jsonify({"message": "Approved transfer dispatched successfully.", **result})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


@api_bp.route("/procurement", methods=["GET"])
def api_procurement():
    conn = _conn()
    try:
        target_days = request.args.get("target_coverage_days", default=30, type=int)
        facility_id = request.args.get("facility_id", type=int)
        return jsonify(
            generate_procurement_plan(
                conn, target_coverage_days=target_days, facility_id=facility_id
            )
        )
    finally:
        conn.close()


@api_bp.route("/procurement/decision", methods=["POST"])
def api_procurement_decision():
    data = request.get_json(silent=True) or {}
    conn = _conn()
    try:
        facility_id = _validate_positive_int(data.get("facility_id"), "facility_id")
        medicine_id = _validate_positive_int(data.get("medicine_id"), "medicine_id")
        recommended_qty = _validate_positive_int(data.get("recommended_qty"), "recommended_qty")
        approved_qty = (
            _validate_positive_int(data.get("approved_qty"), "approved_qty")
            if data.get("approved_qty") is not None
            else recommended_qty
        )
        status = str(data.get("status") or "").strip()
        if status not in ("Approved", "Dismissed"):
            raise ValueError("Status must be 'Approved' or 'Dismissed'.")
        decided_by = str(data.get("decided_by") or "").strip()
        if not decided_by:
            raise ValueError("'decided_by' (reviewer name) is required.")
        reason = str(data.get("reason") or "Procurement review").strip()
        now_str = datetime.now().isoformat(timespec="seconds")

        cur = conn.execute(
            """
            INSERT INTO procurement_decisions
                (facility_id, medicine_id, recommended_qty, approved_qty,
                 status, reason, decided_by, created_at, decided_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                facility_id,
                medicine_id,
                recommended_qty,
                approved_qty if status == "Approved" else 0,
                status,
                reason,
                decided_by,
                now_str,
                now_str,
            ),
        )
        conn.commit()
        return jsonify(
            {
                "message": f"Procurement recommendation {status.lower()} by {decided_by}.",
                "id": cur.lastrowid,
            }
        ), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


@api_bp.route("/intelligence", methods=["GET"])
def api_intelligence():
    conn = _conn()
    try:
        domain = request.args.get("domain", default="All")
        feed = build_decision_feed(conn=conn, category_filter=domain)
        return jsonify({"feed": feed, "rules": EXPLAINABLE_RULES})
    finally:
        conn.close()


@api_bp.route("/demo/reset", methods=["POST"])
def api_demo_reset():
    reset_demo_data(current_app.config.get("DATABASE_PATH"))
    return jsonify({"message": "Simulated demo data has been reset to initial baseline."})
