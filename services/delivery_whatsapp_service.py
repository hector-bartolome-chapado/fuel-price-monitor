"""WhatsApp notification service using CallMeBot."""
from __future__ import annotations

import logging
from datetime import datetime

import requests

from models import DeliveryRouteMessage, db
from services.delivery_google_maps_service import build_segments

logger = logging.getLogger(__name__)


class DeliveryWhatsAppService:
    API_URL = "https://api.callmebot.com/whatsapp.php"

    def __init__(self, phone: str, api_key: str):
        self.phone = phone
        self.api_key = api_key
        self.enabled = bool(phone and api_key)

    def send_message(self, text: str) -> tuple[bool, str]:
        if not self.enabled:
            return False, "WhatsApp no configurado"
        try:
            response = requests.get(
                self.API_URL,
                params={"phone": self.phone, "text": text, "apikey": self.api_key},
                timeout=30,
            )
            if response.status_code == 200:
                return True, response.text[:200]
            return False, response.text[:200]
        except Exception as exc:
            logger.exception("Fallo enviando WhatsApp")
            return False, str(exc)

    def send_route_plan(self, route_plan):
        segments = build_segments(route_plan)
        messages = []
        header = (
            f"Ruta {route_plan.route_date:%d/%m/%Y}\n"
            f"Producto: {route_plan.product_code}\n"
            f"Entregas: {route_plan.total_deliveries}\n"
            f"Recargas: {route_plan.total_refuels}\n"
            f"Km estimados: {route_plan.total_km:.1f}"
        )
        messages.append(header)
        for segment in segments:
            stop_labels = " -> ".join(stop.label for stop in segment["stops"])
            messages.append(
                f"Tramo {segment['segment_id']}\n"
                f"Paradas: {segment['delivery_count']}\n"
                f"{stop_labels}\n"
                f"{segment['link']}"
            )

        sent_all = True
        for message in messages:
            ok, info = self.send_message(message)
            log = DeliveryRouteMessage(
                route_plan_id=route_plan.id,
                channel="whatsapp",
                recipient=self.phone,
                message_body=message,
                status="sent" if ok else "error",
                sent_at=datetime.utcnow() if ok else None,
                error_message=None if ok else info,
            )
            db.session.add(log)
            sent_all = sent_all and ok

        route_plan.status = "sent" if sent_all else route_plan.status
        db.session.commit()
        return sent_all, messages
