import unittest
from unittest.mock import patch

from models import DeliveryLocation
from services.delivery_geocoding_service import DeliveryGeocodingService


class DeliveryGeocodingRulesTest(unittest.TestCase):
    def setUp(self):
        self.service = DeliveryGeocodingService(
            config={
                "GEOCODE_PROVIDER": "geoapify",
                "GEOAPIFY_API_KEY": "test-key",
                "GEOCODE_AUTO_VALIDATE_THRESHOLD": 0.92,
            }
        )

    def test_precise_result_requires_street_and_house_number(self):
        location = DeliveryLocation(
            address_line="Plaza Mayor 1",
            postal_code="10003",
            city="Caceres",
            province="Caceres",
        )
        result = {
            "display_name": "Plaza Mayor, 1, 10003 Caceres, Spain",
            "address": {
                "road": "Plaza Mayor",
                "housenumber": "1",
                "postcode": "10003",
                "city": "Caceres",
            },
        }

        self.assertTrue(self.service._result_has_precise_street_number(location, result))

    def test_city_level_result_is_not_precise_enough(self):
        location = DeliveryLocation(
            address_line="Plaza Mayor 1",
            postal_code="10003",
            city="Caceres",
            province="Caceres",
        )
        result = {
            "display_name": "10003 Caceres, Spain",
            "address": {
                "postcode": "10003",
                "city": "Caceres",
            },
        }

        self.assertFalse(self.service._result_has_precise_street_number(location, result))

    def test_rural_special_address_is_ignored_for_auto_validation(self):
        location = DeliveryLocation(
            address_line="FINCA LAS TORRECILLAS",
            postal_code="10800",
            city="Coria",
            province="Caceres",
        )

        self.assertTrue(self.service._looks_like_special_rural_address(location))

    def test_abbreviated_street_type_keeps_high_confidence_when_number_matches(self):
        location = DeliveryLocation(
            address_line="Calle Real 1",
            postal_code="10320",
            city="Bohonal de Ibor",
            province="Caceres",
            raw_address="Calle Real 1, 10320, Bohonal de Ibor, Caceres, Espana",
        )
        result = {
            "display_name": "Cl Real, 1, 10320 Bohonal De Ibor, Spain",
            "importance": 0.45,
            "address": {
                "road": "Cl Real",
                "housenumber": "1",
                "postcode": "10320",
                "city": "Bohonal de Ibor",
            },
        }

        score = self.service._score_match(location, result)

        self.assertTrue(self.service._result_has_precise_street_number(location, result))
        self.assertGreaterEqual(score, 0.92)

    def test_global_library_reuses_manual_resolution_across_customers(self):
        location = DeliveryLocation(
            id=99,
            customer_id=2,
            address_line="Calle Real 1",
            postal_code="10320",
            city="Bohonal de Ibor",
            province="Caceres",
        )
        learned = DeliveryLocation(
            id=10,
            customer_id=1,
            address_line="Calle Real 1",
            postal_code="10320",
            city="Bohonal de Ibor",
            province="Caceres",
            manual_lat=39.7,
            manual_lon=-5.9,
            manual_label="Calle Real, 1, 10320 Bohonal de Ibor, Spain",
        )

        with patch("services.delivery_geocoding_service.find_learned_manual_location", return_value=None), patch(
            "services.delivery_geocoding_service.find_learned_library_location",
            return_value=learned,
        ):
            self.service.resolve_location(location)

        self.assertEqual(location.geocode_source, "reused_library")
        self.assertEqual(location.validation_state, "confirmed_manual")
        self.assertEqual(location.lat, 39.7)
        self.assertEqual(location.lon, -5.9)


if __name__ == "__main__":
    unittest.main()
