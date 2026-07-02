"""
Fuel Price Monitor â€” Main Flask Application.
Dashboard web + API + Scheduler for automated email processing.
"""
import os
import re
import json
import logging
import secrets
import threading
import time
from collections import defaultdict
from io import BytesIO
from datetime import datetime, date, timedelta
from functools import wraps
from urllib.parse import urljoin, urlparse

from flask import Flask, render_template, request, jsonify, redirect, url_for, flash, send_file, session, abort
from apscheduler.schedulers.background import BackgroundScheduler
from openpyxl import Workbook
from sqlalchemy import inspect, text, event
from sqlalchemy import or_
from sqlalchemy.exc import DatabaseError, OperationalError, PendingRollbackError, ProgrammingError
from werkzeug.security import check_password_hash

from config import Config
from models import (
    db,
    Supplier,
    PriceEntry,
    TankLevel,
    Order,
    EmailLog,
    EmailCheckRun,
    DeliveryCustomer,
    DeliveryGasCenter,
    DeliveryImportRun,
    DeliveryLocation,
    DeliveryOrder,
    DeliveryRouteMessage,
    DeliveryRoutePlan,
    DeliveryRouteStop,
    DeliveryVehicle,
)
from email_reader import EmailReader
from email_processor import process_email_message
from price_extractor import PriceExtractor
from notifier import WhatsAppNotifier
from runtime_locks import background_db_job_lock, should_serialize_background_db_jobs
from services.delivery_google_maps_service import build_segments as build_delivery_segments
from services.delivery_diagnostics_service import DeliveryDiagnosticsService
from services.delivery_geocoding_service import DeliveryGeocodingService
from services.delivery_import_service import DeliveryImportService
from services.delivery_location_resolution import (
    apply_manual_resolution,
    clear_learned_manual_locations,
    clear_manual_resolution,
    clear_non_manual_resolution,
    find_learned_library_location,
    find_learned_manual_location,
    sync_resolved_address_key,
)
from services.delivery_routing_service import DeliveryRoutingService
from services.delivery_whatsapp_service import DeliveryWhatsAppService
from routing.constraints import validate_route_selection
from routing.planner import PointRef, build_reference_route

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)
_EMAIL_LOG_QUERY_ERROR_TS = 0.0

# ---------------------------------------------------------------------------
# Flask App
# ---------------------------------------------------------------------------
app = Flask(__name__)
app.config.from_object(Config)

db.init_app(app)

with app.app_context():
    if db.engine.url.drivername.startswith("sqlite"):
        @event.listens_for(db.engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()
        with db.engine.begin() as connection:
            connection.execute(text("PRAGMA journal_mode=WAL"))
            connection.execute(text("PRAGMA busy_timeout=30000"))

# Services (initialized after app context)
email_reader = None
price_extractor = None
whatsapp = None
delivery_whatsapp = None
scheduler = None
email_check_lock = threading.Lock()
auth_failures = {}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

DEFAULT_SUPPLIER_COLORS = [
    "#6366f1", "#f43f5e", "#10b981", "#f59e0b", "#8b5cf6",
    "#06b6d4", "#ec4899", "#84cc16", "#f97316", "#14b8a6",
]

KNOWN_SUPPLIERS = [
    {"name": "AVIA", "email_identifier": "avia,esergui", "color": "#e11d48"},
    {"name": "AXOIL", "email_identifier": "axoil,axoil.es,prices@supplier-a.example", "color": "#f97316"},
    {"name": "BP", "email_identifier": "bp.com,spainb2bpricing", "color": "#16a34a"},
    {"name": "CEPSA", "email_identifier": "cepsa", "color": "#0ea5e9"},
    {"name": "DYNEFF", "email_identifier": "dyneff", "color": "#16a34a"},
    {"name": "IMPALA 2000", "email_identifier": "grupoa,impala,gasoleos.info", "color": "#f97316"},
    {"name": "PENTAGAS", "email_identifier": "pentagas.eu,pentagas", "color": "#f59e0b"},
    {"name": "PRIO", "email_identifier": "prioene,prioenergia,prio", "color": "#22c55e"},
    {"name": "YOENGRUPO", "email_identifier": "yoengrupo.com,yoengrupo", "color": "#3b82f6"},
    {"name": "GUNV", "email_identifier": "gunv", "color": "#facc15"},
    {"name": "HATTA", "email_identifier": "hatta", "color": "#f97316"},
    {"name": "VIROQ", "email_identifier": "viroq", "color": "#8b5cf6"},
    {"name": "PETROPRIX", "email_identifier": "petroprix", "color": "#ef4444"},
    {"name": "Q8", "email_identifier": "q8,kuwait", "color": "#06b6d4"},
    {"name": "EXPETROL", "email_identifier": "expetrol", "color": "#f59e0b"},
    {"name": "PLATTS", "email_identifier": "platts", "color": "#6b7280"},
    {"name": "G ENERGY", "email_identifier": "genergy,g energy", "color": "#84cc16"},
    {"name": "Forwarded Prices Channel", "email_identifier": "forwarded-prices@example.com,Forwarded Prices Channel", "color": "#0f766e"},
]

# Patterns used to decide whether an incoming email is likely from a fuel supplier.
# Includes direct sender domains plus common supplier keywords for forwarded emails.
SUPPLIER_EMAIL_PATTERNS = [
    "axoil", "axoil.es", "prices@supplier-a.example", "precios axoil",
    "dyneff", "sarasenergia", "saras", "moeveglobal", "moeve", "cepsa",
    "enilive", "eni", "hello.galp", "galp",
    "bp.com", "spainb2bpricing", "bp notificacion precios",
    "prioene", "prioenergia", "prio movilidad",
    "yoengrupo", "yoengrupo.com",
    "pentagas", "pentagas.eu",
    "grupoa", "gasoleos.info", "impala 2000",
    "avia", "esergui", "gunv", "hatta", "viroq", "petroprix",
    "q8", "kuwait", "genergy", "platts", "expetrol",
]

# Senders that act as forwarding channels for supplier prices.
# They must pass the IMAP prefilter, but supplier attribution still comes
# from the forwarded message content during parsing.
FORWARDED_PRICE_CHANNEL_SENDERS = [
    "forwarded-prices@example.com",
]


def is_supplier_email_candidate(email_data):
    """Heuristic filter to skip non-supplier emails during IMAP polling."""
    sender = (email_data.get("sender") or "").lower()
    subject = (email_data.get("subject") or "").lower()
    text_content = (email_data.get("text_content") or "")[:2500].lower()

    if any(addr in sender for addr in FORWARDED_PRICE_CHANNEL_SENDERS):
        return True

    for pattern in SUPPLIER_EMAIL_PATTERNS:
        if pattern in sender or pattern in subject or pattern in text_content:
            return True

    # WhatsApp-style forwarded price text fallback:
    # e.g. "GOA ... €/m3", "GOB", "GN95", "MÉRIDA", "EXOLUM".
    looks_like_whatsapp_price = (
        ("€/m3" in text_content or "eur/m3" in text_content or "eur /m3" in text_content)
        and any(token in text_content for token in ("goa", "gob", "gn95", "sp95", "gasoleo"))
        and any(token in text_content for token in ("merida", "mérida", "exolum"))
    )
    if looks_like_whatsapp_price:
        return True

    sender = (email_data.get("sender") or "").lower()
    subject = (email_data.get("subject") or "").strip().lower()
    if subject == Config.VEEDER_EMAIL_SUBJECT.lower() and (
        not Config.VEEDER_EMAIL_SENDERS
        or any(addr in sender for addr in Config.VEEDER_EMAIL_SENDERS)
    ):
        return True

    return False


def _auth_enabled():
    """Return whether office login protection is configured."""
    return bool(Config.AUTH_USERNAME and Config.AUTH_PASSWORD_HASH)


def _client_ip():
    forwarded_for = request.headers.get("X-Forwarded-For", "")
    if forwarded_for:
        return forwarded_for.split(",", 1)[0].strip()
    return request.remote_addr or "unknown"


def _auth_failure_state(ip_address):
    now = time.time()
    state = auth_failures.get(ip_address, {"count": 0, "locked_until": 0})
    if state.get("locked_until", 0) <= now and state.get("locked_until", 0):
        state = {"count": 0, "locked_until": 0}
        auth_failures[ip_address] = state
    return state


def _record_auth_failure(ip_address):
    state = _auth_failure_state(ip_address)
    state["count"] = int(state.get("count", 0)) + 1
    if state["count"] >= Config.AUTH_MAX_ATTEMPTS:
        state["locked_until"] = time.time() + Config.AUTH_LOCKOUT_SECONDS
    auth_failures[ip_address] = state
    return state


def _clear_auth_failures(ip_address):
    auth_failures.pop(ip_address, None)


def _is_safe_redirect(target):
    if not target:
        return False
    ref_url = urlparse(request.host_url)
    test_url = urlparse(urljoin(request.host_url, target))
    return test_url.scheme in {"http", "https"} and ref_url.netloc == test_url.netloc


def _next_url(default_endpoint="dashboard"):
    target = request.args.get("next") or request.form.get("next")
    if _is_safe_redirect(target):
        return target
    return url_for(default_endpoint)


def _ensure_csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _valid_csrf_token():
    expected = session.get("_csrf_token")
    supplied = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token")
        or (request.get_json(silent=True) or {}).get("csrf_token")
    )
    return bool(expected and supplied and secrets.compare_digest(str(expected), str(supplied)))


def _unauthenticated_response():
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error": "Autenticacion requerida"}), 401
    return redirect(url_for("login_page", next=request.full_path if request.query_string else request.path))


@app.context_processor
def inject_security_context():
    return {
        "auth_enabled": _auth_enabled(),
        "current_user": session.get("auth_user"),
        "csrf_token": _ensure_csrf_token,
    }


@app.before_request
def require_login_and_csrf():
    if not _auth_enabled():
        return None
    if request.endpoint in {"static", "login_page"}:
        return None

    if not session.get("auth_user"):
        return _unauthenticated_response()

    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and not _valid_csrf_token():
        app.logger.warning("CSRF token invalido endpoint=%s ip=%s", request.endpoint, _client_ip())
        if request.path.startswith("/api/"):
            return jsonify({"success": False, "error": "Token de seguridad invalido. Recarga la pagina."}), 400
        abort(400)
    return None


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    return response


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if not _auth_enabled():
        return redirect(url_for("dashboard"))
    if session.get("auth_user") and request.method == "GET":
        return redirect(_next_url())

    error = None
    status_code = 200
    ip_address = _client_ip()
    state = _auth_failure_state(ip_address)
    locked_until = float(state.get("locked_until", 0) or 0)
    seconds_remaining = max(0, int(locked_until - time.time()))

    if request.method == "POST":
        if seconds_remaining > 0:
            error = f"Demasiados intentos fallidos. Espera {seconds_remaining} segundos."
            status_code = 429
        elif not _valid_csrf_token():
            error = "Sesion caducada. Recarga la pagina e intentalo de nuevo."
            status_code = 400
        else:
            username = (request.form.get("username") or "").strip()
            password = request.form.get("password") or ""
            if username == Config.AUTH_USERNAME and check_password_hash(Config.AUTH_PASSWORD_HASH, password):
                session.clear()
                session.permanent = True
                session["auth_user"] = username
                session["_csrf_token"] = secrets.token_urlsafe(32)
                _clear_auth_failures(ip_address)
                app.logger.info("Login correcto usuario=%s ip=%s", username, ip_address)
                return redirect(_next_url())

            state = _record_auth_failure(ip_address)
            locked_until = float(state.get("locked_until", 0) or 0)
            seconds_remaining = max(0, int(locked_until - time.time()))
            error = "Usuario o contrasena incorrectos."
            status_code = 401
            if seconds_remaining > 0:
                error = f"Demasiados intentos fallidos. Espera {seconds_remaining} segundos."
                status_code = 429
            app.logger.warning("Login fallido usuario=%s ip=%s intentos=%s", username, ip_address, state.get("count", 0))

    return render_template("login.html", error=error, next_url=_next_url(), today=date.today()), status_code


@app.route("/logout", methods=["POST"])
def logout_page():
    session.clear()
    return redirect(url_for("login_page"))


def _ensure_tank_level_columns():
    """Add new telemetry columns for existing tank_levels tables without migrations."""
    inspector = inspect(db.engine)
    if "tank_levels" not in inspector.get_table_names():
        return

    existing_columns = {column["name"] for column in inspector.get_columns("tank_levels")}
    required_columns = {
        "water_level": "FLOAT",
        "water_volume": "FLOAT",
        "fuel_temperature": "FLOAT",
        "measured_at": "TIMESTAMP",
        "source": "VARCHAR(50)",
        "station_name": "VARCHAR(120)",
        "raw_payload": "TEXT",
    }

    added = []
    with db.engine.begin() as connection:
        for column_name, ddl_type in required_columns.items():
            if column_name in existing_columns:
                continue
            connection.execute(text(f"ALTER TABLE tank_levels ADD COLUMN {column_name} {ddl_type}"))
            added.append(column_name)

    if added:
        logger.info("Extended tank_levels schema with columns: %s", ", ".join(added))


def _ensure_delivery_columns():
    inspector = inspect(db.engine)
    required_by_table = {
        "delivery_vehicles": {
            "goa_capacity_liters": "INTEGER",
            "gob_capacity_liters": "INTEGER",
            "sp95_capacity_liters": "INTEGER",
        },
        "delivery_route_stops": {
            "product_code": "VARCHAR(20)",
            "remaining_detail_before": "TEXT",
            "remaining_detail_after": "TEXT",
        },
        "delivery_locations": {
            "manual_lat": "FLOAT",
            "manual_lon": "FLOAT",
            "manual_label": "VARCHAR(500)",
            "resolved_address_key": "VARCHAR(500)",
        },
    }
    added = []
    with db.engine.begin() as connection:
        for table_name, required_columns in required_by_table.items():
            if table_name not in inspector.get_table_names():
                continue
            existing_columns = {column["name"] for column in inspector.get_columns(table_name)}
            for column_name, ddl_type in required_columns.items():
                if column_name in existing_columns:
                    continue
                try:
                    connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {ddl_type}"))
                    added.append(f"{table_name}.{column_name}")
                except (OperationalError, ProgrammingError) as exc:
                    message = str(exc).lower()
                    if "duplicate column" in message or "already exists" in message:
                        continue
                    raise
    if added:
        logger.info("Extended delivery schema with columns: %s", ", ".join(added))


def _build_tank_level_snapshot():
    """Return the latest reading for each tank, aggregated by product."""
    ordering = db.func.coalesce(TankLevel.measured_at, TankLevel.created_at)
    rows = (
        TankLevel.query
        .order_by(
            TankLevel.product.asc(),
            TankLevel.tank_number.asc(),
            ordering.desc(),
            TankLevel.created_at.desc(),
        )
        .all()
    )

    latest_by_tank = {}
    for row in rows:
        key = (row.product, row.tank_number)
        if key not in latest_by_tank:
            latest_by_tank[key] = row

    aggregated = {}
    for (product, tank_number), row in latest_by_tank.items():
        summary = aggregated.setdefault(
            product,
            {
                "product": product,
                "level_liters": 0,
                "latest_measured_at": None,
                "tanks": [],
            },
        )
        summary["level_liters"] += int(row.level_liters or 0)
        summary["tanks"].append(row)
        measured_at = row.measured_at or row.created_at
        if measured_at and (
            summary["latest_measured_at"] is None
            or measured_at > summary["latest_measured_at"]
        ):
            summary["latest_measured_at"] = measured_at

    return aggregated


def _sync_delivery_location_learning():
    updated = 0
    for location in DeliveryLocation.query.all():
        previous = (
            location.resolved_address_key,
            location.manual_lat,
            location.manual_lon,
            location.manual_label,
        )
        sync_resolved_address_key(location)
        if (
            location.validation_state == "confirmed_manual"
            and location.lat is not None
            and location.lon is not None
            and location.manual_lat is None
            and location.manual_lon is None
        ):
            location.manual_lat = location.lat
            location.manual_lon = location.lon
            location.manual_label = location.matched_address or location.raw_address or location.address_line
        current = (
            location.resolved_address_key,
            location.manual_lat,
            location.manual_lon,
            location.manual_label,
        )
        if current != previous:
            updated += 1
    if updated:
        db.session.commit()
        logger.info("Synchronized learned delivery locations: %s updated", updated)


def init_database():
    """Create tables and seed known suppliers."""
    db.create_all()
    _ensure_tank_level_columns()
    _ensure_delivery_columns()
    _sync_delivery_location_learning()

    for i, sup_data in enumerate(KNOWN_SUPPLIERS):
        existing = Supplier.query.filter_by(name=sup_data["name"]).first()
        if not existing:
            supplier = Supplier(
                name=sup_data["name"],
                email_identifier=sup_data.get("email_identifier", ""),
                color=sup_data.get("color", DEFAULT_SUPPLIER_COLORS[i % len(DEFAULT_SUPPLIER_COLORS)]),
            )
            db.session.add(supplier)

    db.session.commit()
    _seed_delivery_defaults()
    logger.info("Database initialized with %d suppliers.", Supplier.query.count())


def _seed_delivery_defaults():
    """Seed default gas centers and vehicles for the delivery module."""
    for gas_center_data in Config.DEFAULT_GAS_CENTERS:
        gas_center = DeliveryGasCenter.query.filter_by(code=gas_center_data["code"]).first()
        if not gas_center:
            gas_center = DeliveryGasCenter(code=gas_center_data["code"])
            db.session.add(gas_center)
        gas_center.name = gas_center_data["name"]
        gas_center.lat = gas_center_data["lat"]
        gas_center.lon = gas_center_data["lon"]
        gas_center.address = gas_center_data.get("address")
        gas_center.is_active = True

    for vehicle_data in Config.DEFAULT_VEHICLES:
        vehicle = DeliveryVehicle.query.filter_by(name=vehicle_data["name"]).first()
        if not vehicle:
            for legacy_name in vehicle_data.get("legacy_names", []):
                vehicle = DeliveryVehicle.query.filter_by(name=legacy_name).first()
                if vehicle:
                    break
        if not vehicle:
            vehicle = DeliveryVehicle(name=vehicle_data["name"])
            db.session.add(vehicle)
        vehicle.name = vehicle_data["name"]
        vehicle.product_code = vehicle_data["product_code"]
        vehicle.capacity_liters = vehicle_data["capacity_liters"]
        vehicle.goa_capacity_liters = vehicle_data.get("goa_capacity_liters")
        vehicle.gob_capacity_liters = vehicle_data.get("gob_capacity_liters")
        vehicle.sp95_capacity_liters = vehicle_data.get("sp95_capacity_liters")
        vehicle.start_name = vehicle_data["start_name"]
        vehicle.start_lat = vehicle_data["start_lat"]
        vehicle.start_lon = vehicle_data["start_lon"]
        vehicle.active = True

    db.session.commit()


def get_or_create_supplier(name):
    """Get supplier by name, or create if new."""
    # Normalize name
    clean_name = name.strip().upper()

    # Try exact match
    supplier = Supplier.query.filter(
        db.func.upper(Supplier.name) == clean_name
    ).first()

    if supplier:
        return supplier

    # Try partial match
    for s in Supplier.query.all():
        if s.name.upper() in clean_name or clean_name in s.name.upper():
            return s

    # Create new
    color_idx = Supplier.query.count() % len(DEFAULT_SUPPLIER_COLORS)
    supplier = Supplier(
        name=name.strip().title(),
        color=DEFAULT_SUPPLIER_COLORS[color_idx],
    )
    db.session.add(supplier)
    db.session.commit()
    logger.info("Created new supplier: %s", supplier.name)
    return supplier


def _fmt_delta_label(value):
    """Format a signed delta for compact UI labels."""
    if value is None:
        return "-"
    return f"{value:+.3f}"


def _build_trend_marker(change_value):
    """Classify supplier trend from accumulated change over the selected period."""
    if change_value is None:
        return {
            "direction": "flat",
            "label": "Estable",
            "tone": "slate",
            "icon": "remove",
        }

    if change_value <= -0.005:
        return {
            "direction": "down",
            "label": "Bajista",
            "tone": "emerald",
            "icon": "south",
        }
    if change_value >= 0.005:
        return {
            "direction": "up",
            "label": "Alcista",
            "tone": "rose",
            "icon": "north",
        }
    return {
        "direction": "flat",
        "label": "Estable",
        "tone": "slate",
        "icon": "remove",
    }


def _build_buy_signal(current_best_price, period_average_best):
    """Classify whether today's best price looks cheap, normal or expensive."""
    if current_best_price is None or period_average_best in (None, 0):
        return {
            "label": "Sin señal",
            "tone": "slate",
            "delta": None,
            "delta_label": "-",
        }

    delta = current_best_price - period_average_best
    ratio = delta / period_average_best
    if ratio <= -0.015:
        label = "Barato"
        tone = "emerald"
    elif ratio >= 0.015:
        label = "Alto"
        tone = "rose"
    else:
        label = "Normal"
        tone = "amber"

    return {
        "label": label,
        "tone": tone,
        "delta": round(delta, 5),
        "delta_label": _fmt_delta_label(delta),
    }


def _empty_history_view_model(product, days):
    """Fallback structure for the history page when there is no data."""
    return {
        "product": product,
        "days": days,
        "timeline_dates": [],
        "latest_date": None,
        "current_snapshot": [],
        "top_suppliers": [],
        "other_suppliers": [],
        "kpis": {
            "best_supplier": None,
            "best_price": None,
            "spread": None,
            "signal": _build_buy_signal(None, None),
            "stable_supplier": None,
        },
        "insights": {
            "biggest_rise": None,
            "biggest_drop": None,
            "most_stable": None,
            "most_volatile": None,
            "leader_change": None,
        },
        "chart": {
            "labels": [],
            "datasets": [],
        },
        "table_rows": [],
    }


def _build_history_view_model(entries, product, days):
    """Build analytics for the redesigned history page using final price data."""
    if not entries:
        return _empty_history_view_model(product, days)

    entries = sorted(entries, key=lambda item: (item.date, item.supplier.name))
    grouped_entries = defaultdict(list)
    timeline_dates = sorted({entry.date for entry in entries})

    for entry in entries:
        grouped_entries[entry.supplier.name].append(entry)

    supplier_rows = []
    daily_best_prices = defaultdict(list)
    for entry in entries:
        if entry.final_price is not None:
            daily_best_prices[entry.date].append(entry.final_price)

    for supplier_name, supplier_entries in grouped_entries.items():
        supplier_entries = sorted(supplier_entries, key=lambda item: item.date)
        prices = [entry.final_price for entry in supplier_entries if entry.final_price is not None]
        if not prices:
            continue

        first_entry = supplier_entries[0]
        latest_entry = supplier_entries[-1]
        average_price = sum(prices) / len(prices)
        price_range = max(prices) - min(prices)
        change_value = (latest_entry.final_price or 0) - (first_entry.final_price or 0)

        supplier_rows.append({
            "supplier": supplier_name,
            "color": supplier_entries[0].supplier.color,
            "average_price": round(average_price, 5),
            "latest_price": round(latest_entry.final_price or 0, 5),
            "first_price": round(first_entry.final_price or 0, 5),
            "change": round(change_value, 5),
            "change_label": _fmt_delta_label(change_value),
            "range": round(price_range, 5),
            "days_reported": len(supplier_entries),
            "latest_date": latest_entry.date.isoformat(),
            "series_map": {
                entry.date.isoformat(): round(entry.final_price or 0, 5)
                for entry in supplier_entries
            },
            "trend": _build_trend_marker(change_value),
        })

    if not supplier_rows:
        return _empty_history_view_model(product, days)

    supplier_rows.sort(key=lambda item: (item["average_price"], item["latest_price"], item["supplier"]))
    latest_market_date = max(timeline_dates)
    latest_market_date_iso = latest_market_date.isoformat()
    current_snapshot = sorted(
        [row for row in supplier_rows if row["latest_date"] == latest_market_date_iso],
        key=lambda item: (item["latest_price"], item["supplier"]),
    )

    top_suppliers = supplier_rows[:7]
    other_suppliers = supplier_rows[7:]
    for idx, row in enumerate(supplier_rows, start=1):
        row["rank"] = idx

    period_average_best = None
    if daily_best_prices:
        daily_lows = [min(values) for values in daily_best_prices.values() if values]
        if daily_lows:
            period_average_best = sum(daily_lows) / len(daily_lows)

    best_current = current_snapshot[0] if current_snapshot else None
    worst_current = current_snapshot[-1] if current_snapshot else None
    spread = None
    if best_current and worst_current:
        spread = round((worst_current["latest_price"] or 0) - (best_current["latest_price"] or 0), 5)

    stable_candidates = [row for row in supplier_rows if row["days_reported"] >= 2]
    most_stable = min(stable_candidates, key=lambda item: (item["range"], item["average_price"])) if stable_candidates else None
    most_volatile = max(stable_candidates, key=lambda item: (item["range"], item["average_price"])) if stable_candidates else None
    biggest_rise = max(supplier_rows, key=lambda item: item["change"]) if supplier_rows else None
    biggest_drop = min(supplier_rows, key=lambda item: item["change"]) if supplier_rows else None

    first_market_date = min(timeline_dates)
    first_snapshot = sorted(
        [row for row in supplier_rows if first_market_date.isoformat() in row["series_map"]],
        key=lambda item: (item["series_map"][first_market_date.isoformat()], item["supplier"]),
    )
    first_leader = first_snapshot[0] if first_snapshot else None
    current_leader = best_current
    leader_change = None
    if first_leader and current_leader:
        leader_change = {
            "from": first_leader["supplier"],
            "to": current_leader["supplier"],
            "changed": first_leader["supplier"] != current_leader["supplier"],
        }

    chart_labels = [day.strftime("%d/%m") for day in timeline_dates]
    chart_datasets = []
    for row in top_suppliers:
        chart_datasets.append({
            "label": row["supplier"],
            "average_price": row["average_price"],
            "latest_price": row["latest_price"],
            "borderColor": row["color"],
            "backgroundColor": f"{row['color']}22",
            "data": [row["series_map"].get(day.isoformat()) for day in timeline_dates],
        })

    table_rows = []
    for row in supplier_rows:
        price_position_delta = None
        if row["average_price"]:
            price_position_delta = row["latest_price"] - row["average_price"]
        table_rows.append({
            **row,
            "vs_average": round(price_position_delta, 5) if price_position_delta is not None else None,
            "vs_average_label": _fmt_delta_label(price_position_delta),
        })

    return {
        "product": product,
        "days": days,
        "timeline_dates": [day.isoformat() for day in timeline_dates],
        "latest_date": latest_market_date_iso,
        "current_snapshot": current_snapshot,
        "top_suppliers": top_suppliers,
        "other_suppliers": other_suppliers,
        "kpis": {
            "best_supplier": best_current,
            "best_price": best_current["latest_price"] if best_current else None,
            "spread": spread,
            "signal": _build_buy_signal(
                best_current["latest_price"] if best_current else None,
                period_average_best,
            ),
            "stable_supplier": most_stable,
        },
        "insights": {
            "biggest_rise": biggest_rise,
            "biggest_drop": biggest_drop,
            "most_stable": most_stable,
            "most_volatile": most_volatile,
            "leader_change": leader_change,
        },
        "chart": {
            "labels": chart_labels,
            "datasets": chart_datasets,
        },
        "table_rows": table_rows,
    }


def process_extracted_prices(extracted_data, email_subject="", entry_date=None, return_stats=False):
    """
    Store extracted prices in the database.

    Args:
        extracted_data: dict from PriceExtractor with supplier_name, prices, etc.
        email_subject: original email subject for reference.

    Returns:
        Number of prices stored (inserted + updated), or detailed stats if return_stats=True.
    """
    if not extracted_data or not extracted_data.get("prices"):
        return 0

    supplier = get_or_create_supplier(extracted_data["supplier_name"])

    # Update supplier metadata
    if extracted_data.get("payment_terms"):
        supplier.payment_terms = extracted_data["payment_terms"]
    if extracted_data.get("order_deadline"):
        supplier.order_deadline = extracted_data["order_deadline"]

    inserted = 0
    updated = 0
    unchanged = 0

    if entry_date is None:
        extracted_date = extracted_data.get("date")
        if extracted_date:
            try:
                entry_date = date.fromisoformat(str(extracted_date))
            except ValueError:
                entry_date = date.today()
        else:
            entry_date = date.today()

    for price_data in extracted_data["prices"]:
        product = price_data.get("product", "").upper()
        price_m3 = price_data.get("price_m3")

        if not product or not price_m3 or product not in ("GOA", "GOB", "SP95"):
            continue

        # Check for duplicate
        existing = PriceEntry.query.filter_by(
            supplier_id=supplier.id,
            date=entry_date,
            product=product,
        ).first()

        if existing:
            # Update existing entry only when something changed
            new_price = float(price_m3)
            price_changed = abs((existing.base_price or 0.0) - new_price) > 1e-9
            subject_changed = (existing.source_email_subject or "") != (email_subject or "")

            if price_changed or subject_changed:
                existing.base_price = new_price
                existing.calculate_prices(
                    Config.TRANSPORT_COST_PER_LITER,
                    Config.FUEL_VAT_RATE,
                    Config.TRANSPORT_VAT_RATE,
                )
                existing.source_email_subject = email_subject
                updated += 1
            else:
                unchanged += 1
        else:
            entry = PriceEntry(
                supplier_id=supplier.id,
                date=entry_date,
                product=product,
                base_price=float(price_m3),
                source_email_subject=email_subject,
                iva=Config.FUEL_VAT_RATE,
            )
            entry.calculate_prices(
                Config.TRANSPORT_COST_PER_LITER,
                Config.FUEL_VAT_RATE,
                Config.TRANSPORT_VAT_RATE,
            )
            db.session.add(entry)
            inserted += 1

    db.session.commit()
    if return_stats:
        return {
            "inserted": inserted,
            "updated": updated,
            "unchanged": unchanged,
            "saved": inserted + updated,
        }
    return inserted + updated


def process_extracted_tank_readings(extracted_data, email_subject="", return_stats=False):
    """Store structured tank readings extracted from a Veeder inventory email."""
    readings = extracted_data.get("tank_readings") or []
    if not readings:
        return {"inserted": 0, "saved": 0} if return_stats else 0

    inserted = 0
    for reading in readings:
        measured_at = reading.get("measured_at")
        measured_dt = None
        if measured_at:
            try:
                measured_dt = datetime.fromisoformat(str(measured_at))
            except ValueError:
                measured_dt = None

        reading_date = measured_dt.date() if measured_dt else date.fromisoformat(
            reading.get("date", date.today().isoformat())
        )

        level_mm = reading.get("level_mm")
        level_mm_value = int(round(float(level_mm))) if level_mm is not None else None

        entry = TankLevel(
            date=reading_date,
            product=(reading.get("product") or "").upper(),
            tank_number=int(reading.get("tank_number", 1)),
            level_liters=int(float(reading.get("level_liters", 0))),
            level_mm=level_mm_value,
            water_level=reading.get("water_level"),
            water_volume=reading.get("water_volume"),
            fuel_temperature=reading.get("fuel_temperature"),
            measured_at=measured_dt,
            source=reading.get("source") or "VEEDER_ROOT",
            station_name=reading.get("station_name"),
            raw_payload=reading.get("raw_payload") or extracted_data.get("raw_payload"),
        )
        db.session.add(entry)
        inserted += 1

    db.session.commit()
    if return_stats:
        return {"inserted": inserted, "saved": inserted}
    return inserted


def normalize_processor_result_for_storage(processor_result):
    """
    Convert email_processor output into process_extracted_prices input format.
    """
    prices = [
        {"product": p.get("product"), "price_m3": p.get("price")}
        for p in processor_result.get("prices", [])
        if p.get("product") and p.get("price") is not None
    ]
    return {
        "supplier_name": processor_result.get("supplier"),
        "date": processor_result.get("date"),
        "prices": prices,
    }


# ---------------------------------------------------------------------------
# Scheduled Jobs
# ---------------------------------------------------------------------------

def job_check_emails(trigger_source="scheduler", since_override=None):
    """Scheduled job: check emails and extract prices."""
    with app.app_context():
        source = (trigger_source or "scheduler").upper()
        logger.info("[EMAIL-CHECK] Trigger=%s | Starting email check job", source)
        email_lock_acquired = False
        background_lock_acquired = False
        check_run = None
        run_email_reader = None
        found_count = 0
        processed_count = 0
        skipped_count = 0

        # Avoid concurrent IMAP runs (manual vs scheduler overlap).
        if source == "MANUAL":
            email_lock_acquired = email_check_lock.acquire(timeout=10)
        else:
            email_lock_acquired = email_check_lock.acquire(blocking=False)
        if not email_lock_acquired:
            msg = "Skipped: another email check is already running"
            logger.warning("[EMAIL-CHECK] Trigger=%s | %s", source, msg)
            return

        if not Config.EMAIL_PASSWORD:
            logger.warning("Email reader not configured, skipping.")
            email_check_lock.release()
            return

        try:
            serialize_background_jobs = should_serialize_background_db_jobs(app.config.get("SQLALCHEMY_DATABASE_URI"))
            if serialize_background_jobs:
                if source == "MANUAL":
                    background_lock_acquired = background_db_job_lock.acquire(timeout=10)
                else:
                    background_lock_acquired = background_db_job_lock.acquire(blocking=False)

                if not background_lock_acquired:
                    logger.warning(
                        "[EMAIL-CHECK] Trigger=%s | Skipped: another background write task is running",
                        source,
                    )
                    return

            check_run = EmailCheckRun(trigger_source=source, started_at=datetime.now())
            db.session.add(check_run)
            try:
                db.session.commit()
            except OperationalError as exc:
                db.session.rollback()
                check_run = None
                logger.warning("[EMAIL-CHECK] Trigger=%s | SQLite ocupada, se omite esta ejecucion: %s", source, exc)
                return

            run_email_reader = EmailReader(
                Config.IMAP_SERVER,
                Config.IMAP_PORT,
                Config.EMAIL_ADDRESS,
                Config.EMAIL_PASSWORD,
                timeout_seconds=Config.IMAP_SOCKET_TIMEOUT_SECONDS,
                max_runtime_seconds=Config.EMAIL_CHECK_MAX_RUNTIME_SECONDS,
            )

            now_dt = datetime.now()
            if since_override is not None:
                # Fecha personalizada: el usuario eligió desde qué momento revisar.
                since_dt = since_override
                logger.info(
                    "[EMAIL-CHECK] Trigger=%s | Usando fecha personalizada: %s",
                    source,
                    since_dt.strftime("%Y-%m-%d %H:%M:%S"),
                )
            elif source == "MANUAL":
                since_dt = now_dt - timedelta(hours=Config.IMAP_MANUAL_LOOKBACK_HOURS)
            else:
                last_success = (
                    EmailCheckRun.query
                    .filter(EmailCheckRun.finished_at.isnot(None))
                    .order_by(EmailCheckRun.finished_at.desc())
                    .first()
                )
                if last_success and last_success.finished_at:
                    since_dt = last_success.finished_at - timedelta(minutes=Config.IMAP_FETCH_OVERLAP_MINUTES)
                else:
                    since_dt = now_dt - timedelta(hours=Config.IMAP_STARTUP_LOOKBACK_HOURS)

            dedup_start = since_dt - timedelta(days=Config.IMAP_DEDUP_LOOKBACK_DAYS)
            max_logs = int(os.getenv("IMAP_DEDUP_MAX_LOG_ROWS", "5000"))
            processed = set()

            try:
                recent_logs = (
                    db.session.query(
                        EmailLog.message_id,
                        EmailLog.error,
                        EmailLog.sender,
                        EmailLog.subject,
                        EmailLog.prices_extracted,
                    )
                    .filter(EmailLog.created_at >= dedup_start)
                    .order_by(EmailLog.created_at.desc())
                    .limit(max_logs)
                    .all()
                )
            except (DatabaseError, OperationalError, PendingRollbackError, ProgrammingError) as exc:
                global _EMAIL_LOG_QUERY_ERROR_TS
                db.session.rollback()
                now_ts = time.time()
                if now_ts - _EMAIL_LOG_QUERY_ERROR_TS >= 300:
                    logger.error(
                        "[EMAIL-CHECK] Trigger=%s | No se pudo leer email_logs para deduplicar: %s",
                        source,
                        exc,
                    )
                    _EMAIL_LOG_QUERY_ERROR_TS = now_ts
                recent_logs = []

            if len(recent_logs) >= max_logs:
                logger.info(
                    "[EMAIL-CHECK] Trigger=%s | Dedup logs truncated at %d rows",
                    source,
                    max_logs,
                )

            for message_id, error, sender, subject, prices_extracted in recent_logs:
                # Allow retry for emails previously discarded as non-supplier when
                # they now match supplier patterns (e.g., new provider added).
                if (error or "").startswith("Descartado:"):
                    if is_supplier_email_candidate({
                        "sender": sender or "",
                        "subject": subject or "",
                        "text_content": "",
                    }):
                        continue

                # Allow retry for supplier-like emails that were processed but
                # failed extraction/recognition (useful after parser improvements).
                retryable_errors = (
                    "No se extrajeron precios",
                    "Proveedor no reconocido",
                )
                if (
                    (prices_extracted or 0) == 0
                    and any(token in (error or "") for token in retryable_errors)
                    and is_supplier_email_candidate({
                        "sender": sender or "",
                        "subject": subject or "",
                        "text_content": "",
                    })
                ):
                    continue

                processed.add(message_id)

            logger.info(
                "[EMAIL-CHECK] Trigger=%s | Fetch since=%s | folders=%s",
                source,
                since_dt.strftime("%Y-%m-%d %H:%M:%S"),
                ",".join(Config.IMAP_FOLDERS),
            )
            emails = run_email_reader.fetch_emails_since(
                since_dt=since_dt,
                processed_message_ids=processed,
                folders=Config.IMAP_FOLDERS,
                expand_inbox_folders=True,
            )
            found_count = len(emails)
            logger.info("[EMAIL-CHECK] Trigger=%s | Found %d new emails to process", source, found_count)

            for email_data in emails:
                msg_id = email_data.get("message_id")
                if not msg_id:
                    msg_id = f"generated-{int(datetime.now().timestamp() * 1000000)}"

                if not is_supplier_email_candidate(email_data):
                    logger.info("Skipping non-supplier email: %s", email_data.get("subject", ""))
                    skipped_log = EmailLog.query.filter_by(message_id=msg_id).first()
                    if not skipped_log:
                        skipped_log = EmailLog(message_id=msg_id)
                        db.session.add(skipped_log)
                    skipped_log.subject = email_data.get("subject", "")[:500]
                    skipped_log.sender = email_data.get("sender", "")[:200]
                    skipped_log.date_received = (
                        email_data.get("internal_date_parsed")
                        or email_data.get("date_parsed")
                        or datetime.now()
                    )
                    skipped_log.processed = True
                    skipped_log.prices_extracted = 0
                    skipped_log.error = "Descartado: no es correo de proveedor"
                    try:
                        db.session.commit()
                    except (OperationalError, PendingRollbackError) as exc:
                        db.session.rollback()
                        logger.error(
                            "[EMAIL-CHECK] Trigger=%s | Error guardando descarte de correo '%s': %s",
                            source,
                            email_data.get("subject"),
                            exc,
                        )
                        if check_run:
                            check_run.error = f"SQLite busy while storing skipped email: {exc}"[:500]
                        break
                    skipped_count += 1
                    continue

                # Create or update the email log entry.
                log_entry = EmailLog.query.filter_by(message_id=msg_id).first()
                if not log_entry:
                    log_entry = EmailLog(message_id=msg_id)
                    db.session.add(log_entry)
                log_entry.subject = email_data.get("subject", "")[:500]
                log_entry.sender = email_data.get("sender", "")[:200]
                log_entry.date_received = (
                    email_data.get("internal_date_parsed")
                    or email_data.get("date_parsed")
                    or datetime.now()
                )
                log_entry.processed = False
                log_entry.prices_extracted = 0
                log_entry.error = None

                try:
                    from email import policy
                    from email.parser import BytesParser

                    raw_bytes = email_data.get("raw_bytes")
                    extracted = None
                    method_used = "none"
                    fallback_reason = None
                    extraction_error = None

                    if raw_bytes:
                        msg = BytesParser(policy=policy.default).parsebytes(raw_bytes)
                        processor_result = process_email_message(msg)
                        method_used = processor_result.get("method_used", "none")
                        fallback_reason = processor_result.get("fallback_reason")
                        extraction_error = processor_result.get("error")
                        extracted = normalize_processor_result_for_storage(processor_result)
                    elif price_extractor:
                        # Compatibility fallback when raw message bytes are unavailable.
                        extracted = price_extractor.extract_prices(email_data)
                        method_used = "gemini_direct"
                        fallback_reason = "missing_raw_bytes"
                    else:
                        extraction_error = "No extraction path available"

                    message_type = processor_result.get("message_type") if raw_bytes else "price_email"

                    if message_type == "tank_levels" and processor_result.get("tank_readings"):
                        save_stats = process_extracted_tank_readings(
                            processor_result,
                            email_subject=email_data.get("subject", ""),
                            return_stats=True,
                        )
                        count = save_stats["saved"]
                        log_entry.processed = True
                        log_entry.prices_extracted = count
                        if extraction_error:
                            log_entry.error = extraction_error[:500]
                        logger.info(
                            "Processed %d tank readings from: %s (method=%s, reason=%s)",
                            count,
                            email_data.get("subject"),
                            method_used,
                            fallback_reason or "-",
                        )
                        processed_count += 1
                    elif extracted and extracted.get("prices"):
                        save_stats = process_extracted_prices(
                            extracted,
                            email_data.get("subject", ""),
                            return_stats=True,
                        )
                        count = save_stats["saved"]
                        log_entry.processed = True
                        log_entry.prices_extracted = count
                        if extraction_error:
                            log_entry.error = extraction_error[:500]
                        logger.info(
                            "Processed %d prices from: %s (method=%s, reason=%s)",
                            count,
                            email_data.get("subject"),
                            method_used,
                            fallback_reason or "-",
                        )
                        processed_count += 1
                    else:
                        log_entry.processed = True
                        log_entry.prices_extracted = 0
                        details = extraction_error or "No prices extracted"
                        if fallback_reason:
                            details = f"{details} | fallback_reason={fallback_reason}"
                        log_entry.error = details[:500]
                        if extraction_error and "Sin precios disponibles en productos/terminales" in extraction_error:
                            logger.info(
                                "No availability in supplier email: %s (method=%s, reason=%s)",
                                email_data.get("subject"),
                                method_used,
                                fallback_reason or "-",
                            )
                        else:
                            logger.info(
                                "No prices in email: %s (method=%s, reason=%s)",
                                email_data.get("subject"),
                                method_used,
                                fallback_reason or "-",
                            )
                        processed_count += 1

                except Exception as e:
                    log_entry.error = str(e)[:500]
                    logger.error("Error extracting prices from '%s': %s",
                                 email_data.get("subject"), e)

                try:
                    db.session.commit()
                except (OperationalError, PendingRollbackError) as exc:
                    db.session.rollback()
                    logger.error(
                        "[EMAIL-CHECK] Trigger=%s | Error guardando resultados del correo '%s': %s",
                        source,
                        email_data.get("subject"),
                        exc,
                    )
                    if check_run:
                        check_run.error = f"SQLite busy while saving email results: {exc}"[:500]
                    break

        except Exception as e:
            db.session.rollback()
            if check_run:
                check_run.error = str(e)[:500]
            logger.error("Email check job failed: %s", e)
        finally:
            if run_email_reader:
                run_email_reader.disconnect()
            if check_run is not None:
                try:
                    check_run.finished_at = datetime.now()
                    check_run.found_emails = found_count
                    check_run.processed_emails = processed_count
                    check_run.skipped_emails = skipped_count
                    db.session.add(check_run)
                    db.session.commit()
                except (OperationalError, PendingRollbackError) as exc:
                    db.session.rollback()
                    logger.warning(
                        "[EMAIL-CHECK] Trigger=%s | No se pudo guardar el cierre del job: %s",
                        source,
                        exc,
                    )
            if background_lock_acquired:
                try:
                    background_db_job_lock.release()
                except RuntimeError:
                    pass
            if email_lock_acquired:
                try:
                    email_check_lock.release()
                except RuntimeError:
                    pass
            logger.info(
                "[EMAIL-CHECK] Trigger=%s | Finished. processed=%d skipped=%d",
                source,
                processed_count,
                skipped_count,
            )


def job_daily_summary():
    """Scheduled job: send daily summary via WhatsApp at 13:30."""
    with app.app_context():
        if not whatsapp or not whatsapp.enabled:
            return

        logger.info("Sending daily WhatsApp summary...")

        today = date.today()
        best_prices = {}

        for product in ("GOA", "GOB", "SP95"):
            entries = (
                PriceEntry.query
                .join(Supplier)
                .filter(PriceEntry.date == today, PriceEntry.product == product)
                .order_by(PriceEntry.base_price.asc())
                .all()
            )
            if entries:
                best_prices[product] = [
                    (e.supplier.name, e.base_price, e.final_price)
                    for e in entries
                ]

        tank_snapshot = _build_tank_level_snapshot()
        tank_levels = {
            product: snapshot["level_liters"]
            for product, snapshot in tank_snapshot.items()
        }

        # Check alerts
        alerts = []
        for product, level in tank_levels.items():
            if level < Config.STOCK_ALERT_THRESHOLD:
                product_names = {"GOA": "Gasóleo A", "GOB": "Gasóleo B", "SP95": "Sin Plomo 95"}
                alerts.append(f"{product_names[product]}: {level:,}L (¡bajo mínimo!)")

        if best_prices:
            whatsapp.send_daily_summary(best_prices, tank_levels, alerts)


def job_cleanup_old_data():
    """Scheduled job: remove data older than 365 days."""
    with app.app_context():
        cutoff = date.today() - timedelta(days=365)
        deleted = PriceEntry.query.filter(PriceEntry.date < cutoff).delete()
        EmailLog.query.filter(EmailLog.created_at < datetime.now() - timedelta(days=30)).delete()
        db.session.commit()
        if deleted:
            logger.info("Cleaned up %d old price entries", deleted)


def start_scheduler():
    """Start the background job scheduler."""
    global scheduler
    scheduler = BackgroundScheduler(timezone="Europe/Madrid")

    # Check emails with configurable cron window.
    scheduler.add_job(
        job_check_emails,
        "cron",
        hour=Config.EMAIL_CHECK_HOURS,
        minute=Config.EMAIL_CHECK_MINUTE,
        kwargs={"trigger_source": "scheduler"},
        id="check_emails",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )

    # Daily summary at 13:30
    scheduler.add_job(
        job_daily_summary,
        "cron",
        hour=13,
        minute=30,
        id="daily_summary",
        replace_existing=True,
    )

    # Cleanup old data weekly on Sunday at 3:00 AM
    scheduler.add_job(
        job_cleanup_old_data,
        "cron",
        day_of_week="sun",
        hour=3,
        id="cleanup",
        replace_existing=True,
    )

    if Config.PROCONSI_DBF_SOURCE_PATH:
        scheduler.add_job(
            lambda: DeliveryImportService().run_import(trigger_source="scheduler"),
            "cron",
            hour=Config.PROCONSI_IMPORT_HOUR,
            minute=Config.PROCONSI_IMPORT_MINUTE,
            id="delivery_import",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )

    scheduler.start()
    logger.info(
        "Scheduler started. Email checks cron hour='%s' minute='%s'",
        Config.EMAIL_CHECK_HOURS,
        Config.EMAIL_CHECK_MINUTE,
    )


# ---------------------------------------------------------------------------
# Web Routes â€” Dashboard
# ---------------------------------------------------------------------------

@app.route("/")
def dashboard():
    """Main dashboard â€” today's price comparison."""
    today = date.today()
    selected_date = request.args.get("date", today.isoformat())
    try:
        display_date = date.fromisoformat(selected_date)
    except ValueError:
        display_date = today

    # Get all prices for the selected date grouped by product
    prices_by_product = {}
    for product in ("GOA", "GOB", "SP95"):
        entries = (
            PriceEntry.query
            .join(Supplier)
            .filter(PriceEntry.date == display_date, PriceEntry.product == product)
            .order_by(PriceEntry.base_price.asc())
            .all()
        )

        prices_list = []
        for e in entries:
            prices_list.append({
                "supplier": {
                    "name": e.supplier.name if e.supplier else "Proveedor",
                    "color": e.supplier.color if e.supplier and e.supplier.color else "#94a3b8"
                },
                "base_price": e.base_price,
                "price_per_liter": e.price_per_liter,
                "price_with_transport": e.price_with_transport,
                "final_price": e.final_price,
                "is_manual": e.is_manual or False,
                "is_best": False
            })

        if prices_list:
            prices_list[0]["is_best"] = True

        prices_by_product[product] = prices_list

    # Get all suppliers for the chart
    suppliers = Supplier.query.filter_by(is_active=True).order_by(Supplier.name).all()

    tank_levels = _build_tank_level_snapshot()

    # Tank capacities
    tank_capacities = {
        "GOA": sum(Config.TANK_GA),
        "GOB": sum(Config.TANK_GB),
        "SP95": sum(Config.TANK_SP95),
    }

    return render_template(
        "index.html",
        prices_by_product=prices_by_product,
        suppliers=suppliers,
        tank_levels=tank_levels,
        tank_capacities=tank_capacities,
        display_date=display_date,
        today=today,
        alert_threshold=Config.STOCK_ALERT_THRESHOLD,
        product_names=Config.PRODUCTS,
    )


@app.route("/history")
def history():
    """Price history page with analytics for a single product."""
    days = int(request.args.get("days", 30))
    product = request.args.get("product", "GOA").upper()
    if product not in Config.PRODUCTS:
        product = "GOA"
    cutoff = date.today() - timedelta(days=days)

    entries = (
        PriceEntry.query
        .join(Supplier)
        .filter(PriceEntry.date >= cutoff, PriceEntry.product == product)
        .order_by(PriceEntry.date.asc(), Supplier.name.asc())
        .all()
    )

    history_data = _build_history_view_model(entries, product, days)

    return render_template(
        "history.html",
        days=days,
        product=product,
        product_names=Config.PRODUCTS,
        history_data=history_data,
        today=date.today(),
    )


def _delivery_dashboard_context():
    last_import = DeliveryImportRun.query.order_by(DeliveryImportRun.started_at.desc()).first()
    pending_review = DeliveryOrder.query.filter_by(is_pending=True, review_state="pending_review").count()
    included_today = DeliveryOrder.query.filter_by(is_pending=True, review_state="included").count()
    routes_today = (
        DeliveryRoutePlan.query
        .filter_by(route_date=date.today())
        .order_by(DeliveryRoutePlan.created_at.desc())
        .all()
    )
    recent_imports = DeliveryImportRun.query.order_by(DeliveryImportRun.started_at.desc()).limit(5).all()
    product_breakdown = []
    for product_code in Config.PRODUCTS:
        product_breakdown.append(
            {
                "product": product_code,
                "label": Config.PRODUCTS.get(product_code, product_code),
                "pending_review": DeliveryOrder.query.filter_by(
                    is_pending=True,
                    review_state="pending_review",
                    product_code=product_code,
                ).count(),
                "included": DeliveryOrder.query.filter_by(
                    is_pending=True,
                    review_state="included",
                    product_code=product_code,
                ).count(),
            }
        )

    return {
        "last_import": last_import,
        "pending_review": pending_review,
        "included_today": included_today,
        "routes_today": routes_today,
        "product_breakdown": product_breakdown,
        "recent_imports": recent_imports,
        "vehicle_count": DeliveryVehicle.query.filter_by(active=True).count(),
        "customer_count": DeliveryCustomer.query.count(),
        "location_count": DeliveryLocation.query.count(),
    }


def _build_delivery_diagnostics_context():
    recent_imports = (
        DeliveryImportRun.query
        .order_by(DeliveryImportRun.started_at.desc())
        .limit(10)
        .all()
    )
    recent_email_runs = (
        EmailCheckRun.query
        .order_by(EmailCheckRun.started_at.desc())
        .limit(10)
        .all()
    )
    pending_geocoding = (
        DeliveryLocation.query
        .filter(
            DeliveryLocation.validation_state.in_(["pending_validation", "rejected"]),
            DeliveryLocation.manual_lat.is_(None),
            DeliveryLocation.manual_lon.is_(None),
        )
        .order_by(DeliveryLocation.updated_at.desc())
        .limit(20)
        .all()
    )
    geocoder = DeliveryGeocodingService(app.config)
    geocoding_items = []
    for location in pending_geocoding:
        order = (
            location.orders
            .filter(DeliveryOrder.is_pending.is_(True))
            .order_by(DeliveryOrder.updated_at.desc())
            .first()
        )
        geocoding_items.append(
            {
                "location": location,
                "order": order,
                "query": geocoder.debug_query(location),
                "learned_match": find_learned_manual_location(
                    location.customer_id,
                    sync_resolved_address_key(location),
                    exclude_location_id=location.id,
                ),
                "library_match": find_learned_library_location(
                    sync_resolved_address_key(location),
                    exclude_location_id=location.id,
                ),
            }
        )

    suspicious_addresses = (
        DeliveryLocation.query
        .filter(
            or_(
                DeliveryLocation.raw_address.ilike("%Ã%"),
                DeliveryLocation.address_line.ilike("CL %"),
                DeliveryLocation.address_line.ilike("AV %"),
                DeliveryLocation.address_line.ilike("CTRA %"),
                DeliveryLocation.address_line.ilike("CR %"),
                DeliveryLocation.address_line.ilike("CM %"),
                DeliveryLocation.address_line.ilike("PG %"),
                DeliveryLocation.address_line.ilike("PS %"),
                DeliveryLocation.address_line.ilike("RD %"),
                DeliveryLocation.address_line.ilike("TR %"),
                DeliveryLocation.address_line.ilike("UR %"),
            )
        )
        .order_by(DeliveryLocation.updated_at.desc())
        .limit(20)
        .all()
    )

    import_errors = [run for run in recent_imports if run.status != "ok" or run.error_message]
    email_errors = [run for run in recent_email_runs if run.error]
    source_counts = {
        "geoapify": DeliveryLocation.query.filter_by(geocode_source="geoapify").count(),
        "manual": DeliveryLocation.query.filter_by(geocode_source="manual").count(),
        "reused_manual": DeliveryLocation.query.filter_by(geocode_source="reused_manual").count(),
        "reused_library": DeliveryLocation.query.filter_by(geocode_source="reused_library").count(),
    }

    return {
        "recent_imports": recent_imports,
        "recent_email_runs": recent_email_runs,
        "geocoding_items": geocoding_items,
        "suspicious_addresses": suspicious_addresses,
        "summary": {
            "pending_validation_count": DeliveryLocation.query.filter_by(validation_state="pending_validation").count(),
            "rejected_count": DeliveryLocation.query.filter_by(validation_state="rejected").count(),
            "missing_coords_count": DeliveryLocation.query.filter(
                or_(DeliveryLocation.lat.is_(None), DeliveryLocation.lon.is_(None))
            ).count(),
            "import_error_count": len(import_errors),
            "email_error_count": len(email_errors),
            "source_counts": source_counts,
        },
    }


def _review_state_for_manual_order(delivery_date, validation_state):
    if delivery_date == date.today() and validation_state in {"auto_validated", "confirmed_manual"}:
        return "included"
    return "pending_review"


def _build_manual_raw_address(street, number, city, province, postal_code):
    address_line = " ".join(part for part in [street, number] if part)
    parts = [address_line, postal_code, city, province, "Espana"]
    return address_line, ", ".join(part for part in parts if part)


def _route_product_names():
    return {**Config.PRODUCTS, "MIXED": "Mixta GOA/GOB"}


def _route_product_label(product_code):
    return _route_product_names().get(product_code, product_code)


def _split_manual_address_line(address_line):
    raw = (address_line or "").strip()
    if not raw:
        return "", ""
    match = re.match(r"^(.*?)(?:\s+(\d+[A-Za-z]?(?:[-/]\d+[A-Za-z]?)?))?$", raw)
    if not match:
        return raw, ""
    street = (match.group(1) or "").strip(" ,")
    number = (match.group(2) or "").strip()
    return street or raw, number


def _apply_manual_location_data(location, street, number, city, province, postal_code):
    address_line, raw_address = _build_manual_raw_address(street, number, city, province, postal_code)
    location.address_line = address_line
    location.raw_address = raw_address
    location.postal_code = postal_code or None
    location.city = city or None
    location.province = province or None
    clear_manual_resolution(location)
    clear_non_manual_resolution(location)
    sync_resolved_address_key(location)
    return location


def _delivery_order_detail_payload(order):
    location = order.location
    customer = order.customer
    return {
        "id": order.id,
        "internal_id": order.id,
        "customer_code": customer.external_customer_code,
        "customer_name": customer.name,
        "phone": customer.phone,
        "external_order_id": order.external_order_id,
        "external_line_id": order.external_line_id,
        "source_type": order.source_type,
        "source_status": order.source_status,
        "is_manual": order.is_manual,
        "review_state": order.review_state,
        "review_reason": order.review_reason,
        "order_date": order.order_date.isoformat() if order.order_date else None,
        "delivery_date": order.delivery_date.isoformat() if order.delivery_date else None,
        "product_code": order.product_code,
        "product_label": Config.PRODUCTS.get(order.product_code, order.product_code),
        "quantity_liters": order.quantity_liters,
        "notes": order.notes,
        "manual_input_address": order.manual_input_address,
        "raw_address": location.raw_address,
        "matched_address": location.matched_address,
        "postal_code": location.postal_code,
        "city": location.city,
        "province": location.province,
        "lat": location.lat,
        "lon": location.lon,
        "manual_lat": location.manual_lat,
        "manual_lon": location.manual_lon,
        "manual_label": location.manual_label,
        "resolved_address_key": location.resolved_address_key,
        "validation_state": location.validation_state,
        "validation_notes": location.validation_notes,
        "geocode_status": location.geocode_status,
        "geocode_source": location.geocode_source,
        "geocode_confidence": location.geocode_confidence,
        "raw_payload_json": order.raw_payload_json,
    }


@app.route("/orders")
def orders_page():
    """Delivery routing and order review page."""
    product = (request.args.get("product") or "").strip().upper()
    review_state = (request.args.get("state") or "").strip().lower()
    search = (request.args.get("search") or "").strip().lower()
    coords = (request.args.get("coords") or "").strip().lower()
    validation = (request.args.get("validation") or "").strip().lower()

    base_query = DeliveryOrder.query.filter_by(is_pending=True).join(DeliveryCustomer).join(DeliveryLocation)
    if product:
        base_query = base_query.filter(DeliveryOrder.product_code == product)
    if search:
        base_query = base_query.filter(
            or_(
                DeliveryCustomer.name.ilike(f"%{search}%"),
                DeliveryLocation.raw_address.ilike(f"%{search}%"),
            )
        )
    if coords == "missing":
        base_query = base_query.filter(or_(DeliveryLocation.lat.is_(None), DeliveryLocation.lon.is_(None)))
    elif coords == "ok":
        base_query = base_query.filter(DeliveryLocation.lat.isnot(None), DeliveryLocation.lon.isnot(None))
    if validation:
        base_query = base_query.filter(DeliveryLocation.validation_state == validation)

    included_query = base_query.filter(DeliveryOrder.review_state == "included")
    other_query = base_query.filter(DeliveryOrder.review_state != "included")
    if review_state:
        if review_state == "included":
            other_query = other_query.filter(db.text("1=0"))
        else:
            other_query = other_query.filter(DeliveryOrder.review_state == review_state)
            included_query = included_query.filter(db.text("1=0"))

    ordering = (
        DeliveryOrder.delivery_date.is_(None),
        DeliveryOrder.delivery_date.asc(),
        DeliveryOrder.created_at.desc(),
    )
    included_orders = included_query.order_by(*ordering).all()
    other_orders = other_query.order_by(*ordering).all()
    for collection in (included_orders, other_orders):
        for order in collection:
            street, number = _split_manual_address_line(order.location.address_line)
            order.ui_street = street
            order.ui_number = number
    vehicles = DeliveryVehicle.query.filter_by(active=True).order_by(DeliveryVehicle.name.asc()).all()
    page_stats = _delivery_dashboard_context()
    return render_template(
        "orders.html",
        included_orders=included_orders,
        other_orders=other_orders,
        vehicles=vehicles,
        filters={
            "product": product,
            "state": review_state,
            "search": search,
            "coords": coords,
            "validation": validation,
        },
        pending_address_validation=DeliveryOrder.query.join(DeliveryLocation).filter(
            DeliveryLocation.validation_state == "pending_validation",
            DeliveryOrder.is_pending.is_(True),
            DeliveryOrder.review_state == "included",
        )
        .order_by(DeliveryLocation.updated_at.desc())
        .limit(10)
        .all(),
        recent_routes=page_stats["routes_today"],
        recent_imports=page_stats["recent_imports"],
        last_import=page_stats["last_import"],
        pending_review=page_stats["pending_review"],
        included_today=page_stats["included_today"],
        product_breakdown=page_stats["product_breakdown"],
        vehicle_count=page_stats["vehicle_count"],
        customer_count=page_stats["customer_count"],
        location_count=page_stats["location_count"],
        product_names=Config.PRODUCTS,
        route_product_names=_route_product_names(),
        today=date.today(),
    )


@app.route("/orders/routes/<int:route_id>")
def delivery_route_detail(route_id):
    """Detail page for a calculated delivery route."""
    route_plan = DeliveryRoutePlan.query.get_or_404(route_id)
    segments = build_delivery_segments(route_plan)
    ordered_stops = list(route_plan.route_stops)
    messages = list(route_plan.messages.order_by(DeliveryRouteMessage.id.desc()).all())
    delivery_orders = [stop.order for stop in ordered_stops if stop.stop_type == "delivery" and stop.order is not None]
    gas_centers = DeliveryGasCenter.query.filter_by(is_active=True).order_by(DeliveryGasCenter.code.asc()).all()
    reference_route = None
    if delivery_orders:
        base_point = PointRef(
            key="base",
            label=route_plan.vehicle.start_name,
            lat=route_plan.vehicle.start_lat,
            lon=route_plan.vehicle.start_lon,
        )
        reference_route = build_reference_route(
            base_point=base_point,
            orders=delivery_orders,
            gas_centers=gas_centers,
            vehicle=route_plan.vehicle,
            provider=Config.ROUTING_PROVIDER,
            api_key=Config.ORS_API_KEY,
        )
    route_diagnostics = {
        "algorithm": route_plan.algorithm_version,
        "total_km": route_plan.total_km,
        "reference_total_km": reference_route["total_km"] if reference_route else None,
        "reference_total_refuels": reference_route["total_refuels"] if reference_route else None,
        "reference_order_labels": reference_route["order_labels"] if reference_route else [],
        "km_saved_vs_reference": round((reference_route["total_km"] - route_plan.total_km), 3) if reference_route else None,
        "matches_reference": (
            abs((reference_route["total_km"] or 0) - (route_plan.total_km or 0)) < 0.001
            if reference_route
            else None
        ),
    }
    map_stops = [
        {
            "order": stop.stop_order,
            "type": stop.stop_type,
            "label": stop.label,
            "product_code": stop.product_code,
            "product_label": _route_product_label(stop.product_code) if stop.product_code else None,
            "lat": stop.lat,
            "lon": stop.lon,
            "liters": stop.demand_liters,
            "distance_km": stop.distance_from_prev_km or 0,
            "remaining_detail_before": stop.remaining_detail_before,
            "remaining_detail_after": stop.remaining_detail_after,
            "address": (
                stop.order.location.raw_address
                if stop.order is not None and stop.order.location is not None
                else (stop.gas_center.address if stop.gas_center is not None else route_plan.vehicle.start_name)
            ),
        }
        for stop in ordered_stops
    ]
    return render_template(
        "delivery_route_detail.html",
        route_plan=route_plan,
        segments=segments,
        ordered_stops=ordered_stops,
        messages=messages,
        route_diagnostics=route_diagnostics,
        map_stops=map_stops,
        product_names=Config.PRODUCTS,
        route_product_label=_route_product_label(route_plan.product_code),
        route_product_names=_route_product_names(),
        today=date.today(),
    )


@app.route("/orders/settings")
def delivery_settings_page():
    """Settings page for the delivery module."""
    return render_template(
        "delivery_settings.html",
        config_view={
            "dbf_source": Config.PROCONSI_DBF_SOURCE_PATH,
            "dbf_table": Config.PROCONSI_DBF_TABLE_NAME,
            "snapshot_dir": Config.PROCONSI_SNAPSHOT_DIR,
            "routing_provider": Config.ROUTING_PROVIDER,
            "maps_chunk": Config.ROUTE_MAX_STOPS_PER_MAPS_LINK,
            "whatsapp_configured": bool(Config.WHATSAPP_PHONE and Config.WHATSAPP_API_KEY),
        },
        gas_centers=DeliveryGasCenter.query.order_by(DeliveryGasCenter.code.asc()).all(),
        vehicles=DeliveryVehicle.query.order_by(DeliveryVehicle.name.asc()).all(),
        product_names=Config.PRODUCTS,
        route_product_names=_route_product_names(),
        today=date.today(),
    )


@app.route("/diagnostics")
def diagnostics_page():
    """Operational diagnostics page for imports, geocoding and email checks."""
    return render_template(
        "diagnostics.html",
        diagnostics=_build_delivery_diagnostics_context(),
        product_names=Config.PRODUCTS,
        today=date.today(),
    )


@app.route("/api/orders/settings/diagnostics", methods=["POST"])
def api_delivery_settings_diagnostics():
    """Run a manual diagnostics pass for the Proconsi source."""
    try:
        diagnostics = DeliveryDiagnosticsService(app.config).run_proconsi_diagnostics()
        return jsonify(diagnostics), (200 if diagnostics.get("ok") else 400)
    except Exception as exc:
        logger.exception("Fallo ejecutando diagnostico Proconsi")
        return jsonify(
            {
                "ok": False,
                "summary": "No se pudo ejecutar el diagnostico.",
                "checks": [
                    {
                        "code": "PROCONSI_DIAGNOSTIC_CRASH",
                        "label": "Diagnostico Proconsi",
                        "status": "error",
                        "detail": str(exc),
                        "extra": {},
                    }
                ],
            }
        ), 500


@app.route("/suppliers")
def suppliers_page():
    """Suppliers management page."""
    suppliers = Supplier.query.order_by(Supplier.name).all()
    return render_template("suppliers.html", suppliers=suppliers, today=date.today())


@app.route("/emails")
def emails_page():
    """Email processing log."""
    today_value = date.today()
    day_start = datetime.combine(today_value, datetime.min.time())
    day_end = day_start + timedelta(days=1)
    received_col = db.func.coalesce(EmailLog.date_received, EmailLog.created_at)

    logs = (
        EmailLog.query
        .order_by(received_col.desc(), EmailLog.id.desc())
        .limit(200)
        .all()
    )
    last_check = (
        EmailCheckRun.query
        .order_by(EmailCheckRun.started_at.desc())
        .first()
    )
    daily_totals_row = (
        db.session.query(
            db.func.count(EmailLog.id),
            db.func.coalesce(
                db.func.sum(
                    db.case(
                        (EmailLog.error.like("Descartado:%"), 1),
                        else_=0,
                    )
                ),
                0,
            ),
        )
        .filter(received_col >= day_start, received_col < day_end)
        .first()
    )
    total_found = int(daily_totals_row[0] or 0)
    total_skipped = int(daily_totals_row[1] or 0)
    daily_totals = {
        "found": total_found,
        "processed": max(total_found - total_skipped, 0),
        "skipped": total_skipped,
    }
    return render_template(
        "emails.html",
        logs=logs,
        last_check=last_check,
        daily_totals=daily_totals,
        today=today_value,
    )


# ---------------------------------------------------------------------------
# API Routes
# ---------------------------------------------------------------------------

@app.route("/api/prices/today")
def api_prices_today():
    """API: Get today's prices."""
    today = date.today()
    entries = (
        PriceEntry.query
        .join(Supplier)
        .filter(PriceEntry.date == today)
        .order_by(PriceEntry.product, PriceEntry.base_price.asc())
        .all()
    )
    result = {}
    for e in entries:
        if e.product not in result:
            result[e.product] = []
        result[e.product].append({
            "supplier": e.supplier.name,
            "supplier_color": e.supplier.color,
            "base_price_m3": e.base_price,
            "price_per_liter": e.price_per_liter,
            "final_price": e.final_price,
        })
    return jsonify(result)


@app.route("/api/prices/history")
def api_prices_history():
    """API: Get history analytics used by the redesigned history page."""
    days = int(request.args.get("days", 30))
    product = request.args.get("product", "GOA").upper()
    if product not in Config.PRODUCTS:
        product = "GOA"
    cutoff = date.today() - timedelta(days=days)

    entries = (
        PriceEntry.query
        .join(Supplier)
        .filter(PriceEntry.date >= cutoff, PriceEntry.product == product)
        .order_by(PriceEntry.date.asc(), Supplier.name.asc())
        .all()
    )

    return jsonify(_build_history_view_model(entries, product, days))


@app.route("/api/export/prices")
def api_export_prices():
    """API: Export filtered price history to Excel (.xlsx)."""
    days = int(request.args.get("days", 30))
    product = request.args.get("product", "GOA").upper()
    if product not in Config.PRODUCTS:
        product = "GOA"
    cutoff = date.today() - timedelta(days=days)

    entries = (
        PriceEntry.query
        .join(Supplier)
        .filter(PriceEntry.date >= cutoff, PriceEntry.product == product)
        .order_by(PriceEntry.date.asc(), Supplier.name.asc())
        .all()
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "Historial"

    headers = [
        "Fecha",
        "Proveedor",
        "Producto",
        "Precio base (EUR/m3)",
        "EUR/litro",
        "Precio con transporte",
        "Precio final (IVA)",
        "Origen",
    ]
    ws.append(headers)

    for entry in entries:
        ws.append([
            entry.date.strftime("%d/%m/%Y") if entry.date else "",
            entry.supplier.name if entry.supplier else "",
            Config.PRODUCTS.get(entry.product, entry.product),
            float(entry.base_price or 0.0),
            float(entry.price_per_liter or 0.0),
            float(entry.price_with_transport or 0.0),
            float(entry.final_price or 0.0),
            "Manual" if entry.is_manual else "Email",
        ])

    # Basic formatting for readability
    widths = [14, 24, 18, 22, 12, 22, 20, 12]
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[chr(64 + idx)].width = width

    if ws.max_row > 1:
        for row in ws.iter_rows(min_row=2, min_col=4, max_col=7, max_row=ws.max_row):
            for cell in row:
                cell.number_format = "0.00000"

    output = BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"historial_precios_{product}_{date.today().isoformat()}.xlsx"
    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.route("/api/prices/manual", methods=["POST"])
def api_add_manual_price():
    """API: Manually add a price entry."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    supplier = get_or_create_supplier(data["supplier"])
    entry_date = date.fromisoformat(data.get("date", date.today().isoformat()))

    # Check duplicate
    existing = PriceEntry.query.filter_by(
        supplier_id=supplier.id,
        date=entry_date,
        product=data["product"],
    ).first()

    if existing:
        existing.base_price = float(data["price_m3"])
        existing.calculate_prices(
            Config.TRANSPORT_COST_PER_LITER,
            Config.FUEL_VAT_RATE,
            Config.TRANSPORT_VAT_RATE,
        )
        existing.is_manual = True
        existing.iva = Config.FUEL_VAT_RATE
    else:
        entry = PriceEntry(
            supplier_id=supplier.id,
            date=entry_date,
            product=data["product"],
            base_price=float(data["price_m3"]),
            is_manual=True,
            iva=Config.FUEL_VAT_RATE,
        )
        entry.calculate_prices(
            Config.TRANSPORT_COST_PER_LITER,
            Config.FUEL_VAT_RATE,
            Config.TRANSPORT_VAT_RATE,
        )
        db.session.add(entry)

    db.session.commit()
    return jsonify({"success": True})


@app.route("/api/tanks", methods=["POST"])
def api_update_tank():
    """API: Update tank level."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    level = TankLevel(
        date=date.fromisoformat(data.get("date", date.today().isoformat())),
        product=data["product"],
        tank_number=data.get("tank_number", 1),
        level_liters=int(data["level_liters"]),
        level_mm=int(round(float(data["level_mm"]))) if data.get("level_mm") is not None else None,
        water_level=data.get("water_level"),
        water_volume=data.get("water_volume"),
        fuel_temperature=data.get("fuel_temperature"),
        measured_at=datetime.fromisoformat(data["measured_at"]) if data.get("measured_at") else None,
        source=data.get("source", "manual"),
        station_name=data.get("station_name"),
        raw_payload=data.get("raw_payload"),
    )
    db.session.add(level)
    db.session.commit()

    # Check for stock alert
    if int(data["level_liters"]) < Config.STOCK_ALERT_THRESHOLD and whatsapp:
        whatsapp.send_stock_alert(
            data["product"],
            int(data["level_liters"]),
            Config.STOCK_ALERT_THRESHOLD,
        )

    return jsonify({"success": True})


@app.route("/api/import/proconsi/run", methods=["POST"])
def api_run_delivery_import():
    """API: import pending delivery orders from Proconsi."""
    try:
        import_run = DeliveryImportService().run_import(trigger_source="manual")
    except RuntimeError as exc:
        return jsonify({"success": False, "error": str(exc)}), 409
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    return jsonify(
        {
            "success": True,
            "import_run_id": import_run.id,
            "rows_read": import_run.rows_read,
            "rows_imported": import_run.rows_imported,
            "rows_updated": import_run.rows_updated,
            "rows_deactivated": getattr(import_run, "rows_deactivated", 0),
        }
    )


@app.route("/api/orders", methods=["POST"])
def api_create_delivery_order():
    """API: create a manual delivery order."""
    data = request.get_json(silent=True) or {}
    customer_name = (data.get("customer_name") or "").strip()
    street = (data.get("street") or "").strip()
    number = (data.get("number") or "").strip()
    city = (data.get("city") or "").strip()
    province = (data.get("province") or "").strip()
    postal_code = (data.get("postal_code") or "").strip()
    product_code = (data.get("product_code") or "").strip().upper()
    quantity_liters = int(data.get("quantity_liters") or 0)

    if not customer_name or not street or not city or not province or product_code not in Config.PRODUCTS or quantity_liters <= 0:
        return jsonify({"success": False, "error": "customer_name, street, city, province, product_code y quantity_liters son obligatorios"}), 400

    _address_line, raw_address = _build_manual_raw_address(street, number, city, province, postal_code)

    customer = DeliveryCustomer.query.filter_by(name=customer_name).first()
    if not customer:
        customer = DeliveryCustomer(name=customer_name, phone=(data.get("phone") or "").strip() or None)
        db.session.add(customer)
        db.session.flush()
    else:
        customer.phone = (data.get("phone") or "").strip() or customer.phone

    location = DeliveryLocation.query.filter_by(customer_id=customer.id, raw_address=raw_address).first()
    if not location:
        location = DeliveryLocation(customer_id=customer.id)
        db.session.add(location)
        db.session.flush()
    _apply_manual_location_data(location, street, number, city, province, postal_code)
    from services.delivery_geocoding_service import DeliveryGeocodingService
    DeliveryGeocodingService().resolve_location(location)

    delivery_date = date.fromisoformat(data.get("delivery_date") or date.today().isoformat())
    review_state = _review_state_for_manual_order(delivery_date, location.validation_state)
    order = DeliveryOrder(
        customer_id=customer.id,
        location_id=location.id,
        source_type="manual",
        is_manual=True,
        source_status="MANUAL",
        delivery_date=delivery_date,
        order_date=date.today(),
        product_code=product_code,
        quantity_liters=quantity_liters,
        is_pending=True,
        candidate_for_routing=True,
        review_state=review_state,
        review_reason="manual_hoy" if review_state == "included" else None,
        reviewed_at=datetime.utcnow() if review_state == "included" else None,
        reviewed_by="manual" if review_state == "included" else None,
        manual_input_address=raw_address,
        notes=(data.get("notes") or "").strip() or None,
    )
    db.session.add(order)
    db.session.commit()
    return jsonify({"success": True, "order_id": order.id, "review_state": order.review_state})


@app.route("/api/orders/<int:order_id>", methods=["PUT"])
def api_update_delivery_order(order_id):
    """API: update a manual delivery order."""
    data = request.get_json(silent=True) or {}
    order = DeliveryOrder.query.get_or_404(order_id)
    if not order.is_manual:
        return jsonify({"success": False, "error": "Solo se pueden editar pedidos manuales"}), 400

    customer_name = (data.get("customer_name") or order.customer.name).strip()
    street = (data.get("street") or order.location.address_line or "").strip()
    number = (data.get("number") or "").strip()
    city = (data.get("city") or order.location.city or "").strip()
    province = (data.get("province") or order.location.province or "").strip()
    postal_code = (data.get("postal_code") or order.location.postal_code or "").strip()
    product_code = (data.get("product_code") or order.product_code).strip().upper()
    quantity_liters = int(data.get("quantity_liters") or order.quantity_liters)
    if not customer_name or not street or not city or not province or product_code not in Config.PRODUCTS or quantity_liters <= 0:
        return jsonify({"success": False, "error": "Datos de pedido manual no validos"}), 400

    _address_line, raw_address = _build_manual_raw_address(street, number, city, province, postal_code)

    order.customer.name = customer_name
    order.customer.phone = (data.get("phone") or order.customer.phone or "").strip() or None
    _apply_manual_location_data(order.location, street, number, city, province, postal_code)
    from services.delivery_geocoding_service import DeliveryGeocodingService
    DeliveryGeocodingService().resolve_location(order.location)

    order.product_code = product_code
    order.quantity_liters = quantity_liters
    order.delivery_date = date.fromisoformat(data.get("delivery_date") or (order.delivery_date or date.today()).isoformat())
    order.manual_input_address = raw_address
    order.notes = (data.get("notes") or "").strip() or None
    order.review_state = _review_state_for_manual_order(order.delivery_date, order.location.validation_state)
    order.review_reason = "manual_hoy" if order.review_state == "included" else None
    order.reviewed_at = datetime.utcnow() if order.review_state == "included" else None
    order.reviewed_by = "manual" if order.review_state == "included" else None
    db.session.commit()
    return jsonify({"success": True, "review_state": order.review_state})


@app.route("/api/orders/<int:order_id>/detail", methods=["GET"])
def api_delivery_order_detail(order_id):
    """API: return full detail for one delivery order."""
    order = DeliveryOrder.query.get_or_404(order_id)
    return jsonify({"success": True, "order": _delivery_order_detail_payload(order)})


@app.route("/api/orders/review", methods=["POST"])
def api_review_delivery_orders():
    """API: bulk review include/exclude for delivery orders."""
    data = request.get_json(silent=True) or {}
    order_ids = data.get("order_ids") or []
    review_state = (data.get("review_state") or "").strip()
    review_reason = (data.get("review_reason") or "").strip() or None
    reviewed_by = (data.get("reviewed_by") or "oficina").strip()

    if review_state not in {"included", "excluded", "pending_review"}:
        return jsonify({"success": False, "error": "review_state invalido"}), 400
    if not order_ids:
        return jsonify({"success": False, "error": "No se han recibido pedidos"}), 400

    updated = 0
    for order in DeliveryOrder.query.filter(DeliveryOrder.id.in_(order_ids)).all():
        order.review_state = review_state
        order.review_reason = review_reason
        order.reviewed_by = reviewed_by
        order.reviewed_at = datetime.utcnow()
        if review_state in {"included", "pending_review"} and order.location.validation_state == "rejected":
            order.location.validation_state = "pending_validation"
            order.location.validation_notes = None
        updated += 1
    db.session.commit()
    return jsonify({"success": True, "updated": updated})


@app.route("/api/orders/<int:order_id>/address-validation", methods=["PUT"])
def api_validate_delivery_address(order_id):
    """API: validate or reject a matched address for a delivery order."""
    data = request.get_json(silent=True) or {}
    validation_state = (data.get("validation_state") or "").strip()
    order = DeliveryOrder.query.get_or_404(order_id)
    if validation_state not in {"confirmed_manual", "rejected"}:
        return jsonify({"success": False, "error": "validation_state invalido"}), 400
    if order.review_state != "included":
        return jsonify({"success": False, "error": "Primero incluye el pedido en la ruta de hoy antes de validar su direccion"}), 400
    if validation_state == "confirmed_manual" and (order.location.lat is None or order.location.lon is None):
        return jsonify({"success": False, "error": "No se puede confirmar una direccion sin coordenadas"}), 400

    order.location.validation_state = validation_state
    order.location.validation_notes = (data.get("validation_notes") or "").strip() or None
    if validation_state == "confirmed_manual":
        apply_manual_resolution(
            order.location,
            order.location.lat,
            order.location.lon,
            label=order.location.matched_address or order.location.raw_address,
            source="manual",
        )
    if validation_state == "confirmed_manual" and order.is_manual:
        order.review_state = _review_state_for_manual_order(order.delivery_date, validation_state)
        if order.review_state == "included":
            order.review_reason = "direccion_confirmada"
            order.reviewed_at = datetime.utcnow()
            order.reviewed_by = "oficina"
    elif validation_state == "rejected":
        clear_learned_manual_locations(order.location.customer_id, sync_resolved_address_key(order.location))
        order.review_state = "pending_review"
        order.review_reason = "direccion_rechazada"
    db.session.commit()
    return jsonify({"success": True, "review_state": order.review_state})


@app.route("/api/orders/<int:order_id>/address-validation/manual-location", methods=["POST"])
def api_set_delivery_manual_location(order_id):
    """API: save a manually adjusted location from the map."""
    data = request.get_json(silent=True) or {}
    order = DeliveryOrder.query.get_or_404(order_id)
    if order.review_state != "included":
        return jsonify({"success": False, "error": "Primero incluye el pedido en la ruta de hoy antes de fijar su ubicacion"}), 400

    try:
        lat = float(data.get("lat"))
        lon = float(data.get("lon"))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "lat y lon son obligatorios"}), 400

    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return jsonify({"success": False, "error": "Coordenadas fuera de rango"}), 400

    label = (data.get("label") or "").strip() or order.location.matched_address or order.location.raw_address
    apply_manual_resolution(order.location, lat, lon, label=label, source="manual")
    if order.is_manual:
        order.review_state = _review_state_for_manual_order(order.delivery_date, order.location.validation_state)
        if order.review_state == "included":
            order.review_reason = "direccion_confirmada"
            order.reviewed_at = datetime.utcnow()
            order.reviewed_by = "oficina"
    db.session.commit()
    return jsonify(
        {
            "success": True,
            "validation_state": order.location.validation_state,
            "geocode_source": order.location.geocode_source,
            "matched_address": order.location.matched_address,
            "lat": order.location.lat,
            "lon": order.location.lon,
        }
    )


@app.route("/api/orders/<int:order_id>/address-validation/manual-location/search", methods=["POST"])
def api_search_delivery_manual_location(order_id):
    """API: fetch a geocoding suggestion to help position the map."""
    data = request.get_json(silent=True) or {}
    order = DeliveryOrder.query.get_or_404(order_id)
    if order.review_state != "included":
        return jsonify({"success": False, "error": "Primero incluye el pedido en la ruta de hoy antes de buscar su ubicacion"}), 400

    search_text = (data.get("query") or "").strip()
    geocoder = DeliveryGeocodingService(app.config)
    result = geocoder.preview_address(order.location, search_text)
    if not result:
        return jsonify({"success": False, "error": "No se encontro una sugerencia util para esa direccion"}), 404
    return jsonify(
        {
            "success": True,
            "result": {
                "lat": result["lat"],
                "lon": result["lon"],
                "label": result.get("display_name"),
            },
            "provider": geocoder.debug_provider(),
        }
    )


@app.route("/api/orders/<int:order_id>/address-validation/reopen", methods=["POST"])
def api_reopen_delivery_address_validation(order_id):
    """API: reopen a previously rejected address validation."""
    order = DeliveryOrder.query.get_or_404(order_id)
    order.location.validation_state = "pending_validation"
    order.location.validation_notes = None
    if order.review_state == "excluded":
        order.review_state = "pending_review"
        order.review_reason = "validacion_reabierta"
        order.reviewed_at = datetime.utcnow()
        order.reviewed_by = "oficina"
    db.session.commit()
    return jsonify(
        {
            "success": True,
            "review_state": order.review_state,
            "validation_state": order.location.validation_state,
        }
    )


@app.route("/api/orders/address-validation/retry", methods=["POST"])
def api_retry_delivery_address_suggestions():
    """API: re-run geocoding suggestions for pending delivery addresses."""
    from services.delivery_geocoding_service import DeliveryGeocodingService

    data = request.get_json(silent=True) or {}
    limit = max(1, min(int(data.get("limit") or 10), 100))
    candidate_orders = (
        DeliveryOrder.query
        .join(DeliveryLocation)
        .filter(
            DeliveryOrder.is_pending.is_(True),
            DeliveryOrder.review_state == "included",
            DeliveryLocation.validation_state == "pending_validation",
        )
        .order_by(
            DeliveryOrder.delivery_date.is_(None),
            DeliveryOrder.delivery_date.asc(),
            DeliveryOrder.created_at.asc(),
        )
        .limit(limit * 5)
    )
    orders = []
    seen_location_ids = set()
    for order in candidate_orders.all():
        if order.location_id in seen_location_ids:
            continue
        seen_location_ids.add(order.location_id)
        orders.append(order)
        if len(orders) >= limit:
            break
    geocoder = DeliveryGeocodingService()
    processed = 0
    matched = 0
    auto_validated = 0
    rate_limited = 0
    failed = 0

    for order in orders:
        try:
            before_match = order.location.matched_address
            before_validation = order.location.validation_state
            query = geocoder.debug_query(order.location)
            provider = geocoder.debug_provider()
            geocoder.resolve_location(order.location)
            processed += 1
            app.logger.info(
                "[ADDR-RETRY] order=%s location=%s provider=%s query=%r status=%s validation=%s confidence=%s matched=%r notes=%r",
                order.id,
                order.location_id,
                provider,
                query,
                order.location.geocode_status,
                order.location.validation_state,
                order.location.geocode_confidence,
                order.location.matched_address,
                order.location.validation_notes,
            )
            if order.location.validation_notes == "Rate limited; reintenta mas tarde":
                rate_limited += 1
                db.session.commit()
                break
            if order.location.matched_address and order.location.matched_address != before_match:
                matched += 1
            if order.location.validation_state == "auto_validated" and before_validation != "auto_validated":
                auto_validated += 1
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            failed += 1
            app.logger.warning("Reintento de geocodificacion fallido para pedido %s: %s", order.id, exc)
            if order.location:
                order.location.validation_state = "pending_validation"
                order.location.validation_notes = "Error al reintentar geocodificacion"
                db.session.commit()
    app.logger.info(
        "[ADDR-RETRY] resumen provider=%s processed=%s matched=%s auto_validated=%s rate_limited=%s failed=%s",
        geocoder.debug_provider(),
        processed,
        matched,
        auto_validated,
        rate_limited,
        failed,
    )
    return jsonify(
        {
            "success": True,
            "processed": processed,
            "matched": matched,
            "auto_validated": auto_validated,
            "rate_limited": rate_limited,
            "failed": failed,
        }
    )


@app.route("/api/routes/calculate", methods=["POST"])
def api_calculate_delivery_route():
    """API: calculate a delivery route."""
    data = request.get_json(silent=True) or {}
    route_date = date.fromisoformat(data.get("route_date") or date.today().isoformat())
    product_code = (data.get("product_code") or "").strip().upper()
    vehicle_id = int(data.get("vehicle_id") or 0)
    vehicle = DeliveryVehicle.query.get(vehicle_id) if vehicle_id else None
    if vehicle and vehicle.is_multi_product_vehicle():
        product_code = "MIXED"
    if not product_code or not vehicle_id:
        return jsonify({"success": False, "error": "product_code y vehicle_id son obligatorios"}), 400
    selection_errors = validate_route_selection(product_code, vehicle)
    if selection_errors:
        return jsonify({"success": False, "error": " ".join(selection_errors)}), 400

    try:
        route_plan = DeliveryRoutingService().calculate(route_date=route_date, product_code=product_code, vehicle_id=vehicle_id)
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    return jsonify(
        {
            "success": True,
            "route_plan_id": route_plan.id,
            "total_km": route_plan.total_km,
            "total_deliveries": route_plan.total_deliveries,
            "total_refuels": route_plan.total_refuels,
            "redirect_url": url_for("delivery_route_detail", route_id=route_plan.id),
        }
    )


@app.route("/api/routes/<int:route_id>/send-whatsapp", methods=["POST"])
def api_send_delivery_route(route_id):
    """API: send route messages to the driver."""
    route_plan = DeliveryRoutePlan.query.get_or_404(route_id)
    ok, messages = delivery_whatsapp.send_route_plan(route_plan)
    return jsonify({"success": ok, "message_count": len(messages)})


@app.route("/api/routes/<int:route_id>/segments", methods=["GET"])
def api_delivery_route_segments(route_id):
    """API: expose chunked Google Maps links for one route."""
    route_plan = DeliveryRoutePlan.query.get_or_404(route_id)
    segments = build_delivery_segments(route_plan)
    return jsonify(
        {
            "success": True,
            "segments": [
                {
                    "segment_id": segment["segment_id"],
                    "delivery_count": segment["delivery_count"],
                    "link": segment["link"],
                    "stops": [stop.label for stop in segment["stops"]],
                }
                for segment in segments
            ],
        }
    )


@app.route("/orders/routes/<int:route_id>/send", methods=["POST"])
def post_send_delivery_route(route_id):
    """Form endpoint to send a calculated route to the driver."""
    route_plan = DeliveryRoutePlan.query.get_or_404(route_id)
    ok, _messages = delivery_whatsapp.send_route_plan(route_plan)
    return redirect(url_for("delivery_route_detail", route_id=route_id, sent="1" if ok else "0"))


@app.route("/api/imap/folders", methods=["GET"])
def api_imap_folders():
    """API: Detailed IMAP folder diagnostic — lists folders and tests SELECT on each."""
    if not Config.EMAIL_PASSWORD:
        return jsonify({"error": "Email no configurado en .env"}), 400

    import imaplib as _imap
    from datetime import date as _date

    try:
        conn = _imap.IMAP4_SSL(Config.IMAP_SERVER, Config.IMAP_PORT, timeout=Config.IMAP_SOCKET_TIMEOUT_SECONDS)
        conn.login(Config.EMAIL_ADDRESS, Config.EMAIL_PASSWORD)
    except Exception as e:
        return jsonify({"error": f"Conexión IMAP fallida: {e}"}), 503

    # List all folders
    from email_reader import EmailReader as _ER
    reader = _ER(Config.IMAP_SERVER, Config.IMAP_PORT,
                 Config.EMAIL_ADDRESS, Config.EMAIL_PASSWORD,
                 timeout_seconds=Config.IMAP_SOCKET_TIMEOUT_SECONDS,
                 max_runtime_seconds=Config.EMAIL_CHECK_MAX_RUNTIME_SECONDS)
    reader.connection = conn
    folders = reader._list_mailboxes()

    # Test SELECT on each folder
    active_set = set(Config.IMAP_FOLDERS)
    today_str = _date.today().strftime("%d-%b-%Y")
    result = []
    for f in folders:
        # Quote if the name has spaces
        imap_arg = f'"{f}"' if (" " in f and not f.startswith('"')) else f
        sel_status, sel_data = conn.select(imap_arg)
        count_today = 0
        select_ok = sel_status == "OK"
        if select_ok:
            _, ids = conn.search(None, f'(SINCE "{today_str}")')
            count_today = len(ids[0].split()) if ids and ids[0] else 0
        result.append({
            "name": f,
            "imap_arg": imap_arg,
            "select_ok": select_ok,
            "select_response": (sel_data[0].decode() if sel_data and isinstance(sel_data[0], bytes) else str(sel_data)),
            "emails_since_today": count_today,
            "active": f in active_set,
        })

    conn.logout()
    return jsonify({
        "currently_scanning": Config.IMAP_FOLDERS,
        "folders": result,
    })


@app.route("/api/check-emails", methods=["POST"])
def api_trigger_email_check():
    """API: Manually trigger email check with optional since_date."""
    if email_check_lock.locked():
        return jsonify({
            "success": False,
            "message": "Email check already running. Wait for it to finish.",
        }), 409

    data = request.get_json(silent=True) or {}
    since_override = None
    since_date_str = data.get("since_date")  # Formato esperado: "YYYY-MM-DD"
    if since_date_str:
        try:
            since_override = datetime.combine(
                date.fromisoformat(since_date_str),
                datetime.min.time(),  # 00:00:00 de ese día
            )
        except (ValueError, TypeError):
            return jsonify({"error": f"Formato de fecha inválido: {since_date_str}"}), 400

    job_check_emails(trigger_source="manual", since_override=since_override)
    return jsonify({"success": True, "message": "Email check completed"})


@app.route("/api/send-summary", methods=["POST"])
def api_trigger_summary():
    """API: Manually trigger WhatsApp summary."""
    job_daily_summary()
    return jsonify({"success": True, "message": "Summary sent"})


@app.route("/api/suppliers", methods=["POST"])
def api_add_supplier():
    """API: Add a new supplier."""
    data = request.get_json()
    if not data or not data.get("name"):
        return jsonify({"error": "Name required"}), 400

    existing = Supplier.query.filter_by(name=data["name"].strip()).first()
    if existing:
        return jsonify({"error": "Supplier already exists"}), 409

    supplier = Supplier(
        name=data["name"].strip(),
        email_identifier=data.get("email_identifier", ""),
        color=data.get("color", "#6366f1"),
        notes=data.get("notes", ""),
    )
    db.session.add(supplier)
    db.session.commit()
    return jsonify({"success": True, "id": supplier.id})


@app.route("/api/suppliers/<int:supplier_id>", methods=["PUT"])
def api_update_supplier(supplier_id):
    """API: Update a supplier."""
    data = request.get_json()
    supplier = Supplier.query.get_or_404(supplier_id)

    if "name" in data:
        supplier.name = data["name"]
    if "email_identifier" in data:
        supplier.email_identifier = data["email_identifier"]
    if "color" in data:
        supplier.color = data["color"]
    if "is_active" in data:
        supplier.is_active = data["is_active"]
    if "notes" in data:
        supplier.notes = data["notes"]

    try:
        db.session.commit()
    except (OperationalError, PendingRollbackError) as exc:
        db.session.rollback()
        logger.warning("No se pudo actualizar proveedor %s: %s", supplier_id, exc)
        return jsonify(
            {
                "success": False,
                "error": "La base de datos esta ocupada por otra tarea en segundo plano. Intentalo de nuevo en unos segundos.",
            }
        ), 409
    return jsonify({"success": True})


@app.route("/api/emails/process-eml", methods=["POST"])
def api_process_eml():
    """API: Process a raw .eml file for testing extraction."""
    if 'file' not in request.files:
        return jsonify({"error": "No file part"}), 400

    file = request.files['file']
    if file.filename == '':
        return jsonify({"error": "No selected file"}), 400

    try:
        from email import policy
        from email.parser import BytesParser

        msg = BytesParser(policy=policy.default).parsebytes(file.read())
        result = process_email_message(msg)

        prices = [
            {
                "product": p.get("product"),
                "terminal": p.get("terminal"),
                "price_m3": p.get("price"),
            }
            for p in result.get("prices", [])
        ]

        prices_saved = 0
        if prices and result.get("supplier"):
            extracted_for_storage = {
                "supplier_name": result.get("supplier"),
                "date": result.get("date"),
                "prices": [
                    {"product": p.get("product"), "price_m3": p.get("price_m3")}
                    for p in prices
                ],
            }
            save_stats = process_extracted_prices(
                extracted_for_storage,
                email_subject=result.get("subject", ""),
                return_stats=True,
            )
            prices_saved = save_stats["saved"]
        else:
            save_stats = {"inserted": 0, "updated": 0, "unchanged": 0, "saved": 0}

        return jsonify({
            "success": result.get("error") is None,
            "supplier": result.get("supplier"),
            "subject": result.get("subject"),
            "date": result.get("date"),
            "prices": prices,
            "prices_found": len(prices),
            "prices_saved": prices_saved,
            "prices_inserted": save_stats["inserted"],
            "prices_updated": save_stats["updated"],
            "prices_unchanged": save_stats["unchanged"],
            "ai_fallback_used": result.get("ai_fallback_used", False),
            "method_used": result.get("method_used", "none"),
            "fallback_reason": result.get("fallback_reason"),
            "error": result.get("error"),
        })

    except Exception as e:
        logger.error("Error processing EML: %s", str(e))
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

def create_app():
    """Initialize the application."""
    global email_reader, price_extractor, whatsapp, delivery_whatsapp

    with app.app_context():
        # Ensure data directory exists
        os.makedirs("data", exist_ok=True)

        # Initialize database
        init_database()

        # Initialize services
        if Config.EMAIL_PASSWORD:
            email_reader = EmailReader(
                Config.IMAP_SERVER,
                Config.IMAP_PORT,
                Config.EMAIL_ADDRESS,
                Config.EMAIL_PASSWORD,
                timeout_seconds=Config.IMAP_SOCKET_TIMEOUT_SECONDS,
                max_runtime_seconds=Config.EMAIL_CHECK_MAX_RUNTIME_SECONDS,
            )
            logger.info("Email reader configured for %s", Config.EMAIL_ADDRESS)
        else:
            logger.warning("Email not configured â€” set EMAIL_PASSWORD in .env")

        if Config.GEMINI_API_KEY:
            price_extractor = PriceExtractor(Config.GEMINI_API_KEY)
            logger.info("Price extractor ready with Gemini API")
        else:
            logger.warning("Gemini API not configured â€” set GEMINI_API_KEY in .env")

        whatsapp = WhatsAppNotifier(Config.WHATSAPP_PHONE, Config.WHATSAPP_API_KEY)
        delivery_whatsapp = DeliveryWhatsAppService(Config.WHATSAPP_PHONE, Config.WHATSAPP_API_KEY)
        if whatsapp.enabled:
            logger.info("WhatsApp notifications enabled for %s", Config.WHATSAPP_PHONE)
        else:
            logger.warning("WhatsApp not configured â€” set WHATSAPP_PHONE and WHATSAPP_API_KEY")

        # Start scheduler
        start_scheduler()

        # Startup catch-up: process emails missed while app was offline.
        try:
            job_check_emails(trigger_source="startup")
        except Exception as e:
            logger.error("Startup catch-up failed: %s", e)

    return app


# Run with: python app.py
if __name__ == "__main__":
    create_app()
    app.run(host="0.0.0.0", port=Config.APP_PORT, debug=False, use_reloader=False)
else:
    # For gunicorn
    create_app()
