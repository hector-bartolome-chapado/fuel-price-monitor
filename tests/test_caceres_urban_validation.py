import unittest
from unittest.mock import patch, MagicMock

from models import DeliveryLocation
from services.delivery_geocoding_service import DeliveryGeocodingService

class CaceresUrbanValidationTest(unittest.TestCase):
    def setUp(self):
        self.service = DeliveryGeocodingService(config={
            "GEOCODE_PROVIDER": "nominatim",
            "GEOCODE_AUTO_VALIDATE_THRESHOLD": 0.9,
        })

    @patch('services.delivery_geocoding_service.find_learned_manual_location', return_value=None)
    @patch('services.delivery_geocoding_service.find_learned_library_location', return_value=None)
    @patch('services.delivery_geocoding_service.DeliveryGeocodingService._geocode')
    def test_invalid_caceres_address_fails_early(self, mock_geocode, mock_lib, mock_manual):
        # No house number -> should fail validation early
        loc = DeliveryLocation(
            address_line="Calle Mayor",
            city="Caceres",
            postal_code="10001",
            province="Caceres",
        )
        result = self.service.resolve_location(loc)
        self.assertEqual(result.geocode_status, "failed")
        self.assertEqual(result.validation_state, "pending_validation")
        note = result.validation_notes.lower()
        self.assertIn("sin calle", note)
        self.assertIn("mero", note)
        # Ensure no external geocode call was made
        mock_geocode.assert_not_called()

    @patch('services.delivery_geocoding_service.find_learned_manual_location', return_value=None)
    @patch('services.delivery_geocoding_service.find_learned_library_location', return_value=None)
    @patch('services.delivery_geocoding_service.DeliveryGeocodingService._geocode')
    def test_valid_caceres_address_proceeds(self, mock_geocode, mock_lib, mock_manual):
        # Provide a simple mocked geocode result with street and number
        mock_geocode.return_value = [
            {
                "display_name": "Calle Mayor 12, 10001 CÃ¡ceres, Spain",
                "lat": 39.5,
                "lon": -6.4,
                "importance": 0.5,
                "address": {"road": "Calle Mayor", "housenumber": "12"},
            }
        ]
        loc = DeliveryLocation(
            address_line="Calle Mayor 12",
            city="Caceres",
            postal_code="10001",
            province="Caceres",
        )
        result = self.service.resolve_location(loc)
        # Should reach geocoding path and be resolved
        self.assertEqual(result.geocode_status, "resolved")
        self.assertEqual(result.validation_state, "auto_validated")
        self.assertIsNotNone(result.lat)
        self.assertIsNotNone(result.lon)
        mock_geocode.assert_called()

    @patch('services.delivery_geocoding_service.find_learned_manual_location', return_value=None)
    @patch('services.delivery_geocoding_service.find_learned_library_location', return_value=None)
    @patch('services.delivery_geocoding_service.DeliveryGeocodingService._geocode')
    def test_non_caceres_address_skips_strict_validation(self, mock_geocode, mock_lib, mock_manual):
        # Address without number but city not CÃ¡ceres should be processed normally
        mock_geocode.return_value = []  # No results -> will fall to failed path after early checks
        loc = DeliveryLocation(
            address_line="Plaza Mayor",
            city="Badajoz",
            postal_code="06001",
            province="Badajoz",
        )
        result = self.service.resolve_location(loc)
        # Since we mocked geocode to return empty, we expect pending_validation but not the urban note
        self.assertEqual(result.validation_state, "pending_validation")
        self.assertNotIn("caceres", (result.validation_notes or "").lower())

if __name__ == "__main__":
    unittest.main()
