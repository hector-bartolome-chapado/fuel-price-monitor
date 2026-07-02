"""Helpers for learned/manual delivery-location resolution."""
from __future__ import annotations

import re
import unicodedata

from models import DeliveryLocation

_ROAD_PREFIX_ALIASES = {
    "c": "calle",
    "cl": "calle",
    "calle": "calle",
    "av": "avenida",
    "avd": "avenida",
    "avda": "avenida",
    "avenida": "avenida",
    "ctra": "carretera",
    "crta": "carretera",
    "cr": "carretera",
    "carretera": "carretera",
    "cm": "camino",
    "cmno": "camino",
    "camino": "camino",
    "pg": "poligono",
    "pol": "poligono",
    "poligono": "poligono",
    "pz": "plaza",
    "pza": "plaza",
    "pl": "plaza",
    "plaza": "plaza",
    "ps": "paseo",
    "pso": "paseo",
    "paseo": "paseo",
    "rd": "ronda",
    "rda": "ronda",
    "ronda": "ronda",
    "tr": "travesia",
    "trv": "travesia",
    "trva": "travesia",
    "travesia": "travesia",
    "urb": "urbanizacion",
    "ur": "urbanizacion",
    "urbanizacion": "urbanizacion",
    "fn": "finca",
    "finca": "finca",
}


def normalize_location_text(value) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("Ã±", "n")
    text = re.sub(r"[^\w\s/-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_street_component(value) -> str:
    text = normalize_location_text(value)
    if not text:
        return ""
    tokens = text.split()
    if tokens:
        tokens[0] = _ROAD_PREFIX_ALIASES.get(tokens[0], tokens[0])
    return " ".join(tokens)


def build_resolved_address_key(address_line, postal_code, city, province) -> str:
    street = normalize_street_component(address_line)
    code = normalize_location_text(postal_code)
    city_value = normalize_location_text(city)
    province_value = normalize_location_text(province)
    parts = [part for part in (street, code, city_value, province_value) if part]
    return "|".join(parts)


def sync_resolved_address_key(location: DeliveryLocation) -> str:
    key = build_resolved_address_key(
        location.address_line,
        location.postal_code,
        location.city,
        location.province,
    )
    location.resolved_address_key = key or None
    return key


def apply_manual_resolution(
    location: DeliveryLocation,
    lat: float,
    lon: float,
    label: str | None = None,
    source: str = "manual",
):
    resolved_label = (label or location.matched_address or location.raw_address or location.address_line or "").strip() or None
    location.manual_lat = float(lat)
    location.manual_lon = float(lon)
    location.manual_label = resolved_label
    location.lat = float(lat)
    location.lon = float(lon)
    location.geocode_status = "resolved"
    location.geocode_source = source
    location.geocode_confidence = 1.0
    location.matched_address = resolved_label
    location.validation_state = "confirmed_manual"
    location.validation_notes = None
    sync_resolved_address_key(location)
    return location


def clear_non_manual_resolution(location: DeliveryLocation):
    location.lat = None
    location.lon = None
    location.geocode_status = "pending"
    location.geocode_source = None
    location.geocode_confidence = None
    location.matched_address = None
    location.validation_state = "pending_validation"
    location.validation_notes = None
    return location


def clear_manual_resolution(location: DeliveryLocation):
    location.manual_lat = None
    location.manual_lon = None
    location.manual_label = None
    return location


def find_learned_manual_location(customer_id: int | None, resolved_address_key: str | None, exclude_location_id: int | None = None):
    if not customer_id or not resolved_address_key:
        return None
    query = DeliveryLocation.query.filter(
        DeliveryLocation.customer_id == customer_id,
        DeliveryLocation.resolved_address_key == resolved_address_key,
        DeliveryLocation.manual_lat.isnot(None),
        DeliveryLocation.manual_lon.isnot(None),
        DeliveryLocation.validation_state == "confirmed_manual",
    )
    if exclude_location_id:
        query = query.filter(DeliveryLocation.id != exclude_location_id)
    return query.order_by(DeliveryLocation.updated_at.desc()).first()


def find_learned_library_location(resolved_address_key: str | None, exclude_location_id: int | None = None):
    if not resolved_address_key:
        return None
    query = DeliveryLocation.query.filter(
        DeliveryLocation.resolved_address_key == resolved_address_key,
        DeliveryLocation.manual_lat.isnot(None),
        DeliveryLocation.manual_lon.isnot(None),
        DeliveryLocation.validation_state == "confirmed_manual",
    )
    if exclude_location_id:
        query = query.filter(DeliveryLocation.id != exclude_location_id)
    return query.order_by(DeliveryLocation.updated_at.desc()).first()


def clear_learned_manual_locations(customer_id: int | None, resolved_address_key: str | None) -> int:
    if not customer_id or not resolved_address_key:
        return 0
    updated = 0
    for location in (
        DeliveryLocation.query.filter(
            DeliveryLocation.customer_id == customer_id,
            DeliveryLocation.resolved_address_key == resolved_address_key,
        ).all()
    ):
        changed = False
        for field, value in (
            ("manual_lat", None),
            ("manual_lon", None),
            ("manual_label", None),
            ("lat", None),
            ("lon", None),
            ("geocode_status", "pending"),
            ("geocode_source", None),
            ("geocode_confidence", None),
            ("matched_address", None),
            ("validation_state", "pending_validation"),
            ("validation_notes", "Aprendizaje descartado; revisa la ubicacion"),
        ):
            if getattr(location, field) != value:
                setattr(location, field, value)
                changed = True
        if changed:
            updated += 1
    return updated
