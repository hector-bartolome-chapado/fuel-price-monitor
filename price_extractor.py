"""
Price extraction module using Google Gemini API.
Parses fuel prices from any format: text, PDF, Excel, CSV.
"""
import json
import logging
import io
import re
from datetime import date

import PyPDF2
import openpyxl
from google import genai

logger = logging.getLogger(__name__)

# System prompt for Gemini to extract prices consistently
EXTRACTION_PROMPT = """Eres un asistente que extrae precios de combustibles de correos electrÃ³nicos de petroleras espaÃ±olas.

INSTRUCCIONES:
1. Analiza el texto proporcionado y extrae los precios de combustibles.
2. Los productos a buscar son:
   - GOA = GasÃ³leo A (tambiÃ©n llamado GA, Gasoleo A, GOA HQ300, etc.)
   - GOB = GasÃ³leo B (tambiÃ©n llamado GB, Gasoleo B, etc.)
   - SP95 = Sin Plomo 95 (tambiÃ©n llamado GN95, Gasolina 95, SP95, etc.)
3. Los precios suelen estar en â‚¬/mÂ³ (euros por metro cÃºbico). Si estÃ¡n en otra unidad, conviÃ©rtelos a â‚¬/mÂ³.
4. Busca siempre precios CONTADO o el precio base mÃ¡s bajo disponible.
5. Si hay mÃºltiples factorÃ­as/ubicaciones, prioriza MÃ‰RIDA o la ubicaciÃ³n mÃ¡s cercana a Extremadura/CÃ¡ceres.
6. Ignora precios de GOC (GasÃ³leo C) y GN98 (Gasolina 98).

RESPONDE EXCLUSIVAMENTE con un JSON vÃ¡lido con esta estructura (sin markdown, sin explicaciones):
{
    "supplier_name": "Nombre de la petrolera",
    "date": "YYYY-MM-DD",
    "payment_terms": "Contado / 10 dÃ­as / etc.",
    "order_deadline": "15:00",
    "prices": [
        {"product": "GOA", "price_m3": 1024.00},
        {"product": "GOB", "price_m3": 718.00},
        {"product": "SP95", "price_m3": 1045.00}
    ],
    "notes": "Cualquier nota relevante sobre la oferta"
}

Si NO puedes extraer precios de combustibles del texto, responde:
{"error": "No se encontraron precios de combustibles", "supplier_name": null}

IMPORTANTE:
- Siempre devuelve JSON vÃ¡lido, sin bloques de cÃ³digo markdown.
- Si un producto no tiene precio (N/A, S/P, sin precio), NO lo incluyas en el array.
- El campo price_m3 debe ser un nÃºmero (sin sÃ­mbolos â‚¬ ni texto).
"""


class PriceExtractor:
    """Extracts fuel prices using Google Gemini API."""

    def __init__(self, api_key):
        self.client = genai.Client(api_key=api_key)
        self.model = "gemini-2.0-flash"

    def _extract_text_from_pdf(self, pdf_data):
        """Extract text from PDF binary data."""
        try:
            reader = PyPDF2.PdfReader(io.BytesIO(pdf_data))
            text_parts = []
            for page in reader.pages:
                text = page.extract_text()
                if text:
                    text_parts.append(text)
            return "\n".join(text_parts)
        except Exception as e:
            logger.error("PDF extraction failed: %s", e)
            return ""

    def _extract_text_from_excel(self, excel_data, filename=""):
        """Extract text representation from Excel data."""
        try:
            wb = openpyxl.load_workbook(io.BytesIO(excel_data), read_only=True)
            text_parts = []
            for sheet in wb.sheetnames:
                ws = wb[sheet]
                text_parts.append(f"=== Hoja: {sheet} ===")
                for row in ws.iter_rows(values_only=True):
                    row_text = "\t".join(str(cell) if cell is not None else "" for cell in row)
                    if row_text.strip():
                        text_parts.append(row_text)
            return "\n".join(text_parts)
        except Exception as e:
            logger.error("Excel extraction failed: %s", e)
            return ""

    def _extract_text_from_csv(self, csv_data):
        """Extract text from CSV data."""
        try:
            # Try multiple encodings
            for encoding in ["utf-8", "latin-1", "cp1252"]:
                try:
                    return csv_data.decode(encoding)
                except UnicodeDecodeError:
                    continue
            return csv_data.decode("utf-8", errors="replace")
        except Exception as e:
            logger.error("CSV extraction failed: %s", e)
            return ""

    def _prepare_content(self, email_data):
        """
        Prepare combined text content from email body and attachments.

        Args:
            email_data: dict with 'text_content', 'attachments', 'subject', 'sender'.

        Returns:
            Combined text for Gemini analysis.
        """
        parts = []

        # Email metadata
        parts.append(f"ASUNTO: {email_data.get('subject', 'N/A')}")
        parts.append(f"REMITENTE: {email_data.get('sender', 'N/A')}")
        parts.append(f"FECHA: {date.today().isoformat()}")
        parts.append("")

        # Email body
        body = email_data.get("text_content", "")
        if body and body.strip():
            parts.append("=== CUERPO DEL EMAIL ===")
            # Limit body to avoid token overuse
            parts.append(body[:5000])
            parts.append("")

        # Process attachments
        for att in email_data.get("attachments", []):
            filename = att.get("filename", "")
            content_type = att.get("content_type", "")
            data = att.get("data", b"")

            if not data:
                continue

            parts.append(f"=== ADJUNTO: {filename} ===")

            if "pdf" in content_type.lower() or filename.lower().endswith(".pdf"):
                pdf_text = self._extract_text_from_pdf(data)
                if pdf_text:
                    parts.append(pdf_text[:5000])
                else:
                    parts.append("[PDF sin texto extraÃ­ble - posiblemente imagen escaneada]")

            elif "spreadsheet" in content_type.lower() or "excel" in content_type.lower() \
                    or filename.lower().endswith((".xlsx", ".xls")):
                excel_text = self._extract_text_from_excel(data, filename)
                if excel_text:
                    parts.append(excel_text[:5000])

            elif "csv" in content_type.lower() or filename.lower().endswith(".csv"):
                csv_text = self._extract_text_from_csv(data)
                if csv_text:
                    parts.append(csv_text[:5000])

            parts.append("")

        return "\n".join(parts)

    def _parse_response(self, response_text):
        """Parse Gemini API response into structured data."""
        # Clean up response - remove markdown code blocks if present
        text = response_text.strip()
        text = re.sub(r'^```json\s*', '', text)
        text = re.sub(r'^```\s*', '', text)
        text = re.sub(r'\s*```$', '', text)

        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            logger.error("Failed to parse Gemini response as JSON: %s\nResponse: %s", e, text[:500])
            return None

        if "error" in data and data.get("supplier_name") is None:
            logger.info("No prices found in email: %s", data.get("error"))
            return None

        return data

    def extract_prices(self, email_data):
        """
        Extract fuel prices from an email using Gemini API.

        Args:
            email_data: dict with email content from EmailReader.

        Returns:
            Parsed price data dict or None if no prices found.
        """
        content = self._prepare_content(email_data)

        if not content.strip() or len(content.strip()) < 20:
            logger.info("Email content too short, skipping: %s", email_data.get("subject"))
            return None

        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=[
                    f"{EXTRACTION_PROMPT}\n\n--- CONTENIDO DEL EMAIL ---\n\n{content}"
                ],
            )

            if response and response.text:
                result = self._parse_response(response.text)
                if result:
                    logger.info(
                        "Extracted prices from %s: %d products",
                        result.get("supplier_name", "Unknown"),
                        len(result.get("prices", [])),
                    )
                return result
            else:
                logger.warning("Empty response from Gemini API")
                return None

        except Exception as e:
            logger.error("Gemini API error: %s", str(e))
            return None
