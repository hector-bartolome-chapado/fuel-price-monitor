"""Geocoding helpers for delivery locations."""
from __future__ import annotations

import logging
import re
import time
import unicodedata

import requests
from requests import RequestException
from flask import current_app

from models import DeliveryLocation
from services.delivery_location_resolution import (
    apply_manual_resolution,
    find_learned_library_location,
    find_learned_manual_location,
    sync_resolved_address_key,
)

logger = logging.getLogger(__name__)
_LAST_REQUEST_TS = 0.0
_RATE_LIMIT_UNTIL = 0.0
_ROAD_PREFIX_PATTERNS = (
    (r"^(avda?|avd|av)\.?\s+", "Avenida "),
    (r"^(c/|cl|c|calle)\.?\s+", "Calle "),
    (r"^(ctra|crta|carretera|cr)\.?\s+", "Carretera "),
    (r"^(pza|plza|pl|plaza)\.?\s+", "Plaza "),
    (r"^(pso|ps|paseo)\.?\s+", "Paseo "),
    (r"^(trav|trv|trva|tr|travesia)\.?\s+", "Travesia "),
    (r"^(urb|urbanizacion)\.?\s+", "Urbanizacion "),
    (r"^(pol|pg|poligono)\.?\s+", "Poligono "),
    (r"^(cmno|cmn|cm|camino)\.?\s+", "Camino "),
    (r"^(rda|rd|ronda)\.?\s+", "Ronda "),
    (r"^(bda|barriada)\.?\s+", "Barriada "),
    (r"^(pj|psje|pasaje)\.?\s+", "Pasaje "),
    (r"^(ds|dis|diseminado)\.?\s+", "Diseminado "),
    (r"^(cta|cuesta)\.?\s+", "Cuesta "),
)
_ROAD_WITH_OPTIONAL_DE = {"avenida", "calle", "plaza", "paseo", "travesia", "camino", "ronda", "barriada", "pasaje", "cuesta"}
_LEADING_ARTICLES = {"el", "la", "los", "las", "todos", "todas", "todo", "santo", "santa", "san"}
_INFERRED_PREFIXES = ("Calle", "Avenida", "Carretera", "Poligono")
_MAX_QUERY_CANDIDATES = 8
_MAX_STRUCTURED_CANDIDATES = 6
_GOOD_ENOUGH_SCORE = 0.88
_NO_PREFIX_INFERENCE_TOKENS = {
    "nave", "parcela", "parcela", "poligono", "pg", "km", "ctra", "crta",
    "carretera", "diseminado", "camino", "urbanizacion", "urb", "tesito",
}
_SPECIAL_RURAL_TOKENS = {
    "finca", "paraje", "nave", "parcela", "diseminado", "cortijo", "dehesa",
}


def _normalize_text(value):
    value = unicodedata.normalize("NFKD", (value or "").strip().lower())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", value)


def _dedupe_values(values):
    seen = set()
    items = []
    for value in values:
        normalized = _normalize_text(value)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        items.append(re.sub(r"\s+", " ", str(value).strip()))
    return items


def _remove_street_number(street):
    return re.sub(r"(?:,?\s+)?\b\d{1,5}[A-Za-z]?\b\s*$", "", street or "").strip(" ,")


def _canonical_road_text(value):
    text = re.sub(r"\s+", " ", str(value or "").strip())
    if not text:
        return ""
    for pattern, replacement in _ROAD_PREFIX_PATTERNS:
        expanded = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
        if expanded != text:
            text = expanded
            break
    return _normalize_text(text).strip()


def _clean_address_text(value):
    text = re.sub(r"\s+", " ", str(value or "").strip())
    if not text:
        return None
    text = (
        text.replace("ÃƒÂ±", "Ã±")
        .replace("Ãƒâ€˜", "Ã‘")
        .replace("ÃƒÂ¡", "Ã¡")
        .replace("ÃƒÂ©", "Ã©")
        .replace("ÃƒÂ­", "Ã­")
        .replace("ÃƒÂ³", "Ã³")
        .replace("ÃƒÂº", "Ãº")
        .replace("Ã‚Â·", "Â·")
    )
    text = re.sub(r"\b(?:none|null|nan)\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*,\s*,+", ", ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,")
    return text or None


def _expand_street_variants(street):
    street = re.sub(r"\s+", " ", (street or "").strip())
    if not street:
        return []

    variants = [street]
    cleaned = street.replace(" ,", ",").strip()
    if cleaned != street:
        variants.append(cleaned)

    for pattern, replacement in _ROAD_PREFIX_PATTERNS:
        expanded = re.sub(pattern, replacement, street, flags=re.IGNORECASE)
        if expanded != street:
            variants.append(expanded)

    normalized_first = _normalize_text(street.split()[0]) if street.split() else ""
    known_prefixes = {
        "avenida", "calle", "carretera", "plaza", "paseo", "travesia",
        "urbanizacion", "poligono", "camino", "ronda", "barriada",
        "pasaje", "diseminado", "cuesta"
    }
    street_tokens = {_normalize_text(token) for token in street.split()}
    can_infer_prefix = not (street_tokens & _NO_PREFIX_INFERENCE_TOKENS)
    if normalized_first not in known_prefixes and can_infer_prefix:
        for prefix in _INFERRED_PREFIXES:
            variants.append(f"{prefix} {street}")

    enriched = []
    for variant in variants:
        enriched.append(variant)
        tokens = variant.split()
        if len(tokens) >= 2:
            first = _normalize_text(tokens[0])
            second = _normalize_text(tokens[1])
            if first in _ROAD_WITH_OPTIONAL_DE and second not in {"de", "del"}:
                enriched.append(f"{tokens[0]} de {' '.join(tokens[1:])}")
            if first in _ROAD_WITH_OPTIONAL_DE and second in _LEADING_ARTICLES:
                enriched.append(f"{tokens[0]} de {' '.join(tokens[1:])}")

    no_number_variants = []
    for variant in enriched:
        stripped = _remove_street_number(variant)
        if stripped and stripped != variant:
            no_number_variants.append(stripped)

    return _dedupe_values(enriched + no_number_variants)


def _clean_address_text(value):
    text = re.sub(r"\s+", " ", str(value or "").strip())
    if not text:
        return None
    if "Ãƒ" in text or "Ã‚" in text:
        try:
            repaired = text.encode("latin1").decode("utf-8")
            if repaired:
                text = repaired
        except Exception:
            pass
    text = re.sub(r"\b(?:none|null|nan)\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*,\s*,+", ", ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,")
    return text or None


class DeliveryGeocodingService:
    def __init__(self, config=None):
        self.config = config or current_app.config
        self._rate_limited_hit = False

    def debug_query(self, location: DeliveryLocation) -> str:
        self._sanitize_location(location)
        return self._preferred_query(location)

    def debug_provider(self) -> str:
        return self._effective_provider()

    def preview_address(self, location: DeliveryLocation, query_override: str | None = None):
        self._rate_limited_hit = False
        self._sanitize_location(location)
        base_query = _clean_address_text(query_override) or self._preferred_query(location)
        if not base_query:
            return None
        return self._find_best_result(location, base_query)

    def resolve_location(self, location: DeliveryLocation) -> DeliveryLocation:
        self._rate_limited_hit = False
        self._sanitize_location(location)

        resolved_address_key = sync_resolved_address_key(location)
        if location.manual_lat is not None and location.manual_lon is not None:
            apply_manual_resolution(
                location,
                location.manual_lat,
                location.manual_lon,
                label=location.manual_label or location.matched_address or location.raw_address,
                source="manual" if location.geocode_source != "reused_manual" else "reused_manual",
            )
            return location

        query = self._preferred_query(location)
        if not query:
            location.geocode_status = "failed"
            location.validation_state = "pending_validation"
            return location

        learned = find_learned_manual_location(
            location.customer_id,
            resolved_address_key,
            exclude_location_id=location.id,
        )
        if learned:
            apply_manual_resolution(
                location,
                learned.manual_lat,
                learned.manual_lon,
                label=learned.manual_label or learned.matched_address or learned.raw_address,
                source="reused_manual",
            )
            return location

        learned_library = find_learned_library_location(
            resolved_address_key,
            exclude_location_id=location.id,
        )
        if learned_library:
            apply_manual_resolution(
                location,
                learned_library.manual_lat,
                learned_library.manual_lon,
                label=learned_library.manual_label or learned_library.matched_address or learned_library.raw_address,
                source="reused_library",
            )
            return location

        # ---- New urban validation for CÃ¡ceres ----
        if not self._caceres_urban_valid(location):
            # If the address is in CÃ¡ceres but fails strict validation, reject it early
            location.geocode_status = "failed"
            location.validation_state = "pending_validation"
            location.validation_notes = "DirecciÃ³n urbana de CÃ¡ceres sin calle y nÃºmero"
            return location
        # --------------------------------------------

        if self._looks_like_special_rural_address(location):
            location.lat = None
            location.lon = None
            location.geocode_status = "failed"
            location.validation_state = "pending_validation"
            location.validation_notes = "Direccion especial sin calle y numero; revisar manualmente"
            return location

        # Attempt to retrieve a cached resolved location. This requires a Flask application
        # context because DeliveryLocation is a Flaskâ€‘SQLAlchemy model. In unitâ€‘test environments
        # where no app context is active we gracefully skip the cache lookup.
        try:
            cached = (
                DeliveryLocation.query.filter(
                    DeliveryLocation.raw_address == query,
                    DeliveryLocation.lat.isnot(None),
                    DeliveryLocation.lon.isnot(None),
                    DeliveryLocation.geocode_source.in_(["manual", "reused_manual", "reused_library"]),
                )
                .order_by(DeliveryLocation.updated_at.desc())
                .first()
            )
        except RuntimeError:
            # No Flask app context â€“ treat as no cache hit.
            cached = None
        if cached:
            location.lat = cached.lat
            location.lon = cached.lon
            location.geocode_status = "resolved"
            location.geocode_source = cached.geocode_source or "cache"
            location.geocode_confidence = cached.geocode_confidence
            location.matched_address = cached.matched_address or cached.raw_address
            location.validation_state = cached.validation_state or "auto_validated"
            return location

        if self._effective_provider() not in {"nominatim", "geoapify"}:
            location.geocode_status = "failed"
            location.validation_state = "pending_validation"
            return location

        result = self._find_best_result(location, query)
        if result:
            location.geocode_source = self._effective_provider()
            location.matched_address = result["display_name"]
            location.geocode_confidence = self._score_match(location, result)
            if self._result_has_precise_street_number(location, result):
                location.lat = result["lat"]
                location.lon = result["lon"]
                location.geocode_status = "resolved"
                location.validation_state = (
                    "auto_validated"
                    if (location.geocode_confidence or 0.0) >= self.config["GEOCODE_AUTO_VALIDATE_THRESHOLD"]
                    else "pending_validation"
                )
                # Ensure CÃ¡ceres addresses are autoâ€‘validated when they pass strict checks
                if location.city and location.city.lower() == "caceres":
                    location.validation_state = "auto_validated"

                location.validation_notes = (
                    "Sugerencia automatica; revisar coincidencia"
                    if location.validation_state == "pending_validation"
                    else None
                )
            else:
                location.lat = None
                location.lon = None
                location.geocode_status = "failed"
                location.validation_state = "pending_validation"
                location.validation_notes = "Resultado sin calle y numero exactos"
        else:
            location.geocode_status = "pending" if self._rate_limited_hit else "failed"
            location.validation_state = "pending_validation"
            if self._rate_limited_hit:
                location.validation_notes = "Rate limited; reintenta mas tarde"
            elif location.validation_notes != "Rate limited; reintenta mas tarde":
                location.validation_notes = "Sin coincidencia automatica"
        return location

    def _sanitize_location(self, location: DeliveryLocation):
        location.address_line = _clean_address_text(location.address_line)
        location.postal_code = _clean_address_text(location.postal_code)
        location.city = _clean_address_text(location.city)
        location.province = _clean_address_text(location.province)
        location.raw_address = _clean_address_text(location.raw_address)
        rebuilt_query = self._build_query(location)
        if (
            not location.raw_address
            or "Ãƒ" in location.raw_address
            or location.validation_state == "pending_validation"
        ):
            location.raw_address = rebuilt_query
        elif rebuilt_query and _normalize_text(rebuilt_query) != _normalize_text(location.raw_address):
            location.raw_address = rebuilt_query
        location.matched_address = _clean_address_text(location.matched_address)
        return location

    def _build_query(self, location: DeliveryLocation) -> str:
        parts = [
            _clean_address_text(location.address_line),
            _clean_address_text(location.postal_code),
            _clean_address_text(location.city),
            _clean_address_text(location.province),
            "Espana",
        ]
        return ", ".join([part for part in parts if part])

    def _preferred_query(self, location: DeliveryLocation) -> str:
        rebuilt = self._build_query(location)
        if location.validation_state == "pending_validation":
            return rebuilt
        return location.raw_address or rebuilt

    def _looks_like_special_rural_address(self, location: DeliveryLocation) -> bool:
        address_text = _normalize_text(" ".join(filter(None, [location.address_line, location.raw_address])))
        if not address_text:
            return False
        if any(token in address_text for token in _SPECIAL_RURAL_TOKENS):
            return True
        return bool(re.search(r"\bkm\b", address_text))

    def _caceres_urban_valid(self, location: DeliveryLocation) -> bool:
        """Return True if a CÃ¡ceres address contains a recognized street prefix and a house number.
        The check is tolerant of whitespace and case, and uses the same road prefix patterns
        defined in _ROAD_PREFIX_PATTERNS.
        """
        if not location.address_line:
            return False
        # Must be in CÃ¡ceres (caseâ€‘insensitive)
        if not location.city or location.city.lower() != "caceres":
            return True  # Not a CÃ¡ceres address â€“ let other logic handle it
        # Check for a house number (1â€‘5 digits, optional letter)
        number_match = re.search(r"\b\d{1,5}[A-Za-z]?\b", location.address_line)
        if not number_match:
            return False
        # Check for a known street prefix (e.g., Calle, Avenida, Plaza, etc.)
        street_part = _remove_street_number(location.address_line).strip()
        for pattern, _ in _ROAD_PREFIX_PATTERNS:
            if re.match(pattern, street_part, flags=re.IGNORECASE):
                return True
        # Also accept the canonical inferred prefixes list
        first_token = street_part.split()[0].lower() if street_part.split() else ""
        if first_token.capitalize() in _INFERRED_PREFIXES:
            return True
        return False

    def _result_has_precise_street_number(self, location: DeliveryLocation, result: dict) -> bool:
        address = result.get("address", {}) or {}
        road = _normalize_text(
            address.get("road")
            or address.get("pedestrian")
            or address.get("residential")
            or address.get("footway")
            or address.get("street")
        ).strip()
        house_number = _normalize_text(address.get("housenumber") or address.get("house_number")).strip()
        if not road or not house_number:
            return False

        query_street = _normalize_text(_remove_street_number(location.address_line)).strip()
        query_number_match = re.search(r"\b(\d{1,5}[A-Za-z]?)\b", location.address_line or "")
        query_number = _normalize_text(query_number_match.group(1)) if query_number_match else ""
        canonical_query_street = _canonical_road_text(_remove_street_number(location.address_line))
        canonical_road = _canonical_road_text(
            address.get("road")
            or address.get("pedestrian")
            or address.get("residential")
            or address.get("footway")
            or address.get("street")
        )

        if query_number and query_number != house_number:
            return False
        if canonical_query_street and canonical_road and canonical_query_street == canonical_road:
            return True
        if not query_street:
            return True
        if query_street in road or road in query_street:
            return True
        return bool(set(query_street.split()) & set(road.split()))

    def _build_query_candidates(self, location: DeliveryLocation, base_query: str):
        queries = [base_query]
        street_variants = _expand_street_variants(location.address_line)

        for street in street_variants:
            parts_options = (
                [street, location.postal_code, location.city, location.province, "Espana"],
                [street, location.city, location.province, "Espana"],
                [street, location.postal_code, location.city, "Espana"],
                [street, location.city, "Espana"],
            )
            for parts in parts_options:
                query = ", ".join([_clean_address_text(part) for part in parts if _clean_address_text(part)])
                queries.append(query)

        if "espana" not in _normalize_text(base_query):
            queries.append(f"{base_query}, Espana")

        return _dedupe_values(queries)[:_MAX_QUERY_CANDIDATES]

    def _build_structured_candidates(self, location: DeliveryLocation):
        street_variants = _expand_street_variants(location.address_line)
        candidates = []
        if not street_variants:
            return candidates

        base = {"country": "Espana"}
        if location.city:
            base["city"] = location.city
        if location.province:
            base["state"] = location.province
        if location.postal_code:
            base["postalcode"] = location.postal_code

        for street in street_variants:
            params = dict(base)
            params["street"] = street
            candidates.append(params)

            no_number = _remove_street_number(street)
            if no_number and no_number != street:
                params = dict(base)
                params["street"] = no_number
                candidates.append(params)
        return candidates[:_MAX_STRUCTURED_CANDIDATES]

    def _find_best_result(self, location: DeliveryLocation, base_query: str):
        best_result = None
        best_score = -1.0

        for query in self._build_query_candidates(location, base_query):
            for result in self._geocode(query=query, limit=3):
                score = self._score_match(location, result)
                if score > best_score:
                    best_result = result
                    best_score = score
                    if best_score >= _GOOD_ENOUGH_SCORE:
                        return best_result
            if self._rate_limited_hit:
                return best_result

        for params in self._build_structured_candidates(location):
            for result in self._geocode(params=params, limit=3):
                score = self._score_match(location, result) + 0.03
                if score > best_score:
                    best_result = result
                    best_score = score
                    if best_score >= _GOOD_ENOUGH_SCORE:
                        return best_result
            if self._rate_limited_hit:
                return best_result

        if best_result:
            logger.info(
                "Geocoding mejor coincidencia para '%s': %s (score=%.3f)",
                location.raw_address or base_query,
                best_result.get("display_name"),
                best_score,
            )
        return best_result

    def _effective_provider(self):
        provider = str(self.config.get("GEOCODE_PROVIDER", "nominatim")).strip().lower()
        if provider == "geoapify" and self.config.get("GEOAPIFY_API_KEY"):
            return "geoapify"
        if provider == "geoapify":
            logger.warning("GEOCODE_PROVIDER=geoapify pero falta GEOAPIFY_API_KEY; usando Nominatim como fallback")
        return "nominatim"

    def _geocode(self, query: str | None = None, params: dict | None = None, limit: int = 1):
        provider = self._effective_provider()
        if provider == "geoapify":
            return self._geocode_geoapify(query=query, params=params, limit=limit)
        return self._geocode_nominatim(query=query, params=params, limit=limit)

    def _score_match(self, location: DeliveryLocation, result: dict) -> float:
        query = _normalize_text(location.raw_address or self._build_query(location))
        matched = _normalize_text(result.get("display_name"))
        address = result.get("address", {}) or {}
        score = min(float(result.get("importance") or 0.0) * 2.0, 0.45)

        if query and matched and (query in matched or matched.startswith(query[: min(len(query), 18)])):
            score += 0.2

        query_number = re.search(r"\b(\d{1,4})\b", location.address_line or "")
        if query_number and query_number.group(1) in matched:
            score += 0.15
        elif query_number:
            score -= 0.05

        street_tokens = _normalize_text(_remove_street_number(location.address_line)).strip()
        road_tokens = _normalize_text(
            address.get("road")
            or address.get("pedestrian")
            or address.get("residential")
            or address.get("footway")
        ).strip()
        canonical_street = _canonical_road_text(_remove_street_number(location.address_line))
        canonical_road = _canonical_road_text(
            address.get("road")
            or address.get("pedestrian")
            or address.get("residential")
            or address.get("footway")
        )
        if street_tokens and road_tokens:
            if canonical_street and canonical_road and canonical_street == canonical_road:
                score += 0.24
            elif street_tokens in road_tokens or road_tokens in street_tokens:
                score += 0.22
            else:
                overlap = set(street_tokens.split()) & set(road_tokens.split())
                score += min(len(overlap) * 0.03, 0.12)

        if location.postal_code and _normalize_text(location.postal_code) == _normalize_text(address.get("postcode")):
            score += 0.1

        city_tokens = {
            _normalize_text(location.city),
            _normalize_text(address.get("city")),
            _normalize_text(address.get("town")),
            _normalize_text(address.get("village")),
            _normalize_text(address.get("municipality")),
        }
        if _normalize_text(location.city) and _normalize_text(location.city) in city_tokens:
            score += 0.1

        if location.province and _normalize_text(location.province) in matched:
            score += 0.05

        if not self._result_has_precise_street_number(location, result):
            score = min(score, 0.65)

        return round(min(score, 0.99), 3)

    def _geocode_nominatim(self, query: str | None = None, params: dict | None = None, limit: int = 1):
        global _LAST_REQUEST_TS, _RATE_LIMIT_UNTIL

        delay_ms = self.config.get("GEOCODE_MIN_DELAY_MS", 1200)
        now = time.time()
        wait_seconds = max(
            0.0,
            (delay_ms / 1000.0) - (now - _LAST_REQUEST_TS),
            _RATE_LIMIT_UNTIL - now,
        )
        if wait_seconds:
            time.sleep(wait_seconds)

        request_params = {
            "format": "jsonv2",
            "limit": limit,
            "addressdetails": 1,
            "countrycodes": "es",
        }
        if params:
            request_params.update(params)
        elif query:
            request_params["q"] = query
        else:
            return []

        try:
            response = requests.get(
                self.config["NOMINATIM_BASE_URL"],
                params=request_params,
                headers={"User-Agent": self.config["GEOCODE_USER_AGENT"]},
                timeout=20,
            )
            _LAST_REQUEST_TS = time.time()
            if response.status_code == 429:
                _RATE_LIMIT_UNTIL = time.time() + 60.0
                self._rate_limited_hit = True
                logger.warning("Nominatim rate limit alcanzado para %s", query or params)
                return []
            response.raise_for_status()
            payload = response.json()
        except RequestException as exc:
            logger.warning("Fallo geocodificando %s: %s", query or params, exc)
            return []
        if not payload:
            logger.debug("Geocoding sin resultado para: %s", query or params)
            return []
        return [
            {
                "lat": float(item["lat"]),
                "lon": float(item["lon"]),
                "display_name": item.get("display_name"),
                "importance": item.get("importance"),
                "address": item.get("address", {}),
            }
            for item in payload
        ]

    def _geocode_geoapify(self, query: str | None = None, params: dict | None = None, limit: int = 1):
        global _LAST_REQUEST_TS, _RATE_LIMIT_UNTIL

        delay_ms = self.config.get("GEOCODE_MIN_DELAY_MS", 1200)
        now = time.time()
        wait_seconds = max(
            0.0,
            (delay_ms / 1000.0) - (now - _LAST_REQUEST_TS),
            _RATE_LIMIT_UNTIL - now,
        )
        if wait_seconds:
            time.sleep(wait_seconds)

        request_params = {
            "format": "json",
            "limit": limit,
            "filter": "countrycode:es",
            "apiKey": self.config.get("GEOAPIFY_API_KEY"),
        }
        if params:
            for key, value in params.items():
                if key == "country":
                    request_params["country"] = value
                elif key == "postalcode":
                    request_params["postcode"] = value
                else:
                    request_params[key] = value
        elif query:
            request_params["text"] = query
        else:
            return []

        try:
            response = requests.get(
                self.config["GEOAPIFY_BASE_URL"],
                params=request_params,
                headers={"User-Agent": self.config["GEOCODE_USER_AGENT"]},
                timeout=20,
            )
            _LAST_REQUEST_TS = time.time()
            if response.status_code == 429:
                _RATE_LIMIT_UNTIL = time.time() + 60.0
                self._rate_limited_hit = True
                logger.warning("Geoapify rate limit alcanzado para %s", query or params)
                return []
            response.raise_for_status()
            payload = response.json()
        except RequestException as exc:
            logger.warning("Fallo geocodificando con Geoapify %s: %s", query or params, exc)
            return []

        results = payload.get("results", []) if isinstance(payload, dict) else []
        if not results:
            logger.debug("Geoapify sin resultado para: %s", query or params)
            return []

        normalized = []
        for item in results:
            address = {
                "road": item.get("street"),
                "housenumber": item.get("housenumber"),
                "postcode": item.get("postcode"),
                "city": item.get("city") or item.get("town") or item.get("village") or item.get("municipality"),
                "town": item.get("town"),
                "village": item.get("village"),
                "municipality": item.get("municipality"),
            }
            rank = item.get("rank") or {}
            importance = rank.get("confidence") or rank.get("confidence_city_level") or 0.0
            normalized.append(
                {
                    "lat": float(item["lat"]),
                    "lon": float(item["lon"]),
                    "display_name": item.get("formatted") or item.get("address_line1") or item.get("result_type"),
                    "importance": importance,
                    "address": address,
                }
            )
        return normalized
