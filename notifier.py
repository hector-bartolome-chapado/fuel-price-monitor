"""
WhatsApp notification module using CallMeBot API.
Sends daily summaries and stock alerts.
"""
import logging
import urllib.parse
import requests

logger = logging.getLogger(__name__)


class WhatsAppNotifier:
    """Send WhatsApp messages via CallMeBot free API."""

    API_URL = "https://api.callmebot.com/whatsapp.php"

    def __init__(self, phone, api_key):
        self.phone = phone
        self.api_key = api_key
        self.enabled = bool(phone and api_key)

    def send_message(self, message):
        """
        Send a WhatsApp message.

        Args:
            message: Text message to send.

        Returns:
            True if sent successfully.
        """
        if not self.enabled:
            logger.warning("WhatsApp notifications not configured.")
            return False

        try:
            params = {
                "phone": self.phone,
                "text": message,
                "apikey": self.api_key,
            }
            response = requests.get(self.API_URL, params=params, timeout=30)

            if response.status_code == 200:
                logger.info("WhatsApp message sent successfully.")
                return True
            else:
                logger.error(
                    "WhatsApp send failed: %s %s",
                    response.status_code,
                    response.text[:200],
                )
                return False

        except Exception as e:
            logger.error("WhatsApp error: %s", str(e))
            return False

    def send_daily_summary(self, best_prices, tank_levels, alerts):
        """
        Send the daily price summary.

        Args:
            best_prices: dict mapping product -> list of (supplier, price) tuples
            tank_levels: dict mapping product -> current level in liters
            alerts: list of alert messages
        """
        lines = ["â›½ *RESUMEN DIARIO DE PRECIOS*", ""]

        for product, prices in best_prices.items():
            product_names = {"GOA": "GasÃ³leo A", "GOB": "GasÃ³leo B", "SP95": "Sin Plomo 95"}
            name = product_names.get(product, product)
            lines.append(f"ðŸ”¹ *{name}*")

            for i, (supplier, price_m3, final_price) in enumerate(prices[:3]):
                medal = ["ðŸ¥‡", "ðŸ¥ˆ", "ðŸ¥‰"][i] if i < 3 else "  "
                lines.append(f"  {medal} {supplier}: {price_m3:.2f} â‚¬/mÂ³ â†’ {final_price:.3f} â‚¬/L")

            lines.append("")

        # Tank levels
        if tank_levels:
            lines.append("ðŸ“Š *NIVELES DE TANQUES*")
            for product, level in tank_levels.items():
                product_names = {"GOA": "GasÃ³leo A", "GOB": "GasÃ³leo B", "SP95": "Sin Plomo 95"}
                name = product_names.get(product, product)
                lines.append(f"  {name}: {level:,}L")
            lines.append("")

        # Alerts
        if alerts:
            lines.append("âš ï¸ *ALERTAS*")
            for alert in alerts:
                lines.append(f"  ðŸ”´ {alert}")

        message = "\n".join(lines)
        return self.send_message(message)

    def send_stock_alert(self, product, level, threshold):
        """Send immediate low stock alert."""
        product_names = {"GOA": "GasÃ³leo A", "GOB": "GasÃ³leo B", "SP95": "Sin Plomo 95"}
        name = product_names.get(product, product)

        message = (
            f"ðŸš¨ *ALERTA DE STOCK BAJO*\n\n"
            f"â›½ {name}\n"
            f"ðŸ“‰ Nivel actual: {level:,}L\n"
            f"âš ï¸ Umbral mÃ­nimo: {threshold:,}L\n\n"
            f"Hay que pedir cisterna urgentemente."
        )
        return self.send_message(message)
