"""Distance matrix providers with OpenRouteService fallback."""
from __future__ import annotations

import math
import requests


def haversine_km(a, b):
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(h))


class DistanceMatrixService:
    def __init__(self, provider="openrouteservice", api_key=""):
        self.provider = provider
        self.api_key = api_key

    def build_matrix(self, points):
        if self.provider == "openrouteservice" and self.api_key:
            try:
                matrix = self._build_ors_matrix(points)
                return self._sanitize_matrix(points, matrix)
            except Exception:
                pass
        return self._build_fallback_matrix(points)

    def _sanitize_matrix(self, points, matrix):
        fallback = self._build_fallback_matrix(points)
        normalized = []
        for row_idx, row in enumerate(matrix):
            normalized_row = []
            for col_idx, value in enumerate(row):
                normalized_row.append(fallback[row_idx][col_idx] if value is None else value)
            normalized.append(normalized_row)
        return normalized

    def _build_ors_matrix(self, points):
        response = requests.post(
            "https://api.openrouteservice.org/v2/matrix/driving-car",
            headers={
                "Authorization": self.api_key,
                "Content-Type": "application/json",
            },
            json={
                "locations": [[point[1], point[0]] for point in points],
                "metrics": ["distance"],
                "units": "km",
            },
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        return payload["distances"]

    def _build_fallback_matrix(self, points):
        matrix = []
        for point_a in points:
            row = []
            for point_b in points:
                if point_a == point_b:
                    row.append(0.0)
                else:
                    row.append(round(haversine_km(point_a, point_b) * 1.18, 3))
            matrix.append(row)
        return matrix
