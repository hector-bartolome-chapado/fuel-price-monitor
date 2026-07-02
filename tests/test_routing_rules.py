import unittest
from unittest.mock import patch

from routing.constraints import validate_route_selection
from routing import planner
from routing.distance_matrix import DistanceMatrixService


class FakeVehicle:
    def __init__(self, product_code="GOB", mixed=False):
        self.product_code = product_code
        self._mixed = mixed

    def is_multi_product_vehicle(self):
        return self._mixed

    def supported_product_codes(self):
        return ["GOA", "GOB"] if self._mixed else [self.product_code]


class RoutingRulesTest(unittest.TestCase):
    def test_route_selection_rejects_incompatible_vehicle_product_pair(self):
        vehicle = FakeVehicle(product_code="GOB", mixed=False)

        errors = validate_route_selection("GOA", vehicle)

        self.assertEqual(
            errors,
            ["La cisterna seleccionada solo admite Gasoleo B."],
        )

    def test_solver_exception_falls_back_to_greedy_mode(self):
        class FakeTimeLimit:
            def FromSeconds(self, _seconds):
                return None

        class FakeSearchParameters:
            def __init__(self):
                self.first_solution_strategy = None
                self.local_search_metaheuristic = None
                self.time_limit = FakeTimeLimit()

        class FakeManager:
            def __init__(self, *_args, **_kwargs):
                pass

        class FakeRoutingModel:
            def __init__(self, _manager):
                pass

            def RegisterTransitCallback(self, _callback):
                return 1

            def SetArcCostEvaluatorOfAllVehicles(self, _index):
                return None

            def SolveWithParameters(self, _params):
                raise SystemError("solver exploded")

        class FakePywrapcp:
            RoutingIndexManager = FakeManager
            RoutingModel = FakeRoutingModel

            @staticmethod
            def DefaultRoutingSearchParameters():
                return FakeSearchParameters()

        class FakeEnums:
            class FirstSolutionStrategy:
                PATH_CHEAPEST_ARC = 1

            class LocalSearchMetaheuristic:
                GUIDED_LOCAL_SEARCH = 1

        with patch.object(planner, "pywrapcp", FakePywrapcp), patch.object(
            planner, "routing_enums_pb2", FakeEnums
        ):
            self.assertIsNone(planner._solve_tsp_order([[0, 1, 2], [1, 0, 3], [2, 3, 0]]))

    def test_distance_matrix_replaces_none_values_with_fallback_distances(self):
        service = DistanceMatrixService(provider="openrouteservice", api_key="test-key")
        points = [(40.0, -6.0), (40.1, -6.1)]

        with patch.object(service, "_build_ors_matrix", return_value=[[0.0, None], [None, 0.0]]):
            matrix = service.build_matrix(points)

        self.assertIsInstance(matrix[0][1], float)
        self.assertIsInstance(matrix[1][0], float)
        self.assertGreater(matrix[0][1], 0.0)


if __name__ == "__main__":
    unittest.main()
