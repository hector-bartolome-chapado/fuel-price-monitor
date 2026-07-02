"""Snapshot DBF import and delivery-order normalization."""
from __future__ import annotations

import json
import logging
from datetime import datetime

from flask import current_app

from adapters.dbf_mapping import (
    build_raw_address,
    compose_address_line,
    is_pending_status,
    load_mapping,
    mapped_value,
    normalize_product,
    parse_date,
    parse_int,
)
from adapters.proconsi_dbf import create_snapshot, read_rows, resolve_source_path
from models import (
    DeliveryCustomer,
    DeliveryImportRun,
    DeliveryLocation,
    DeliveryOrder,
    db,
)
from runtime_locks import (
    background_db_job_lock,
    delivery_import_lock,
    should_serialize_background_db_jobs,
)
from services.delivery_geocoding_service import DeliveryGeocodingService
from services.delivery_location_resolution import (
    apply_manual_resolution,
    build_resolved_address_key,
    clear_manual_resolution,
    clear_non_manual_resolution,
    find_learned_library_location,
    find_learned_manual_location,
    sync_resolved_address_key,
)

logger = logging.getLogger(__name__)


class DeliveryImportService:
    BATCH_SIZE = 250

    def __init__(self, config=None):
        self.config = config or current_app.config
        self.geocoder = DeliveryGeocodingService(self.config)

    def run_import(self, trigger_source="manual"):
        lock_acquired = False
        import_lock_acquired = False
        import_run = None
        if str(trigger_source).lower() == "manual":
            import_lock_acquired = delivery_import_lock.acquire(timeout=2)
        else:
            import_lock_acquired = delivery_import_lock.acquire(blocking=False)

        if not import_lock_acquired:
            raise RuntimeError(
                "Ya hay una importacion de Proconsi en curso. Espera a que termine y vuelve a intentarlo."
            )

        serialize_background_jobs = should_serialize_background_db_jobs(
            self.config.get("SQLALCHEMY_DATABASE_URI")
        )
        if serialize_background_jobs:
            if str(trigger_source).lower() == "manual":
                lock_acquired = background_db_job_lock.acquire(timeout=10)
            else:
                lock_acquired = background_db_job_lock.acquire(blocking=False)

            if not lock_acquired:
                raise RuntimeError(
                    "Otra tarea en segundo plano sigue escribiendo en la base de datos. Espera a que termine y vuelve a intentarlo."
                )

        source_path = resolve_source_path(
            self.config["PROCONSI_DBF_SOURCE_PATH"],
            self.config["PROCONSI_DBF_TABLE_NAME"],
        )
        try:
            snapshot_path = create_snapshot(source_path, self.config["PROCONSI_SNAPSHOT_DIR"])
            import_run = DeliveryImportRun(
                source_path=str(source_path),
                snapshot_path=str(snapshot_path),
                status="running",
            )
            db.session.add(import_run)
            db.session.commit()

            mapping = load_mapping(self.config["PROCONSI_MAPPING_FILE"])
            date_formats = mapping.get("_meta", {}).get("date_formats", ["%Y-%m-%d", "%d/%m/%Y"])
            pending_values = mapping.get("_meta", {}).get("pending_values", ["PENDIENTE"])
            rows = read_rows(snapshot_path, encoding=self.config["PROCONSI_DBF_ENCODING"])
            imported = 0
            updated = 0
            deactivated = 0
            processed = 0
            seen_keys = set()

            for row in rows:
                external_order_id = str(mapped_value(row, mapping, "order_id") or "").strip()
                if not external_order_id:
                    continue

                external_line_id = str(mapped_value(row, mapping, "line_id") or "1").strip() or "1"
                seen_keys.add((external_order_id, external_line_id))
                source_status = str(mapped_value(row, mapping, "status") or "").strip()
                is_pending = is_pending_status(source_status, pending_values)
                product_code = normalize_product(mapped_value(row, mapping, "product")) or ""
                quantity_liters = parse_int(mapped_value(row, mapping, "liters")) or 0
                customer = self._get_or_create_customer(row, mapping)
                location, location_changed = self._get_or_create_location(row, mapping, customer)

                payload = {
                    "external_order_id": external_order_id,
                    "external_line_id": external_line_id,
                    "source_status": source_status,
                    "delivery_date": parse_date(mapped_value(row, mapping, "delivery_date"), date_formats),
                    "order_date": parse_date(mapped_value(row, mapping, "order_date"), date_formats),
                    "product_code": product_code,
                    "quantity_liters": quantity_liters,
                    "is_pending": is_pending,
                    "candidate_for_routing": bool(is_pending),
                    "customer_id": customer.id,
                    "location_id": location.id,
                    "raw_payload_json": json.dumps(row, default=str, ensure_ascii=False),
                }

                existing = DeliveryOrder.query.filter_by(
                    external_order_id=external_order_id,
                    external_line_id=external_line_id,
                ).first()
                if existing:
                    changed = self._apply_order_update(existing, payload, import_run.id)
                    if changed or location_changed:
                        updated += 1
                else:
                    order = DeliveryOrder(
                        import_run_id=import_run.id,
                        source_type="imported",
                        is_manual=False,
                        review_state="pending_review" if is_pending else "excluded",
                        review_reason=None if is_pending else "no_pendiente_en_origen",
                        **payload,
                    )
                    db.session.add(order)
                    imported += 1

                processed += 1
                if processed % self.BATCH_SIZE == 0:
                    import_run.rows_read = processed
                    import_run.rows_imported = imported
                    import_run.rows_updated = updated
                    db.session.commit()

            deactivated = self._deactivate_missing_imported_orders(seen_keys, import_run.id)

            import_run.status = "ok"
            import_run.rows_read = processed
            import_run.rows_imported = imported
            import_run.rows_updated = updated
            import_run.finished_at = datetime.utcnow()
            db.session.commit()
            import_run.rows_deactivated = deactivated
            logger.info(
                "Importacion Proconsi completada. read=%s imported=%s updated=%s deactivated=%s trigger=%s",
                len(rows),
                imported,
                updated,
                deactivated,
                trigger_source,
            )
            return import_run
        except Exception as exc:
            db.session.rollback()
            if import_run is not None:
                import_run.status = "error"
                import_run.error_message = str(exc)
                import_run.finished_at = datetime.utcnow()
                db.session.add(import_run)
                db.session.commit()
            logger.exception("Fallo importando pedidos de Proconsi")
            raise
        finally:
            if import_lock_acquired:
                try:
                    delivery_import_lock.release()
                except RuntimeError:
                    pass
            if lock_acquired:
                try:
                    background_db_job_lock.release()
                except RuntimeError:
                    pass

    def _get_or_create_customer(self, row, mapping):
        code = str(mapped_value(row, mapping, "customer_code") or "").strip() or None
        name = str(mapped_value(row, mapping, "customer_name") or "Cliente sin nombre").strip()
        phone = str(mapped_value(row, mapping, "phone") or "").strip() or None

        customer = None
        with db.session.no_autoflush:
            if code:
                customer = DeliveryCustomer.query.filter_by(external_customer_code=code).first()
            if not customer:
                customer = DeliveryCustomer.query.filter_by(name=name).first()

        if customer:
            customer.name = name or customer.name
            customer.phone = phone or customer.phone
            return customer

        customer = DeliveryCustomer(external_customer_code=code, name=name, phone=phone)
        db.session.add(customer)
        db.session.flush()
        return customer

    def _legacy_location_match(self, customer, address_line, postal_code, city, province, resolved_address_key):
        if not address_line:
            return None
        if not resolved_address_key:
            return None
        candidates = (
            DeliveryLocation.query
            .filter_by(customer_id=customer.id, postal_code=postal_code, city=city)
            .all()
        )
        for candidate in candidates:
            if province and candidate.province and candidate.province != province:
                continue
            candidate_key = sync_resolved_address_key(candidate)
            if candidate_key and candidate_key == resolved_address_key:
                return candidate
        return None

    def _get_or_create_location(self, row, mapping, customer):
        address_line = compose_address_line(
            mapped_value(row, mapping, "address"),
            mapped_value(row, mapping, "address_number"),
            mapped_value(row, mapping, "address_extra"),
            mapped_value(row, mapping, "road_type"),
        )
        postal_code = str(mapped_value(row, mapping, "postal_code") or "").strip() or None
        city = str(mapped_value(row, mapping, "city") or "").strip() or None
        province = str(mapped_value(row, mapping, "province") or "").strip() or None
        raw_address = build_raw_address(address_line, postal_code, city, province)
        resolved_address_key = build_resolved_address_key(address_line, postal_code, city, province)

        with db.session.no_autoflush:
            location = DeliveryLocation.query.filter_by(
                customer_id=customer.id,
                address_line=address_line,
                postal_code=postal_code,
                city=city,
            ).first()
            if not location:
                location = self._legacy_location_match(
                    customer,
                    address_line,
                    postal_code,
                    city,
                    province,
                    resolved_address_key,
                )
        location_changed = False
        if not location:
            location = DeliveryLocation(
                customer_id=customer.id,
                address_line=address_line,
                postal_code=postal_code,
                city=city,
                province=province,
                raw_address=raw_address,
            )
            db.session.add(location)
            db.session.flush()
            location_changed = True

        for field, value in (
            ("address_line", address_line),
            ("postal_code", postal_code),
            ("city", city),
            ("province", province),
            ("raw_address", raw_address),
        ):
            if getattr(location, field) != value:
                setattr(location, field, value)
                location_changed = True

        resolved_key = sync_resolved_address_key(location)
        if (
            location.manual_lat is not None
            and location.manual_lon is not None
            and location.validation_state == "confirmed_manual"
        ):
            before = (
                location.lat,
                location.lon,
                location.manual_lat,
                location.manual_lon,
                location.manual_label,
                location.geocode_status,
                location.geocode_source,
                location.geocode_confidence,
                location.matched_address,
                location.validation_state,
                location.validation_notes,
            )
            apply_manual_resolution(
                location,
                location.manual_lat,
                location.manual_lon,
                label=location.manual_label or location.matched_address or location.raw_address,
                source="manual",
            )
            after = (
                location.lat,
                location.lon,
                location.manual_lat,
                location.manual_lon,
                location.manual_label,
                location.geocode_status,
                location.geocode_source,
                location.geocode_confidence,
                location.matched_address,
                location.validation_state,
                location.validation_notes,
            )
            location_changed = location_changed or before != after
        else:
            learned = find_learned_manual_location(
                customer.id,
                resolved_key,
                exclude_location_id=location.id,
            )
            if learned:
                before = (
                    location.lat,
                    location.lon,
                    location.manual_lat,
                    location.manual_lon,
                    location.manual_label,
                    location.geocode_status,
                    location.geocode_source,
                    location.geocode_confidence,
                    location.matched_address,
                    location.validation_state,
                    location.validation_notes,
                )
                apply_manual_resolution(
                    location,
                    learned.manual_lat,
                    learned.manual_lon,
                    label=learned.manual_label or learned.matched_address or learned.raw_address,
                    source="reused_manual",
                )
                after = (
                    location.lat,
                    location.lon,
                    location.manual_lat,
                    location.manual_lon,
                    location.manual_label,
                    location.geocode_status,
                    location.geocode_source,
                    location.geocode_confidence,
                    location.matched_address,
                    location.validation_state,
                    location.validation_notes,
                )
                location_changed = location_changed or before != after
            else:
                learned_library = find_learned_library_location(
                    resolved_key,
                    exclude_location_id=location.id,
                )
                if learned_library:
                    before = (
                        location.lat,
                        location.lon,
                        location.manual_lat,
                        location.manual_lon,
                        location.manual_label,
                        location.geocode_status,
                        location.geocode_source,
                        location.geocode_confidence,
                        location.matched_address,
                        location.validation_state,
                        location.validation_notes,
                    )
                    apply_manual_resolution(
                        location,
                        learned_library.manual_lat,
                        learned_library.manual_lon,
                        label=learned_library.manual_label or learned_library.matched_address or learned_library.raw_address,
                        source="reused_library",
                    )
                    after = (
                        location.lat,
                        location.lon,
                        location.manual_lat,
                        location.manual_lon,
                        location.manual_label,
                        location.geocode_status,
                        location.geocode_source,
                        location.geocode_confidence,
                        location.matched_address,
                        location.validation_state,
                        location.validation_notes,
                    )
                    location_changed = location_changed or before != after
                else:
                    # Do not geocode imported backlogs synchronously. Import first,
                    # then let the user validate only the orders that matter today.
                    before = (
                        location.lat,
                        location.lon,
                        location.manual_lat,
                        location.manual_lon,
                        location.manual_label,
                        location.geocode_status,
                        location.geocode_source,
                        location.geocode_confidence,
                        location.matched_address,
                        location.validation_state,
                        location.validation_notes,
                    )
                    clear_manual_resolution(location)
                    clear_non_manual_resolution(location)
                    after = (
                        location.lat,
                        location.lon,
                        location.manual_lat,
                        location.manual_lon,
                        location.manual_label,
                        location.geocode_status,
                        location.geocode_source,
                        location.geocode_confidence,
                        location.matched_address,
                        location.validation_state,
                        location.validation_notes,
                    )
                    location_changed = location_changed or before != after
        db.session.flush()
        return location, location_changed

    def _apply_order_update(self, existing, payload, import_run_id):
        tracked_fields = [
            "source_status",
            "delivery_date",
            "order_date",
            "product_code",
            "quantity_liters",
            "is_pending",
            "candidate_for_routing",
            "customer_id",
            "location_id",
            "raw_payload_json",
        ]
        changed = False
        for field in tracked_fields:
            if getattr(existing, field) != payload[field]:
                setattr(existing, field, payload[field])
                changed = True

        existing.import_run_id = import_run_id
        if not payload["is_pending"]:
            existing.review_state = "excluded"
            existing.review_reason = "no_pendiente_en_origen"
        elif changed:
            if existing.review_state == "included":
                self._mark_related_routes_stale(existing)
            existing.review_state = "pending_review"
            existing.review_reason = None

        return changed

    def _mark_related_routes_stale(self, order):
        for route_stop in order.route_stops.all():
            if route_stop.route_plan.status in {"draft", "validated"}:
                route_stop.route_plan.status = "stale"

    def _deactivate_missing_imported_orders(self, seen_keys, import_run_id):
        if not seen_keys:
            return 0

        deactivated = 0
        active_imported_orders = (
            DeliveryOrder.query.filter_by(source_type="imported", is_manual=False, is_pending=True).all()
        )
        for order in active_imported_orders:
            order_key = (
                str(order.external_order_id or "").strip(),
                str(order.external_line_id or "1").strip() or "1",
            )
            if order_key in seen_keys:
                continue
            if order.review_state == "included":
                self._mark_related_routes_stale(order)
            order.is_pending = False
            order.candidate_for_routing = False
            order.review_state = "excluded"
            order.review_reason = "no_en_importacion_actual"
            order.import_run_id = import_run_id
            deactivated += 1
        return deactivated
