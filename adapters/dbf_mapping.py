"""Helpers to map Proconsi DBF rows into internal fields."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

DEFAULT_MAPPING = {
    "_meta": {
        "pending_values": ["PENDIENTE", "P", "PEND", "ABIERTO", "OPEN", "DESBLOQUEADO"],
        "date_formats": ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"],
    },
    "order_id": ["pedido", "CODPED"],
    "line_id": ["linea", "LINEA"],
    "customer_code": ["cliente", "CODCLI"],
    "customer_name": ["nombre", "CLIENTE"],
    "road_type": ["vp", "VP"],
    "address": ["direccion", "DIRECCION"],
    "address_number": ["numero", "NUMERO"],
    "address_extra": ["direccion2", "DIRECCION2"],
    "postal_code": ["cp", "CP"],
    "city": ["poblacion", "POBLACION"],
    "province": ["provincia", "PROVINCIA"],
    "phone": ["clietelefono1", "clietelefono2", "clietelefono3", "TELEFONO"],
    "delivery_date": ["fechaser", "FECHA_REP"],
    "order_date": ["fecha", "FECHA_PED"],
    "product": ["articulo", "artidescri", "PRODUCTO"],
    "liters": ["litros", "LITROS"],
    "status": ["estado", "ESTADO"],
    "geopos": ["gp", "GP", "geopos", "GEOPOS"],
    "lat": ["latitud", "LATITUD"],
    "lon": ["longitud", "LONGITUD"],
}

PRODUCT_ALIASES = {
    "GOA": "GOA",
    "0001": "GOA",
    "GASOLEO A": "GOA",
    "GASÃ“LEO A": "GOA",
    "A": "GOA",
    "GOB": "GOB",
    "0002": "GOB",
    "GASOLEO B": "GOB",
    "GASÃ“LEO B": "GOB",
    "GASOLEO B2": "GOB",
    "GASÃ“LEO B2": "GOB",
    "B": "GOB",
    "SP95": "SP95",
    "0003": "SP95",
    "SIN PLOMO 95": "SP95",
    "GASOLINA 95": "SP95",
    "95": "SP95",
}

ROAD_TYPE_ALIASES = {
    "AD": "Aldea",
    "AL": "Alameda",
    "AP": "Apartamento",
    "CL": "Calle",
    "C": "Calle",
    "AV": "Avenida",
    "AVDA": "Avenida",
    "AVD": "Avenida",
    "BL": "Bloque",
    "BO": "Barrio",
    "CH": "Chalet",
    "CO": "Colonia",
    "PZ": "Plaza",
    "PZA": "Plaza",
    "PL": "Plaza",
    "PA": "Plaza",
    "PS": "Paseo",
    "PSO": "Paseo",
    "CTRA": "Carretera",
    "CRTA": "Carretera",
    "CR": "Carretera",
    "CS": "Caserio",
    "CM": "Camino",
    "CMNO": "Camino",
    "CT": "Cuesta",
    "ED": "Edificio",
    "FN": "Finca",
    "GL": "Glorieta",
    "GR": "Grupo",
    "LG": "Lugar",
    "MC": "Mercado",
    "MN": "Municipio",
    "MZ": "Manzana",
    "PB": "Poblado",
    "TR": "Travesia",
    "TRV": "Travesia",
    "TRVA": "Travesia",
    "RDA": "Ronda",
    "RD": "Ronda",
    "URB": "Urbanizacion",
    "PG": "Poligono",
    "POL": "Poligono",
    "PR": "Prolongacion",
    "RB": "Rambla",
    "PJ": "Pasaje",
    "PSJE": "Pasaje",
    "DS": "Diseminado",
    "DIS": "Diseminado",
    "CTA": "Cuesta",
    "UR": "Urbanizacion",
}


def _clean_text_part(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "nan"}:
        return None
    return text


def load_mapping(path: str | Path) -> dict:
    mapping_path = Path(path)
    if not mapping_path.exists():
        return DEFAULT_MAPPING
    # Accept plain UTF-8 and UTF-8 with BOM. Some Windows editors save JSON
    # config files with BOM, and that should not break the importer.
    with mapping_path.open("r", encoding="utf-8-sig") as handle:
        loaded = json.load(handle)
    merged = dict(DEFAULT_MAPPING)
    merged.update(loaded)
    merged["_meta"] = {
        **DEFAULT_MAPPING.get("_meta", {}),
        **loaded.get("_meta", {}),
    }
    return merged


def _row_key_lookup(row: dict, key_name: str):
    if key_name in row:
        return row[key_name]
    lookup = {str(key).strip().lower(): key for key in row.keys()}
    actual_key = lookup.get(str(key_name).strip().lower())
    if actual_key is None:
        return None
    return row.get(actual_key)


def mapped_value(row: dict, mapping: dict, logical_key: str):
    physical_key = mapping.get(logical_key)
    if not physical_key:
        return None
    if isinstance(physical_key, (list, tuple)):
        for candidate in physical_key:
            value = _row_key_lookup(row, candidate)
            if value not in (None, ""):
                return value
        return None
    return _row_key_lookup(row, physical_key)


def parse_date(value, date_formats: list[str]):
    if value in (None, ""):
        return None
    if hasattr(value, "date"):
        try:
            return value.date()
        except Exception:
            pass
    if hasattr(value, "year") and hasattr(value, "month") and hasattr(value, "day"):
        try:
            return datetime(value.year, value.month, value.day).date()
        except Exception:
            pass
    text = str(value).strip()
    for fmt in date_formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_float(value):
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _parse_coordinate_number(value):
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)

    text = str(value).strip().replace(" ", "")
    if not text:
        return None

    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")

    try:
        return float(text)
    except ValueError:
        return None


def parse_geopos(value):
    """Parse Proconsi GP field as 'longitud;latitud'."""
    if value in (None, ""):
        return (None, None)
    text = str(value).strip()
    if not text or ";" not in text:
        return (None, None)
    first, second = [part.strip() for part in text.split(";", 1)]
    lon = _parse_coordinate_number(first)
    lat = _parse_coordinate_number(second)
    if lat is None or lon is None:
        return (None, None)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return (None, None)
    return (lat, lon)


def parse_int(value):
    parsed = parse_float(value)
    if parsed is None:
        return None
    return int(round(parsed))


def normalize_product(value):
    if value in (None, ""):
        return None
    text = str(value).strip().upper()
    return PRODUCT_ALIASES.get(text, text)


def normalize_status(value):
    if value in (None, ""):
        return ""
    return str(value).strip().upper()


def is_pending_status(status_text: str, pending_values: list[str]) -> bool:
    status = normalize_status(status_text)
    if not status:
        return False
    pending = {value.strip().upper() for value in pending_values if value}
    return status in pending or "PEND" in status


def normalize_road_type(value):
    if value in (None, ""):
        return None
    text = str(value).strip().upper()
    return ROAD_TYPE_ALIASES.get(text, text.title())


def compose_address_line(address, number=None, extra=None, road_type=None):
    parts = [
        _clean_text_part(normalize_road_type(road_type)),
        _clean_text_part(address),
        _clean_text_part(number),
        _clean_text_part(extra),
    ]
    return " ".join([part for part in parts if part]) or None


def build_raw_address(address_line, postal_code, city, province):
    parts = [
        _clean_text_part(address_line),
        _clean_text_part(postal_code),
        _clean_text_part(city),
        _clean_text_part(province),
        "Espana",
    ]
    return ", ".join([part for part in parts if part])
