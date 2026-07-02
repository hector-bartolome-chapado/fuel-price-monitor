"""Build Google Maps links for driver-friendly route chunks."""
from __future__ import annotations

from urllib.parse import urlencode
from flask import current_app

from models import DeliveryRouteStop


def _coord(point):
    return f"{point.lat:.6f},{point.lon:.6f}"


def build_directions_link(origin, destination, waypoints):
    params = {
        "api": 1,
        "origin": _coord(origin),
        "destination": _coord(destination),
        "travelmode": current_app.config.get("GOOGLE_MAPS_TRAVELMODE", "driving"),
    }
    if waypoints:
        params["waypoints"] = "|".join(_coord(point) for point in waypoints)
    return "https://www.google.com/maps/dir/?" + urlencode(params)


def build_segments(route_plan, max_deliveries=None):
    max_deliveries = max_deliveries or current_app.config.get("ROUTE_MAX_STOPS_PER_MAPS_LINK", 8)
    ordered_stops = list(route_plan.route_stops.order_by(DeliveryRouteStop.stop_order.asc()).all())
    if len(ordered_stops) < 2:
        return []

    segments = []
    start_stop = ordered_stops[0]
    chunk = []
    delivery_count = 0

    for stop in ordered_stops[1:]:
        chunk.append(stop)
        if stop.stop_type == "delivery":
            delivery_count += 1
        is_terminal = stop.stop_type == "base_end"
        if delivery_count >= max_deliveries or is_terminal:
            destination = chunk[-1]
            waypoints = chunk[:-1]
            segments.append(
                {
                    "segment_id": len(segments) + 1,
                    "origin": start_stop,
                    "destination": destination,
                    "stops": list(chunk),
                    "delivery_count": sum(1 for item in chunk if item.stop_type == "delivery"),
                    "link": build_directions_link(start_stop, destination, waypoints),
                }
            )
            start_stop = destination
            chunk = []
            delivery_count = 0
    return segments
