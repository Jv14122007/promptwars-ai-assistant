"""Server-rendered page routes for MedSupply."""

from flask import Blueprint, current_app, render_template, request

from database import get_connection
from services.analytics import (
    compute_expiry_intelligence,
    compute_stockout_predictions,
)
from services.decision_engine import (
    EXPLAINABLE_RULES,
    build_decision_feed,
    get_dashboard_overview,
)
from services.procurement import generate_procurement_plan
from services.redistribution import (
    generate_redistribution_recommendations,
    parse_constraints,
)

pages_bp = Blueprint("pages", __name__)


def _get_conn():
    return get_connection(current_app.config.get("DATABASE_PATH"))


@pages_bp.route("/")
def dashboard():
    conn = _get_conn()
    try:
        overview = get_dashboard_overview(conn)
        return render_template(
            "dashboard.html",
            active_page="dashboard",
            page_title="Supply Command Dashboard",
            overview=overview,
        )
    finally:
        conn.close()


@pages_bp.route("/inventory")
def inventory():
    conn = _get_conn()
    try:
        facilities = [
            dict(r)
            for r in conn.execute("SELECT id, name, code FROM facilities ORDER BY name ASC").fetchall()
        ]
        medicines = [
            dict(r)
            for r in conn.execute("SELECT id, name, unit FROM medicines ORDER BY name ASC").fetchall()
        ]
        return render_template(
            "inventory.html",
            active_page="inventory",
            page_title="Inventory Management",
            facilities=facilities,
            medicines=medicines,
        )
    finally:
        conn.close()


@pages_bp.route("/stockout")
def stockout():
    conn = _get_conn()
    try:
        facility_id = request.args.get("facility_id", type=int)
        medicine_id = request.args.get("medicine_id", type=int)
        predictions = compute_stockout_predictions(
            conn, facility_id=facility_id, medicine_id=medicine_id
        )
        facilities = [
            dict(r)
            for r in conn.execute("SELECT id, name, code FROM facilities ORDER BY name ASC").fetchall()
        ]
        medicines = [
            dict(r)
            for r in conn.execute("SELECT id, name FROM medicines ORDER BY name ASC").fetchall()
        ]
        summary = {
            "critical": sum(1 for p in predictions if p["risk_level"] == "Critical"),
            "high": sum(1 for p in predictions if p["risk_level"] == "High"),
            "moderate": sum(1 for p in predictions if p["risk_level"] == "Moderate"),
            "healthy": sum(1 for p in predictions if p["risk_level"] == "Healthy"),
        }
        return render_template(
            "stockout.html",
            active_page="stockout",
            page_title="Predictive Stockout Intelligence",
            predictions=predictions,
            summary=summary,
            facilities=facilities,
            medicines=medicines,
            selected_facility=facility_id,
            selected_medicine=medicine_id,
        )
    finally:
        conn.close()


@pages_bp.route("/expiry")
def expiry():
    conn = _get_conn()
    try:
        facility_id = request.args.get("facility_id", type=int)
        medicine_id = request.args.get("medicine_id", type=int)
        expiry_data = compute_expiry_intelligence(
            conn, facility_id=facility_id, medicine_id=medicine_id
        )
        facilities = [
            dict(r)
            for r in conn.execute("SELECT id, name, code FROM facilities ORDER BY name ASC").fetchall()
        ]
        medicines = [
            dict(r)
            for r in conn.execute("SELECT id, name FROM medicines ORDER BY name ASC").fetchall()
        ]
        return render_template(
            "expiry.html",
            active_page="expiry",
            page_title="Expiry & Wastage Intelligence",
            expiry_data=expiry_data,
            facilities=facilities,
            medicines=medicines,
            selected_facility=facility_id,
            selected_medicine=medicine_id,
        )
    finally:
        conn.close()


@pages_bp.route("/redistribution")
def redistribution():
    conn = _get_conn()
    try:
        constraints = parse_constraints(request.args.to_dict())
        redist_data = generate_redistribution_recommendations(conn, constraints=constraints)
        return render_template(
            "redistribution.html",
            active_page="redistribution",
            page_title="Smart Redistribution",
            redist_data=redist_data,
        )
    finally:
        conn.close()


@pages_bp.route("/procurement")
def procurement():
    conn = _get_conn()
    try:
        target_days = request.args.get("target_coverage_days", default=30, type=int)
        facility_id = request.args.get("facility_id", type=int)
        plan = generate_procurement_plan(
            conn, target_coverage_days=target_days, facility_id=facility_id
        )
        facilities = [
            dict(r)
            for r in conn.execute("SELECT id, name, code FROM facilities ORDER BY name ASC").fetchall()
        ]
        decisions = [
            dict(r)
            for r in conn.execute(
                """
                SELECT pd.*, f.name AS facility_name, f.code AS facility_code,
                       m.name AS medicine_name, m.unit
                FROM procurement_decisions pd
                JOIN facilities f ON f.id = pd.facility_id
                JOIN medicines m ON m.id = pd.medicine_id
                ORDER BY pd.id DESC
                """
            ).fetchall()
        ]
        return render_template(
            "procurement.html",
            active_page="procurement",
            page_title="Procurement Planning",
            plan=plan,
            facilities=facilities,
            selected_facility=facility_id,
            decisions=decisions,
        )
    finally:
        conn.close()


@pages_bp.route("/intelligence")
def intelligence():
    conn = _get_conn()
    try:
        domain = request.args.get("domain", default="All")
        feed = build_decision_feed(conn=conn, category_filter=domain)
        return render_template(
            "intelligence.html",
            active_page="intelligence",
            page_title="AI Decision Intelligence",
            feed=feed,
            rules=EXPLAINABLE_RULES,
            selected_domain=domain,
        )
    finally:
        conn.close()
