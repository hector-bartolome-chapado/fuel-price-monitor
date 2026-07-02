"""Validation helpers for route calculation."""

_PRODUCT_LABELS = {
    "GOA": "Gasoleo A",
    "GOB": "Gasoleo B",
    "SP95": "Sin Plomo 95",
    "MIXED": "mezcla GOA/GOB",
}


def validate_route_selection(product_code, vehicle):
    errors = []
    if vehicle and product_code and not vehicle.is_multi_product_vehicle():
        expected = (vehicle.product_code or "").upper()
        current = (product_code or "").upper()
        if expected and current and current != expected:
            errors.append(f"La cisterna seleccionada solo admite {_PRODUCT_LABELS.get(expected, expected)}.")
    return errors


def validate_route_inputs(orders, vehicle, gas_centers, selected_product_code=None):
    errors = []
    if not orders:
        selected_label = _PRODUCT_LABELS.get((selected_product_code or "").upper())
        if selected_label and (selected_product_code or "").upper() != "MIXED":
            errors.append(f"No hay pedidos incluidos de {selected_label} para calcular la ruta.")
        else:
            errors.append("No hay pedidos incluidos para calcular la ruta.")
    if not vehicle:
        errors.append("No hay vehiculo activo para el producto seleccionado.")
    if len(gas_centers) != 2:
        errors.append("Deben existir exactamente 2 gasocentros activos.")

    product_codes = {order.product_code for order in orders}
    supported_products = set(vehicle.supported_product_codes()) if vehicle else set()

    if vehicle and not supported_products.issuperset(product_codes):
        errors.append(
            "Hay pedidos con productos no compatibles con el vehiculo: "
            + ", ".join(sorted(product_codes - supported_products))
        )

    if vehicle and not vehicle.is_multi_product_vehicle() and len(product_codes) > 1:
        errors.append("La ruta no puede mezclar productos para este vehiculo.")

    missing_coords = [order.id for order in orders if order.location.lat is None or order.location.lon is None]
    if missing_coords:
        errors.append(
            "Hay pedidos sin coordenadas validas: " + ", ".join(str(order_id) for order_id in missing_coords)
        )

    if vehicle:
        capacities = vehicle.capacity_by_product()
        oversized = [
            order.id for order in orders
            if order.quantity_liters > capacities.get(order.product_code, 0)
        ]
        if oversized:
            errors.append(
                "Hay pedidos que superan la capacidad del compartimento del camion: "
                + ", ".join(str(order_id) for order_id in oversized)
            )
    return errors
