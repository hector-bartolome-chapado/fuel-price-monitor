"""Route sequence planner with OR-Tools and greedy fallback."""
from __future__ import annotations

from dataclasses import dataclass
import logging

try:
    from ortools.constraint_solver import pywrapcp, routing_enums_pb2
except Exception:  # pragma: no cover - optional at runtime
    pywrapcp = None
    routing_enums_pb2 = None

from routing.distance_matrix import DistanceMatrixService

logger = logging.getLogger(__name__)


@dataclass
class PointRef:
    key: str
    label: str
    lat: float
    lon: float


def _product_label(code):
    return {
        "GOA": "Gasoleo A",
        "GOB": "Gasoleo B",
        "SP95": "Sin Plomo 95",
        "MIXED": "Mixta GOA/GOB",
    }.get(code, code)


def _format_capacity_state(state):
    return " | ".join(f"{code} {liters}L" for code, liters in state.items() if liters is not None)


def _total_capacity(state):
    return sum(int(value or 0) for value in state.values())


def _build_routing_context(base_point, orders, gas_centers, provider, api_key):
    delivery_points = [
        PointRef(
            key=f"order:{order.id}",
            label=f"{order.customer.name} ({order.quantity_liters}L {_product_label(order.product_code)})",
            lat=order.location.lat,
            lon=order.location.lon,
        )
        for order in orders
    ]
    gas_points = [
        PointRef(
            key=f"gas:{gas_center.id}",
            label=gas_center.name,
            lat=gas_center.lat,
            lon=gas_center.lon,
        )
        for gas_center in gas_centers
    ]

    all_points = [base_point] + delivery_points + gas_points
    point_index = {point.key: idx for idx, point in enumerate(all_points)}
    distance_service = DistanceMatrixService(provider=provider, api_key=api_key)
    matrix = distance_service.build_matrix([(point.lat, point.lon) for point in all_points])
    delivery_matrix = [[matrix[i][j] for j in range(len(delivery_points) + 1)] for i in range(len(delivery_points) + 1)]
    return {
        "delivery_points": delivery_points,
        "all_points": all_points,
        "point_index": point_index,
        "matrix": matrix,
        "delivery_matrix": delivery_matrix,
    }


def _build_route_from_order_sequence(base_point, ordered_orders, gas_centers, vehicle, matrix, point_index):
    vehicle_capacities = vehicle.capacity_by_product()
    current_state = dict(vehicle_capacities)
    stops = [
        {
            "stop_type": "base_start",
            "product_code": None,
            "label": base_point.label,
            "lat": base_point.lat,
            "lon": base_point.lon,
            "demand_liters": 0,
            "order": None,
            "gas_center": None,
            "remaining_capacity_before": _total_capacity(current_state),
            "remaining_capacity_after": _total_capacity(current_state),
            "remaining_detail_before": _format_capacity_state(current_state),
            "remaining_detail_after": _format_capacity_state(current_state),
        }
    ]
    current_key = base_point.key
    total_distance = 0.0

    for order in ordered_orders:
        order_key = f"order:{order.id}"
        product_code = order.product_code
        required = order.quantity_liters

        if required > current_state.get(product_code, 0):
            best_gas = min(
                gas_centers,
                key=lambda item: (
                    matrix[point_index[current_key]][point_index[f"gas:{item.id}"]]
                    + matrix[point_index[f"gas:{item.id}"]][point_index[order_key]]
                ),
            )
            gas_key = f"gas:{best_gas.id}"
            distance_to_gas = matrix[point_index[current_key]][point_index[gas_key]]
            total_distance += distance_to_gas
            before_state = dict(current_state)
            current_state[product_code] = vehicle_capacities[product_code]
            stops.append(
                {
                    "stop_type": "refuel",
                    "product_code": product_code,
                    "label": f"{best_gas.name} recarga {_product_label(product_code)}",
                    "lat": best_gas.lat,
                    "lon": best_gas.lon,
                    "demand_liters": 0,
                    "order": None,
                    "gas_center": best_gas,
                    "distance_from_prev_km": round(distance_to_gas, 3),
                    "remaining_capacity_before": _total_capacity(before_state),
                    "remaining_capacity_after": _total_capacity(current_state),
                    "remaining_detail_before": _format_capacity_state(before_state),
                    "remaining_detail_after": _format_capacity_state(current_state),
                    "cumulative_km": round(total_distance, 3),
                }
            )
            current_key = gas_key

        distance_to_order = matrix[point_index[current_key]][point_index[order_key]]
        total_distance += distance_to_order
        before_state = dict(current_state)
        current_state[product_code] = current_state.get(product_code, 0) - required
        stops.append(
            {
                "stop_type": "delivery",
                "product_code": product_code,
                "label": f"{order.customer.name} ({required}L {_product_label(product_code)})",
                "lat": order.location.lat,
                "lon": order.location.lon,
                "demand_liters": required,
                "order": order,
                "gas_center": None,
                "distance_from_prev_km": round(distance_to_order, 3),
                "remaining_capacity_before": _total_capacity(before_state),
                "remaining_capacity_after": _total_capacity(current_state),
                "remaining_detail_before": _format_capacity_state(before_state),
                "remaining_detail_after": _format_capacity_state(current_state),
                "cumulative_km": round(total_distance, 3),
            }
        )
        current_key = order_key

    distance_to_base = matrix[point_index[current_key]][point_index[base_point.key]]
    total_distance += distance_to_base
    stops.append(
        {
            "stop_type": "base_end",
            "product_code": None,
            "label": base_point.label,
            "lat": base_point.lat,
            "lon": base_point.lon,
            "demand_liters": 0,
            "order": None,
            "gas_center": None,
            "distance_from_prev_km": round(distance_to_base, 3),
            "remaining_capacity_before": _total_capacity(current_state),
            "remaining_capacity_after": _total_capacity(current_state),
            "remaining_detail_before": _format_capacity_state(current_state),
            "remaining_detail_after": _format_capacity_state(current_state),
            "cumulative_km": round(total_distance, 3),
        }
    )
    return {
        "stops": stops,
        "total_km": round(total_distance, 3),
        "total_deliveries": len([stop for stop in stops if stop["stop_type"] == "delivery"]),
        "total_refuels": len([stop for stop in stops if stop["stop_type"] == "refuel"]),
    }


def _solve_tsp_order(matrix):
    size = len(matrix)
    if pywrapcp is None or routing_enums_pb2 is None or size <= 2:
        return None
    try:
        manager = pywrapcp.RoutingIndexManager(size, 1, 0)
        routing = pywrapcp.RoutingModel(manager)

        def distance_callback(from_index, to_index):
            from_node = manager.IndexToNode(from_index)
            to_node = manager.IndexToNode(to_index)
            return int(matrix[from_node][to_node] * 1000)

        transit_index = routing.RegisterTransitCallback(distance_callback)
        routing.SetArcCostEvaluatorOfAllVehicles(transit_index)

        search_parameters = pywrapcp.DefaultRoutingSearchParameters()
        search_parameters.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
        search_parameters.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
        search_parameters.time_limit.FromSeconds(2)

        solution = routing.SolveWithParameters(search_parameters)
    except Exception as exc:  # pragma: no cover - native solver/runtime dependent
        logger.warning("OR-Tools fallo al ordenar la ruta; usando fallback greedy: %s", exc)
        return None
    if not solution:
        return None

    order = []
    index = routing.Start(0)
    while not routing.IsEnd(index):
        node = manager.IndexToNode(index)
        if node != 0:
            order.append(node)
        index = solution.Value(routing.NextVar(index))
    return order


def _greedy_order(matrix):
    remaining = set(range(1, len(matrix)))
    current = 0
    order = []
    while remaining:
        next_node = min(remaining, key=lambda idx: matrix[current][idx])
        order.append(next_node)
        remaining.remove(next_node)
        current = next_node
    return order


def plan_route(base_point, orders, gas_centers, vehicle, provider="openrouteservice", api_key=""):
    """Return stops and summary for a route, including mixed-product vehicles."""
    context = _build_routing_context(base_point, orders, gas_centers, provider, api_key)
    matrix = context["matrix"]
    point_index = context["point_index"]
    delivery_matrix = context["delivery_matrix"]
    solver_order = _solve_tsp_order(delivery_matrix)
    algorithm_version = "ortools+capacity" if solver_order else "fallback_greedy"
    ordered_indices = solver_order or _greedy_order(delivery_matrix)
    ordered_orders = [orders[idx - 1] for idx in ordered_indices]
    greedy_orders = [orders[idx - 1] for idx in _greedy_order(delivery_matrix)]

    route = _build_route_from_order_sequence(base_point, ordered_orders, gas_centers, vehicle, matrix, point_index)
    greedy_reference = _build_route_from_order_sequence(base_point, greedy_orders, gas_centers, vehicle, matrix, point_index)
    route["algorithm_version"] = algorithm_version
    route["reference_total_km"] = greedy_reference["total_km"]
    route["reference_total_refuels"] = greedy_reference["total_refuels"]
    route["reference_order_labels"] = [
        f"{order.customer.name} ({order.quantity_liters}L {_product_label(order.product_code)})"
        for order in greedy_orders
    ]
    route["distance_delta_vs_greedy"] = round(greedy_reference["total_km"] - route["total_km"], 3)
    return route


def build_reference_route(base_point, orders, gas_centers, vehicle, provider="openrouteservice", api_key=""):
    """Return the greedy reference route for comparison/auditing."""
    context = _build_routing_context(base_point, orders, gas_centers, provider, api_key)
    greedy_orders = [orders[idx - 1] for idx in _greedy_order(context["delivery_matrix"])]
    return _build_route_from_order_sequence(
        base_point,
        greedy_orders,
        gas_centers,
        vehicle,
        context["matrix"],
        context["point_index"],
    )
