"""Persist route plans and calculate optimized delivery routes."""
from __future__ import annotations

from datetime import date

from flask import current_app

from models import (
    DeliveryGasCenter,
    DeliveryOrder,
    DeliveryRoutePlan,
    DeliveryRouteStop,
    DeliveryVehicle,
    db,
)
from routing.constraints import validate_route_inputs
from routing.planner import PointRef, plan_route


class DeliveryRoutingService:
    def __init__(self, config=None):
        self.config = config or current_app.config

    def calculate(self, route_date: date, product_code: str, vehicle_id: int):
        vehicle = DeliveryVehicle.query.get(vehicle_id)
        query = DeliveryOrder.query.filter_by(review_state="included", is_pending=True)
        if vehicle and vehicle.is_multi_product_vehicle():
            query = query.filter(DeliveryOrder.product_code.in_(vehicle.supported_product_codes()))
            route_product_code = "MIXED"
        else:
            query = query.filter_by(product_code=product_code)
            route_product_code = product_code
        orders = (
            query
            .order_by(DeliveryOrder.delivery_date.is_(None), DeliveryOrder.delivery_date.asc(), DeliveryOrder.created_at.asc())
            .all()
        )
        gas_centers = DeliveryGasCenter.query.filter_by(is_active=True).order_by(DeliveryGasCenter.code.asc()).all()
        errors = validate_route_inputs(orders, vehicle, gas_centers, selected_product_code=route_product_code)
        if errors:
            raise ValueError(" ".join(errors))

        DeliveryRoutePlan.query.filter_by(route_date=route_date, product_code=route_product_code, status="draft").update(
            {"status": "stale"}
        )
        db.session.commit()

        base_point = PointRef(
            key="base",
            label=vehicle.start_name,
            lat=vehicle.start_lat,
            lon=vehicle.start_lon,
        )
        result = plan_route(
            base_point=base_point,
            orders=orders,
            gas_centers=gas_centers,
            vehicle=vehicle,
            provider=self.config["ROUTING_PROVIDER"],
            api_key=self.config["ORS_API_KEY"],
        )

        route_plan = DeliveryRoutePlan(
            route_date=route_date,
            product_code=route_product_code,
            vehicle_id=vehicle.id,
            status="draft",
            started_from_base=True,
            returns_to_base=True,
            total_km=result["total_km"],
            total_stops=len(result["stops"]),
            total_deliveries=result["total_deliveries"],
            total_refuels=result["total_refuels"],
            algorithm_version=result["algorithm_version"],
        )
        db.session.add(route_plan)
        db.session.flush()

        for index, stop in enumerate(result["stops"], start=1):
            db.session.add(
                DeliveryRouteStop(
                    route_plan_id=route_plan.id,
                    stop_order=index,
                    stop_type=stop["stop_type"],
                    product_code=stop.get("product_code"),
                    order_id=stop["order"].id if stop["order"] else None,
                    gas_center_id=stop["gas_center"].id if stop["gas_center"] else None,
                    label=stop["label"],
                    lat=stop["lat"],
                    lon=stop["lon"],
                    demand_liters=stop["demand_liters"],
                    remaining_capacity_before=stop.get("remaining_capacity_before"),
                    remaining_capacity_after=stop.get("remaining_capacity_after"),
                    remaining_detail_before=stop.get("remaining_detail_before"),
                    remaining_detail_after=stop.get("remaining_detail_after"),
                    distance_from_prev_km=stop.get("distance_from_prev_km"),
                    cumulative_km=stop.get("cumulative_km", 0),
                )
            )

        db.session.commit()
        return route_plan
