"""
email_processor.py
==================
MÃ³dulo de procesamiento de correos de proveedores de combustible.

Proveedores soportados:
 - Dyneff         â†’ prices@supplier-b.example
 - BP             â†’ prices@supplier-c.example
 - Prio           â†’ preciosypedidos@prio...
 - Yoengrupo      â†’ prices@supplier-d.example
 - Pentagas       â†’ prices@supplier-e.example
 - Impala 2000    â†’ prices@supplier-j.example...
 - SARAS EnergÃ­a  â†’ prices@supplier-f.example
 - Moeve (Cepsa)  â†’ prices@supplier-g.example
 - Enilive (ENI)  â†’ prices@supplier-h.example
 - GALP           â†’ prices@supplier-i.example

Formato de precios devueltos: lista de dicts con:
  {
    "supplier": str,       # nombre del proveedor
    "product":  str,       # cÃ³digo interno: GOA / GOB / SP95 / SP98 / GOC
    "terminal": str,       # "MERIDA" | "SALAMANCA" | None
    "price":    float,     # â‚¬/mÂ³ sin IVA con IIEE (base de comparaciÃ³n)
    "includes_iiee": bool, # si el precio ya incluye IIEE
    "date":     str,       # fecha ISO del precio
  }
"""

import os
import imaplib
import email
import re
import logging
from io import BytesIO
from email import policy
from email.parser import BytesParser
from bs4 import BeautifulSoup
from datetime import date, datetime
from typing import Optional

from config import Config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# ConfiguraciÃ³n de proveedores
# ---------------------------------------------------------------------------

SUPPLIER_CONFIG = {
    "AVIA": {
        "from_patterns": ["avia", "esergui"],
        "extractor": "extract_avia",
    },
    "GUNV": {
        "from_patterns": ["gunv"],
        "extractor": "extract_gunv",
    },
    "HATTA": {
        "from_patterns": ["hatta", "hatta energy", "hatta-energy.com"],
        "extractor": "extract_hatta",
    },
    "VIROQ": {
        "from_patterns": ["viroq"],
        "extractor": "extract_viroq",
    },
    "PETROPRIX": {
        "from_patterns": ["petroprix"],
        "extractor": "extract_petroprix",
    },
    "Q8": {
        "from_patterns": ["q8", "kuwait"],
        "extractor": "extract_q8",
    },
    "G ENERGY": {
        "from_patterns": ["genergy", "g energy"],
        "extractor": "extract_g_energy",
    },
    "EXPETROL": {
        "from_patterns": ["expetrol"],
        "extractor": "extract_expetrol",
    },
    "Forwarded Prices Channel": {
        "from_patterns": ["forwarded-prices@example.com", "Forwarded Prices Channel"],
        "extractor": "extract_pedro_bartolome",
    },
    "Axoil": {
        "from_patterns": ["axoil.es", "axoil", "prices@supplier-a.example", "zona sur axoil"],
        "extractor": "extract_axoil",
    },
    "BP": {
        "from_patterns": ["bp.com", "spainb2bpricing", "bp notificacion precios"],
        "extractor": "extract_bp",
    },
    "Prio": {
        "from_patterns": ["prioene", "prioenergia", "prio movilidad"],
        "extractor": "extract_prio",
    },
    "Yoengrupo": {
        "from_patterns": ["yoengrupo.com", "yoengrupo"],
        "extractor": "extract_yoengrupo",
    },
    "Pentagas": {
        "from_patterns": ["pentagas.eu", "pentagas"],
        "extractor": "extract_pentagas",
    },
    "Impala 2000": {
        "from_patterns": ["grupoa", "gasoleos.info", "impala 2000", "impala"],
        "extractor": "extract_impala",
    },
    "Dyneff": {
        "from_patterns": ["dyneff.es", "dyneff"],
        "extractor": "extract_dyneff",
    },
    "SARAS": {
        "from_patterns": ["sarasenergia.com", "saras"],
        "extractor": "extract_saras",
    },
    "Moeve": {
        "from_patterns": ["moeveglobal.com", "cepsa.com", "cepsa", "moeve"],
        "extractor": "extract_moeve",
    },
    "Enilive": {
        "from_patterns": ["enilive.com", "eni.com"],
        "extractor": "extract_enilive",
    },
    "GALP": {
        "from_patterns": ["hello.galp.com", "galp.com", "galp"],
        "extractor": "extract_galp",
    },
}

# Mapeo de nombres de productos (texto libre â†’ cÃ³digo interno)
PRODUCT_MAP = {
    # GasÃ³leo A
    "gasoleo a":        "GOA",
    "gasÃ³leo a":        "GOA",
    "gasoleo a (b7)":   "GOA",
    "hi energy diesel": "GOA",
    "2201":             "GOA",
    "goa":              "GOA",
    "go a":             "GOA",
    "gaso a":           "GOA",
    "gasoil a":         "GOA",
    "diesel a":         "GOA",
    "a aditivado":      "GOA",
    # GasÃ³leo B (agro)
    "gasoleo b":               "GOB",
    "gasÃ³leo b":               "GOB",
    "gasoleo b red. emisiones":"GOB",
    "gasoleo b fqd reducido":  "GOB",
    "gasÃ³leo b fqd":           "GOB",
    "2316":                    "GOB",
    "gob":                     "GOB",
    "go b":                    "GOB",
    "gaso b":                  "GOB",
    "gasoil b":                "GOB",
    "diesel b":                "GOB",
    "agricola":                "GOB",
    # GasÃ³leo C (calefacciÃ³n)
    "gasoleo c": "GOC",
    "gasÃ³leo c": "GOC",
    "go c":      "GOC",
    # Gasolina 95
    "gasolina 95":          "SP95",
    "gasolina 95 octanos":  "SP95",
    "hi energy 95":         "SP95",
    "sp95":                 "SP95",
    "gn95":                 "SP95",
    "gn 95":                "SP95",
    "gna 95":               "SP95",
    # Gasolina 98
    "gasolina 98":          "SP98",
    "gasolina 98 octanos":  "SP98",
    "hi energy 98":         "SP98",
    "sp98":                 "SP98",
    "gn98":                 "SP98",
    "gn 98":                "SP98",
}

FORWARDED_CHANNEL_SUPPLIERS = {"Forwarded Prices Channel"}

# Mapeo de terminales
TERMINAL_MAP = {
    "merida":     "MERIDA",
    "mÃ©rida":     "MERIDA",
    "mÃ©ri":       "MERIDA",
    "salamanca":  "SALAMANCA",
}


def normalize_price(text: str) -> Optional[float]:
    """Convierte '1.028,090' o '1028.090' o '1028,09' a float."""
    text = text.strip().replace(" ", "").replace("\xa0", "")
    # Formato espaÃ±ol: 1.028,090  â†’ eliminar puntos de miles, cambiar coma
    if re.match(r"^\d{1,3}(\.\d{3})+(,\d+)?$", text):
        text = text.replace(".", "").replace(",", ".")
    # Solo coma decimal: 1028,090
    elif re.match(r"^\d{3,4},\d{2,3}$", text):
        text = text.replace(",", ".")
    # Punto decimal ya correcto: 1028.090
    # (pasa tal cual)
    try:
        val = float(text)
        # Sanity check: precios de combustible entre 500 y 2000 â‚¬/mÂ³
        if 500 <= val <= 2000:
            return val
        return None
    except ValueError:
        return None


def normalize_price_per_m3_or_liter(text: str) -> Optional[float]:
    """
    Accepts supplier prices expressed either in â‚¬/m3 (e.g. 1633,00) or â‚¬/l
    (e.g. 1,703600) and always returns â‚¬/m3.
    """
    direct = normalize_price(text)
    if direct is not None:
        return direct

    clean = text.strip().replace(" ", "").replace("\xa0", "")
    if not clean:
        return None

    if "," in clean and "." in clean:
        clean = clean.replace(".", "").replace(",", ".")
    elif "," in clean:
        clean = clean.replace(",", ".")

    try:
        val = float(clean)
    except ValueError:
        return None

    if 0.5 <= val <= 2.5:
        return round(val * 1000.0, 3)
    return None


def detect_terminal(text: str) -> Optional[str]:
    """Devuelve 'MERIDA' | 'SALAMANCA' | None segÃºn el texto."""
    t = text.lower()
    for key, val in TERMINAL_MAP.items():
        if key in t:
            return val
    return None


def detect_product(text: str) -> Optional[str]:
    """Devuelve cÃ³digo de producto o None."""
    t = text.lower().strip()
    for key, code in PRODUCT_MAP.items():
        if key in t:
            return code
    return None


def get_soup(msg: email.message.Message) -> Optional[BeautifulSoup]:
    """Extrae la parte HTML del mensaje y devuelve BeautifulSoup."""
    html_body = None
    for part in msg.walk():
        if part.get_content_type() == "text/html" and not part.get_filename():
            try:
                charset = part.get_content_charset() or "utf-8"
                html_body = part.get_payload(decode=True).decode(charset, errors="replace")
                break
            except Exception:
                pass
    if not html_body:
        return None
    return BeautifulSoup(html_body, "html.parser")


def get_plain_text(msg: email.message.Message) -> str:
    """Extrae el cuerpo en texto plano del mensaje."""
    for part in msg.walk():
        if part.get_content_type() == "text/plain" and not part.get_filename():
            try:
                charset = part.get_content_charset() or "utf-8"
                return part.get_payload(decode=True).decode(charset, errors="replace")
            except Exception:
                pass
    return ""


def get_all_text(msg: email.message.Message) -> str:
    """Combina texto plano y texto extraido de HTML para parsing generico."""
    parts = []

    plain_text = get_plain_text(msg)
    if plain_text:
        parts.append(plain_text)

    soup = get_soup(msg)
    if soup:
        html_text = soup.get_text("\n", strip=True)
        if html_text:
            parts.append(html_text)

    return "\n".join(parts).strip()


def _normalize_veeder_product(raw_value: str) -> Optional[str]:
    """Map structured tank email product names to internal product codes."""
    value = (raw_value or "").strip().upper()
    if not value:
        return None

    compact = re.sub(r"[^A-Z0-9]+", "", value)
    mapping = {
        "GOA": "GOA",
        "GASOLEOA": "GOA",
        "GASOLEOAEXTRA": "GOA",
        "GOB": "GOB",
        "GASOLEOB": "GOB",
        "GASOLEOB2": "GOB",
        "B2": "GOB",
        "SP95": "SP95",
        "SINPLOMO95": "SP95",
        "GASOLINA95": "SP95",
    }
    return mapping.get(compact)


def is_veeder_tank_email(msg: email.message.Message) -> bool:
    """Return True when the message matches the configured structured Veeder email contract."""
    subject = (msg.get("Subject", "") or "").strip().lower()
    sender = (msg.get("From", "") or "").lower()

    if subject != (Config.VEEDER_EMAIL_SUBJECT or "").strip().lower():
        return False
    if Config.VEEDER_EMAIL_SENDERS and not any(addr in sender for addr in Config.VEEDER_EMAIL_SENDERS):
        return False

    text_blob = get_all_text(msg)
    return all(token in text_blob.upper() for token in ("TANQUE=", "PRODUCTO=", "LITROS="))


def extract_veeder_tank_readings(msg: email.message.Message) -> dict:
    """Parse a structured inventory email generated from the Veeder-connected PC."""
    result = {
        "message_type": "tank_levels",
        "supplier": "VEEDER ROOT",
        "subject": msg.get("Subject", ""),
        "sender": msg.get("From", ""),
        "date": date.today().isoformat(),
        "tank_readings": [],
        "error": None,
        "method_used": "structured_tank_email",
        "fallback_reason": None,
    }

    text_blob = get_all_text(msg)
    if not text_blob.strip():
        result["error"] = "Correo Veeder sin cuerpo util"
        result["fallback_reason"] = "veeder_empty_body"
        return result

    header_fields = {}
    blocks = []
    current_block = {}

    for raw_line in text_blob.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if ":" in line and "=" not in line:
            key, value = line.split(":", 1)
            header_fields[key.strip().upper()] = value.strip()
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().upper()
        value = value.strip()

        if key == "TANQUE":
            if current_block:
                blocks.append(current_block)
            current_block = {key: value}
        else:
            current_block[key] = value

    if current_block:
        blocks.append(current_block)

    measured_at = None
    raw_date = header_fields.get("FECHA", "")
    if raw_date:
        parsed = raw_date.strip().replace("/", "-")
        for fmt in ("%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S"):
            try:
                measured_at = datetime.strptime(parsed, fmt)
                break
            except ValueError:
                continue
    if measured_at:
        result["date"] = measured_at.date().isoformat()

    station_name = header_fields.get("ESTACION") or header_fields.get("ESTACIÃ“N")
    source_name = header_fields.get("ORIGEN") or "VEEDER_ROOT"

    for block in blocks:
        product = _normalize_veeder_product(block.get("PRODUCTO", ""))
        if not product or not block.get("LITROS") or not block.get("TANQUE"):
            continue

        try:
            tank_number = int(float(block.get("TANQUE")))
            level_liters = int(float(str(block.get("LITROS")).replace(",", ".")))
        except ValueError:
            continue

        def _safe_float(value):
            if value in (None, ""):
                return None
            try:
                return float(str(value).replace(",", "."))
            except ValueError:
                return None

        result["tank_readings"].append({
            "product": product,
            "tank_number": tank_number,
            "level_liters": level_liters,
            "level_mm": _safe_float(block.get("MM")),
            "water_level": _safe_float(block.get("AGUA_MM")),
            "water_volume": _safe_float(block.get("AGUA_VOL")),
            "fuel_temperature": _safe_float(block.get("TEMP")),
            "measured_at": measured_at.isoformat() if measured_at else None,
            "source": source_name,
            "station_name": station_name,
            "raw_payload": text_blob,
            "date": result["date"],
        })

    if not result["tank_readings"]:
        result["error"] = "Correo Veeder sin bloques de tanque validos"
        result["fallback_reason"] = "veeder_no_valid_blocks"

    return result


def extract_forwarded_from_address(plain_text: str) -> Optional[str]:
    """Extract original sender address from forwarded text lines like 'De: ...'."""
    if not plain_text:
        return None

    from email.utils import parseaddr
    matches = re.findall(r"(?im)^De:\s*(.+)$", plain_text)
    for raw_value in matches:
        parsed_addr = parseaddr(raw_value.strip())[1]
        if parsed_addr:
            return parsed_addr
    return None


def get_pdf_attachments_text(msg: email.message.Message) -> str:
    """Extrae texto de adjuntos PDF cuando el cuerpo del email no trae precios."""
    try:
        from PyPDF2 import PdfReader
    except Exception:
        return ""

    chunks = []
    for part in msg.walk():
        filename = (part.get_filename() or "").lower()
        if not filename.endswith(".pdf"):
            continue

        payload = part.get_payload(decode=True) or b""
        if not payload:
            continue

        try:
            reader = PdfReader(BytesIO(payload))
            for page in reader.pages:
                txt = page.extract_text() or ""
                if txt:
                    chunks.append(txt)
        except Exception as exc:
            logger.warning("No se pudo leer PDF adjunto '%s': %s", filename, exc)

    return "\n".join(chunks).strip()


def has_no_availability_notice(msg: email.message.Message) -> bool:
    """
    Detecta textos tÃ­picos de ausencia de precio/disponibilidad por producto/terminal.
    Ejemplos: 'SIN EXIST', 'sin existencias', 'no disponible', etc.
    """
    combined = f"{get_all_text(msg)}\n{get_pdf_attachments_text(msg)}".lower()
    patterns = [
        "sin exist",
        "sin existencia",
        "sin existencias",
        "sin disponibilidad",
        "no disponible",
        "agotado",
        "sin stock",
    ]
    return any(p in combined for p in patterns)


# ---------------------------------------------------------------------------
# Extractores especÃ­ficos por proveedor
# ---------------------------------------------------------------------------

def extract_dyneff(msg: email.message.Message, msg_date: str) -> list:
    """
    Dyneff: tabla HTML con columnas DepÃ³sito | Producto | Precio â‚¬/mÂ³ | Forma de pago | Portes
    Precios SIN IVA CON IIEE. Formato coma decimal: 1028,090
    """
    results = []
    soup = get_soup(msg)
    if not soup:
        return results

    # Buscar todas las filas de tabla que NO sean la cabecera
    rows = soup.find_all("tr")
    current_terminal = None

    for row in rows:
        cells = [td.get_text(strip=True) for td in row.find_all("td")]
        if len(cells) < 3:
            continue

        # Detectar terminal en primera celda
        terminal = detect_terminal(cells[0])
        if terminal:
            current_terminal = terminal

        # Detectar producto en segunda celda
        product = detect_product(cells[1]) if len(cells) > 1 else None

        # Precio en tercera celda
        price = normalize_price(cells[2]) if len(cells) > 2 else None

        if product and price:
            results.append({
                "supplier": "Dyneff",
                "product":  product,
                "terminal": current_terminal,
                "price":    price,
                "includes_iiee": True,
                "date":     msg_date,
            })

    logger.info(f"[Dyneff] ExtraÃ­dos {len(results)} precios")
    return results


def extract_bp(msg: email.message.Message, msg_date: str) -> list:
    """
    BP: normalmente envÃ­a los precios en un PDF adjunto.
    Extrae terminal + producto + precio desde el texto del PDF.
    Si no encuentra datos en PDF, cae a regex genÃ©rico del correo.
    """
    results = []

    try:
        from PyPDF2 import PdfReader
    except Exception:
        PdfReader = None

    if PdfReader:
        pdf_text_chunks = []
        for part in msg.walk():
            filename = (part.get_filename() or "").lower()
            if not filename.endswith(".pdf"):
                continue
            payload = part.get_payload(decode=True) or b""
            if not payload:
                continue
            try:
                reader = PdfReader(BytesIO(payload))
                for page in reader.pages:
                    page_text = page.extract_text() or ""
                    if page_text:
                        pdf_text_chunks.append(page_text)
            except Exception as exc:
                logger.warning("[BP] Error leyendo PDF adjunto: %s", exc)

        if pdf_text_chunks:
            full_text = "\n".join(pdf_text_chunks)
            lines = [line.strip() for line in full_text.splitlines() if line.strip()]
            current_terminal = None
            seen = set()
            price_re = re.compile(r"(\d{1,3}(?:[.,]\d{3})*[.,]\d{2,3}|\d{3,4}[.,]\d{2,3})")

            for line in lines:
                t = detect_terminal(line)
                if t:
                    current_terminal = t

                match = price_re.search(line)
                if not match:
                    continue

                product = detect_product(line)
                price = normalize_price(match.group(1))
                if not (product and price and current_terminal):
                    continue

                key = (product, current_terminal, round(price, 3))
                if key in seen:
                    continue
                seen.add(key)

                results.append({
                    "supplier": "BP",
                    "product": product,
                    "terminal": current_terminal,
                    "price": price,
                    "includes_iiee": True,
                    "date": msg_date,
                })

            results = _select_preferred_terminal_prices(results)
            if results:
                logger.info("[BP] Extraidos %d precios desde PDF", len(results))
                return results

    # Fallback si no hay PDF o no se pudo extraer desde PDF
    results = extract_generic_prices(msg, msg_date, "BP")
    if results:
        logger.info("[BP] Extraidos %d precios por regex generico", len(results))
    else:
        logger.info("[BP] No se extrajeron precios")
    return results


def _extract_supplier_with_generic(msg: email.message.Message, msg_date: str, supplier_name: str) -> list:
    """Wrapper comÃºn para proveedores con formatos variables."""
    results = extract_generic_prices(msg, msg_date, supplier_name)
    if results:
        logger.info("[%s] Extraidos %d precios por regex generico", supplier_name, len(results))
    else:
        logger.info("[%s] No se extrajeron precios por regex generico", supplier_name)
    return results


def _extract_discount_matrix_prices(msg: email.message.Message, msg_date: str, supplier_name: str) -> list:
    """
    Extract prices from matrix-style PDFs/texts where terminals appear inline as:
    MERIDA GASOLEO A 1,539900 GASOLEO B MOVILIDAD 1,189900 GASOLINA 95 1,440300
    Values may come in â‚¬/l and are normalized to â‚¬/m3.
    """
    full_text = f"{get_all_text(msg)}\n{get_pdf_attachments_text(msg)}".strip()
    if not full_text:
        return _extract_supplier_with_generic(msg, msg_date, supplier_name)

    compact_text = re.sub(r"\s+", " ", full_text.upper())
    results = []
    seen = set()

    for terminal_label, terminal_code in (("MERIDA", "MERIDA"), ("SALAMANCA", "SALAMANCA")):
        patterns = (
            ("GOA", rf"{terminal_label}\s*GASOLEO\s*A\s*(\d[.,]\d{{3,6}})"),
            ("GOB", rf"{terminal_label}\s*GASOLEO\s*B(?:\s*MOVILIDAD)?\s*(\d[.,]\d{{3,6}})"),
            ("SP95", rf"{terminal_label}\s*GASOLINA\s*95\s*(\d[.,]\d{{3,6}})"),
            ("SP98", rf"{terminal_label}\s*GASOLINA\s*98\s*(\d[.,]\d{{3,6}})"),
        )

        for product, pattern in patterns:
            match = re.search(pattern, compact_text, flags=re.IGNORECASE)
            if not match:
                continue
            price = normalize_price_per_m3_or_liter(match.group(1))
            if price is None:
                continue
            key = (product, terminal_code, round(price, 3))
            if key in seen:
                continue
            seen.add(key)
            results.append({
                "supplier": supplier_name,
                "product": product,
                "terminal": terminal_code,
                "price": price,
                "includes_iiee": True,
                "date": msg_date,
            })

    if results:
        logger.info("[%s] Extraidos %d precios desde matriz de descuentos", supplier_name, len(results))
        return results

    return _extract_supplier_with_generic(msg, msg_date, supplier_name)


def extract_pedro_bartolome(msg: email.message.Message, msg_date: str) -> list:
    return _extract_supplier_with_generic(msg, msg_date, "Forwarded Prices Channel")


def extract_avia(msg: email.message.Message, msg_date: str) -> list:
    return _extract_discount_matrix_prices(msg, msg_date, "AVIA")


def extract_gunv(msg: email.message.Message, msg_date: str) -> list:
    return _extract_supplier_with_generic(msg, msg_date, "GUNV")


def extract_hatta(msg: email.message.Message, msg_date: str) -> list:
    full_text = f"{get_all_text(msg)}\n{get_pdf_attachments_text(msg)}".strip()
    if not full_text:
        return _extract_supplier_with_generic(msg, msg_date, "HATTA")

    lines = [line.strip() for line in full_text.splitlines() if line.strip()]
    results = []

    for line in lines:
        upper_line = line.upper()
        terminal = None
        if "MERIDA" in upper_line:
            terminal = "MERIDA"
        elif "SALAMANCA" in upper_line:
            terminal = "SALAMANCA"

        if not terminal:
            continue

        prices = []
        for token in re.findall(r"\d[.,]\d{3}", line):
            price = normalize_price_per_m3_or_liter(token)
            if price is not None:
                prices.append(price)

        if len(prices) < 3:
            continue

        for product, price in zip(("GOA", "GOB", "SP95"), prices[:3]):
            results.append({
                "supplier": "HATTA",
                "product": product,
                "terminal": terminal,
                "price": price,
                "includes_iiee": True,
                "date": msg_date,
            })

    if results:
        logger.info("[HATTA] Extraidos %d precios desde PDF", len(results))
        return results

    return _extract_supplier_with_generic(msg, msg_date, "HATTA")


def extract_viroq(msg: email.message.Message, msg_date: str) -> list:
    return _extract_supplier_with_generic(msg, msg_date, "VIROQ")


def extract_petroprix(msg: email.message.Message, msg_date: str) -> list:
    return _extract_supplier_with_generic(msg, msg_date, "PETROPRIX")


def extract_q8(msg: email.message.Message, msg_date: str) -> list:
    return _extract_discount_matrix_prices(msg, msg_date, "Q8")


def extract_g_energy(msg: email.message.Message, msg_date: str) -> list:
    return _extract_supplier_with_generic(msg, msg_date, "G ENERGY")


def extract_expetrol(msg: email.message.Message, msg_date: str) -> list:
    return _extract_supplier_with_generic(msg, msg_date, "EXPETROL")


def extract_prio(msg: email.message.Message, msg_date: str) -> list:
    """
    PRIO: suele incluir matriz por terminal:
      CENTRO CARGA
      GIJON | LEON | ...
      GO A  1321 1322 ...
      GO B  1032 1033 ...
      GNA 95 1220 ...
    """
    text = get_all_text(msg)
    if not text:
        return _extract_supplier_with_generic(msg, msg_date, "Prio")

    normalized = text.replace("\r", "\n")
    sec_match = re.search(
        r"CENTRO\s+CARGA(?P<section>[\s\S]+?)Precios\s+netos",
        normalized,
        flags=re.IGNORECASE,
    )
    if not sec_match:
        return _extract_supplier_with_generic(msg, msg_date, "Prio")

    section = sec_match.group("section")

    def _extract_block(start_label: str, end_label: str) -> str:
        patt = rf"{start_label}(?P<body>[\s\S]+?){end_label}"
        m = re.search(patt, section, flags=re.IGNORECASE)
        return m.group("body") if m else ""

    terminals_text = _extract_block(r"\s+", r"GO\s*A")
    terminals = [
        re.sub(r"\s+", " ", ln.strip().upper())
        for ln in terminals_text.splitlines()
        if ln.strip() and re.search(r"[A-Za-zÃÃ‰ÃÃ“ÃšÃœÃ‘Ã¡Ã©Ã­Ã³ÃºÃ¼Ã±]", ln)
    ]

    goa_block = _extract_block(r"GO\s*A", r"GO\s*B")
    gob_block = _extract_block(r"GO\s*B", r"GO\s*C")
    sp95_block = _extract_block(r"GNA\s*95", r"$")

    num_re = re.compile(r"\d{3,4}(?:[.,]\d{1,3})?")

    def _nums(block: str) -> list:
        vals = []
        for token in num_re.findall(block or ""):
            price = normalize_price(token)
            if price is not None:
                vals.append(price)
        return vals

    goa_vals = _nums(goa_block)
    gob_vals = _nums(gob_block)
    sp95_vals = _nums(sp95_block)

    if not terminals or (not goa_vals and not gob_vals and not sp95_vals):
        return _extract_supplier_with_generic(msg, msg_date, "Prio")

    n = min(len(terminals), max(len(goa_vals), len(gob_vals), len(sp95_vals)))
    results = []
    for i in range(n):
        term_raw = terminals[i]
        terminal = detect_terminal(term_raw) or term_raw
        if i < len(goa_vals):
            results.append({
                "supplier": "Prio",
                "product": "GOA",
                "terminal": terminal,
                "price": goa_vals[i],
                "includes_iiee": True,
                "date": msg_date,
            })
        if i < len(gob_vals):
            results.append({
                "supplier": "Prio",
                "product": "GOB",
                "terminal": terminal,
                "price": gob_vals[i],
                "includes_iiee": True,
                "date": msg_date,
            })
        if i < len(sp95_vals):
            results.append({
                "supplier": "Prio",
                "product": "SP95",
                "terminal": terminal,
                "price": sp95_vals[i],
                "includes_iiee": True,
                "date": msg_date,
            })

    results = _select_preferred_terminal_prices(results)
    if results:
        logger.info("[Prio] Extraidos %d precios", len(results))
        return results
    return _extract_supplier_with_generic(msg, msg_date, "Prio")


def extract_yoengrupo(msg: email.message.Message, msg_date: str) -> list:
    """
    Yoengrupo: suele adjuntar PDF con lÃ­nea tipo:
    Axoil - CLH MÃ©rida 1.307,00 â‚¬ 1.308,00 â‚¬ 987,00 â‚¬ 1.179,00 â‚¬ 1.181,00 â‚¬ ...
    """
    text = get_pdf_attachments_text(msg) or get_all_text(msg)
    if not text:
        return _extract_supplier_with_generic(msg, msg_date, "Yoengrupo")

    price_token = re.compile(r"\d{1,3}(?:\.\d{3})*,\d{2,3}|\d{3,4}[.,]\d{2,3}")
    results = []
    for line in text.splitlines():
        if "merida" not in line.lower() and "mÃ©rida" not in line.lower():
            continue
        terminal = detect_terminal(line) or "MERIDA"
        prices = []
        for tok in price_token.findall(line):
            val = normalize_price(tok)
            if val is not None:
                prices.append(val)
        # Orden tÃ­pico: GOA, GOA aditivado, GOB, SP95, SP98, ...
        if len(prices) >= 4:
            results.append({
                "supplier": "Yoengrupo",
                "product": "GOA",
                "terminal": terminal,
                "price": prices[0],
                "includes_iiee": True,
                "date": msg_date,
            })
            results.append({
                "supplier": "Yoengrupo",
                "product": "GOB",
                "terminal": terminal,
                "price": prices[2],
                "includes_iiee": True,
                "date": msg_date,
            })
            results.append({
                "supplier": "Yoengrupo",
                "product": "SP95",
                "terminal": terminal,
                "price": prices[3],
                "includes_iiee": True,
                "date": msg_date,
            })
            break

    results = _select_preferred_terminal_prices(results)
    if results:
        logger.info("[Yoengrupo] Extraidos %d precios", len(results))
        return results
    return _extract_supplier_with_generic(msg, msg_date, "Yoengrupo")


def extract_pentagas(msg: email.message.Message, msg_date: str) -> list:
    """
    Pentagas: tabla en HTML/texto con fila:
    CLH MERIDA 1398.00 1399.50 1095.00 1019.00 1241.00
    (GOA, GOA aditivado, GOB, GOC, SP95)
    """
    text = get_all_text(msg)
    if not text:
        return _extract_supplier_with_generic(msg, msg_date, "Pentagas")

    row_match = re.search(
        r"(CLH\s+MERIDA[\s\S]{0,120})",
        text,
        flags=re.IGNORECASE,
    )
    if not row_match:
        return _extract_supplier_with_generic(msg, msg_date, "Pentagas")

    row = row_match.group(1)
    terminal = detect_terminal(row) or "MERIDA"
    nums = []
    for tok in re.findall(r"\d{3,4}(?:[.,]\d{1,3})?", row):
        val = normalize_price(tok)
        if val is not None:
            nums.append(val)

    # Esperado mÃ­nimo: GOA, GOA aditivado, GOB, GOC, SP95
    if len(nums) < 5:
        return _extract_supplier_with_generic(msg, msg_date, "Pentagas")

    results = [
        {
            "supplier": "Pentagas",
            "product": "GOA",
            "terminal": terminal,
            "price": nums[0],
            "includes_iiee": True,
            "date": msg_date,
        },
        {
            "supplier": "Pentagas",
            "product": "GOB",
            "terminal": terminal,
            "price": nums[2],
            "includes_iiee": True,
            "date": msg_date,
        },
        {
            "supplier": "Pentagas",
            "product": "SP95",
            "terminal": terminal,
            "price": nums[4],
            "includes_iiee": True,
            "date": msg_date,
        },
    ]
    logger.info("[Pentagas] Extraidos %d precios", len(results))
    return results


def extract_impala(msg: email.message.Message, msg_date: str) -> list:
    return _extract_supplier_with_generic(msg, msg_date, "Impala 2000")


def extract_axoil(msg: email.message.Message, msg_date: str) -> list:
    """
    Axoil: correo en formato matriz:
      TERMINAL EXOLUM
      GOA | GOB FQD | GOC | GN95 | GN98
      MERIDA | 1561,00 | 4000,00 | 4000,00 | 1332,00 | 1378,00

    Nota: 4000,00 suele indicar no disponible y se descarta por rango.
    """
    text = get_plain_text(msg) or get_all_text(msg)
    if not text:
        return _extract_supplier_with_generic(msg, msg_date, "Axoil")

    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return _extract_supplier_with_generic(msg, msg_date, "Axoil")

    def _axoil_product(label: str) -> Optional[str]:
        low = label.lower().replace(".", "").strip()
        if low.startswith("goa"):
            return "GOA"
        if low.startswith("gob"):
            return "GOB"
        if low in ("gn95", "g95", "gasolina 95"):
            return "SP95"
        if low in ("gn98", "g98", "gasolina 98"):
            return "SP98"
        if low.startswith("goc"):
            return "GOC"
        return None

    start_idx = next(
        (i for i, line in enumerate(lines) if "terminal" in line.lower() and "exolum" in line.lower()),
        -1,
    )
    if start_idx < 0:
        return _extract_supplier_with_generic(msg, msg_date, "Axoil")

    products = []
    i = start_idx + 1
    while i < len(lines):
        line = lines[i]
        low = line.lower()

        if normalize_price(line) is not None or line == "--":
            break
        if "nota informativa" in low or "delegacion" in low:
            break

        product = _axoil_product(line)
        if product:
            products.append(product)
            i += 1
            continue

        # First non-product line after headers likely starts data rows.
        if products:
            break
        i += 1

    if not products:
        return _extract_supplier_with_generic(msg, msg_date, "Axoil")

    ncols = len(products)
    results = []

    while i < len(lines):
        terminal_label = lines[i]
        low = terminal_label.lower()
        if "nota informativa" in low or "delegacion" in low:
            break

        # A row starts with terminal text followed by N price tokens.
        if normalize_price(terminal_label) is not None or terminal_label == "--":
            i += 1
            continue

        row_values = []
        j = i + 1
        while j < len(lines) and len(row_values) < ncols:
            token = lines[j]
            if token == "--":
                row_values.append(None)
                j += 1
                continue

            price = normalize_price(token)
            if price is None:
                # Axoil sometimes uses sentinel values like 4000,00 for
                # unavailable products. Keep the row and mark as missing.
                if re.match(r"^\d{3,4}(?:[.,]\d{1,3})?$", token):
                    row_values.append(None)
                    j += 1
                    continue
                break
            row_values.append(price)
            j += 1

        if len(row_values) != ncols:
            i += 1
            continue

        terminal = detect_terminal(terminal_label) or terminal_label.upper()
        for idx, product in enumerate(products):
            price = row_values[idx]
            if price is None:
                continue
            results.append({
                "supplier": "Axoil",
                "product": product,
                "terminal": terminal,
                "price": price,
                "includes_iiee": True,
                "date": msg_date,
            })

        i = j

    results = _select_preferred_terminal_prices(results)
    if results:
        logger.info("[Axoil] Extraidos %d precios", len(results))
        return results

    return _extract_supplier_with_generic(msg, msg_date, "Axoil")


def extract_saras(msg: email.message.Message, msg_date: str) -> list:
    """
    SARAS EnergÃ­a: tabla HTML con Terminal (cabecera) | Producto | Precio sin IIEE | Precio con IIEE | Forma de pago
    Interesa 'Precio â‚¬/MC con IIEE'. Formato: 1.047,590 (punto de miles + coma decimal)
    """
    results = []
    soup = get_soup(msg)
    if not soup:
        return results

    current_terminal = None

    rows = soup.find_all("tr")
    header_found = False

    for row in rows:
        cells = [td.get_text(strip=True) for td in row.find_all("td")]
        if not cells:
            continue

        # Detectar cabecera de terminal (colspan=5, contiene "Terminal")
        full_text = " ".join(cells)
        if "terminal" in full_text.lower() and len(cells) <= 2:
            t = detect_terminal(full_text)
            if t:
                current_terminal = t
                header_found = False
            continue

        # Fila de cabecera de columnas (Producto | sin IIEE | con IIEE | pago)
        if "producto" in full_text.lower() and "iiee" in full_text.lower():
            header_found = True
            continue

        # Fila de datos si hay >=3 celdas y tenemos header
        if header_found and len(cells) >= 3:
            product = detect_product(cells[0])
            # El precio CON IIEE estÃ¡ en la columna 2 (Ã­ndice 2)
            price_col = cells[2] if len(cells) > 2 else cells[1]
            price = normalize_price(price_col)

            if product and price:
                results.append({
                    "supplier": "SARAS",
                    "product":  product,
                    "terminal": current_terminal,
                    "price":    price,
                    "includes_iiee": True,
                    "date":     msg_date,
                })

    logger.info(f"[SARAS] ExtraÃ­dos {len(results)} precios")
    return results


def _select_preferred_terminal_prices(prices: list) -> list:
    """
    Prefer MERIDA, then SALAMANCA, and keep one value per product (lowest price).
    """
    if not prices:
        return []

    merida = [p for p in prices if (p.get("terminal") or "").upper() == "MERIDA"]
    salamanca = [p for p in prices if (p.get("terminal") or "").upper() == "SALAMANCA"]
    if merida:
        candidates = merida
    elif salamanca:
        candidates = salamanca
    else:
        candidates = prices

    by_product = {}
    for item in candidates:
        product = item.get("product")
        price = item.get("price")
        if not product or price is None:
            continue

        current = by_product.get(product)
        if current is None or float(price) < float(current.get("price", 999999)):
            by_product[product] = item

    return list(by_product.values())


def _extract_moeve_forwarded_plain(msg: email.message.Message, msg_date: str) -> list:
    """
    Parse forwarded Moeve emails where prices are in plain text blocks:
    FACT.MERIDA ... [B MOV] [B] [A] [C]
    """
    text = get_all_text(msg)
    if not text:
        return []

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    rows = []
    price_re = re.compile(r"\d{1,3}(?:[.,]\d{3})*[.,]\d{2,3}|\d{3,4}[.,]\d{2,3}")

    for idx, line in enumerate(lines):
        line_l = line.lower()
        if "fact." not in line_l:
            continue

        terminal = detect_terminal(line)
        if not terminal:
            continue

        found_prices = []
        j = idx + 1
        while j < len(lines) and len(found_prices) < 4:
            next_line = lines[j]
            next_l = next_line.lower()

            if "fact." in next_l and detect_terminal(next_line):
                break

            match = price_re.search(next_line)
            if match:
                p = normalize_price(match.group(0))
                if p is not None:
                    found_prices.append(p)
            j += 1

        # Expected order: B MOVILIDAD, B, A, C
        if len(found_prices) >= 3:
            rows.append({
                "terminal": terminal,
                "gob": found_prices[1],
                "goa": found_prices[2],
            })

    if not rows:
        return []

    preferred = [r for r in rows if r["terminal"] == "MERIDA"] or rows[:1]
    results = []
    for row in preferred:
        results.append({
            "supplier": "Moeve",
            "product": "GOB",
            "terminal": row["terminal"],
            "price": row["gob"],
            "includes_iiee": True,
            "date": msg_date,
        })
        results.append({
            "supplier": "Moeve",
            "product": "GOA",
            "terminal": row["terminal"],
            "price": row["goa"],
            "includes_iiee": True,
            "date": msg_date,
        })

    return _select_preferred_terminal_prices(results)


def extract_moeve(msg: email.message.Message, msg_date: str) -> list:
    """
    Moeve (ex-Cepsa): tabla HTML con columnas
    Fecha | Cliente | FactorÃ­a | InstalaciÃ³n | Provincia | PoblaciÃ³n |
    GASOLEO B MOVILIDAD | GASOLEO B | GASOLEO A | GASOLEO C | Cantidad | Transporte | RecepciÃ³n

    Los precios de los distintos productos estÃ¡n en columnas de la cabecera.
    Precio sin IVA, con IIEE incluido.
    """
    results = []
    soup = get_soup(msg)
    if not soup:
        fallback = _extract_moeve_forwarded_plain(msg, msg_date)
        if fallback:
            logger.info("[Moeve] Extraidos %d precios por fallback texto reenviado", len(fallback))
            return fallback
        return results

    # Encontrar la tabla de precios (tiene cabecera con "GASOLEO A")
    tables = soup.find_all("table")
    price_table = None
    product_cols = {}

    for table in tables:
        rows = table.find_all("tr")
        if not rows:
            continue
        header_cells = [td.get_text(strip=True) for td in rows[0].find_all("td")]
        full_header = " ".join(header_cells).lower()
        if "gasoleo a" in full_header or "gasÃ³leo a" in full_header:
            price_table = table
            # Mapear Ã­ndice de columna â†’ producto
            for i, cell in enumerate(header_cells):
                p = detect_product(cell)
                if p:
                    product_cols[i] = p
            break

    if price_table is None or not product_cols:
        fallback = _extract_moeve_forwarded_plain(msg, msg_date)
        if fallback:
            logger.info("[Moeve] Extraidos %d precios por fallback texto reenviado", len(fallback))
            return fallback
        logger.warning("[Moeve] No se encontrÃ³ tabla de precios ni datos validos en texto reenviado")
        return results

    rows = price_table.find_all("tr")
    for row in rows[1:]:  # saltar cabecera
        cells = [td.get_text(strip=True) for td in row.find_all("td")]
        if len(cells) < max(product_cols.keys()) + 1:
            continue

        # Terminal: detectar en FactorÃ­a (col 2) o InstalaciÃ³n (col 3)
        terminal = None
        for i in [2, 3]:
            if i < len(cells):
                t = detect_terminal(cells[i])
                if t:
                    terminal = t
                    break

        # Extraer precios por columna de producto
        for col_idx, product in product_cols.items():
            if col_idx < len(cells):
                price = normalize_price(cells[col_idx])
                if price:
                    results.append({
                        "supplier": "Moeve",
                        "product":  product,
                        "terminal": terminal,
                        "price":    price,
                        "includes_iiee": True,
                        "date":     msg_date,
                    })

    results = _select_preferred_terminal_prices(results)
    logger.info(f"[Moeve] ExtraÃ­dos {len(results)} precios")
    return results


def extract_enilive(msg: email.message.Message, msg_date: str) -> list:
    """
    Enilive (ENI): tabla HTML con cabecera de productos y filas por Terminal.
    Formato de precios con PUNTO decimal: 1029.44
    Incluye IIEE, sin IVA.

    Estructura:
    Terminal | GasÃ³leo A | GasÃ³leo A aditivado | GasÃ³leo C | Gasolina 95 | ... | GasÃ³leo B FQD
    MÃ©rida   |  1029.44  |      1030.40        |   667.14  |   1061.92   | ... |    719.25
    Salamanca|  1032.76  |      ...
    """
    results = []
    soup = get_soup(msg)
    if not soup:
        return results

    # Buscar tabla con "GasÃ³leo A" en cabecera
    product_cols = {}
    terminal_rows = []
    target_table = None

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        header_cells = [td.get_text(strip=True) for td in rows[0].find_all("td")]
        full = " ".join(header_cells).lower()
        if ("gasÃ³leo" in full or "gasoleo" in full) and "terminal" in full:
            target_table = table
            for i, cell in enumerate(header_cells):
                p = detect_product(cell)
                if p:
                    product_cols[i] = p
            terminal_rows = rows[1:]
            break

    if not target_table or not product_cols:
        logger.warning("[Enilive] No se encontrÃ³ tabla de precios")
        return results

    for row in terminal_rows:
        cells = [td.get_text(strip=True) for td in row.find_all("td")]
        if not cells:
            continue

        terminal = detect_terminal(cells[0]) if cells else None

        for col_idx, product in product_cols.items():
            if col_idx < len(cells):
                price = normalize_price(cells[col_idx])
                if price:
                    results.append({
                        "supplier": "Enilive",
                        "product":  product,
                        "terminal": terminal,
                        "price":    price,
                        "includes_iiee": True,
                        "date":     msg_date,
                    })

    logger.info(f"[Enilive] ExtraÃ­dos {len(results)} precios")
    return results


def extract_galp(msg: email.message.Message, msg_date: str) -> list:
    """
    GALP: HTML newsletter con estructura de tabla propia.
    Columnas: C. Carga | IIEE | Cantidad | Producto | Precio
    Precio con PUNTO decimal: 1023.40
    Con IIEE incluido, sin IVA.
    """
    results = []
    soup = get_soup(msg)
    if not soup:
        return results

    # GALP usa estructura de pÃ¡rrafos en tabla â†’ buscar texto plano de sus filas
    # que contengan terminal + producto + precio
    plain = get_plain_text(msg)

    # Parsear el texto plano que tiene esta estructura:
    # C.L.H. MERIDA
    # Incluido, si aplica
    # 1
    # HI ENERGY DIESEL
    # 1023.40
    lines = [l.strip() for l in plain.split("\n") if l.strip()]

    # Buscar bloques con patrÃ³n: [terminal] â†’ [producto] â†’ [precio]
    i = 0
    current_terminal = None
    current_product = None

    while i < len(lines):
        line = lines[i]

        # Detectar terminal
        t = detect_terminal(line)
        if t:
            current_terminal = t
            i += 1
            continue

        # Detectar producto
        p = detect_product(line)
        if p:
            current_product = p
            # El precio podrÃ­a estar en la siguiente lÃ­nea
            if i + 1 < len(lines):
                price = normalize_price(lines[i + 1])
                if price and current_terminal:
                    results.append({
                        "supplier": "GALP",
                        "product":  current_product,
                        "terminal": current_terminal,
                        "price":    price,
                        "includes_iiee": True,
                        "date":     msg_date,
                    })
                    i += 2
                    continue

        i += 1

    logger.info(f"[GALP] ExtraÃ­dos {len(results)} precios")
    return results


def extract_generic_prices(msg: email.message.Message, msg_date: str, supplier: str) -> list:
    """
    Generic regex extractor used when supplier-specific parsing returns no prices.
    """
    full_text = get_all_text(msg)
    pdf_text = get_pdf_attachments_text(msg)
    if pdf_text:
        full_text = f"{full_text}\n{pdf_text}".strip()
    if not full_text:
        return []

    lines = [line.strip() for line in full_text.splitlines() if line.strip()]
    results = []
    seen = set()
    current_terminal = None
    price_pattern = re.compile(r"(\d{1,3}(?:[.,]\d{3})*[.,]\d{2,3}|\d{3,4}[.,]\d{2,3}|\d{3,4})")

    for idx, line in enumerate(lines):
        terminal = detect_terminal(line)
        if terminal:
            current_terminal = terminal

        product = detect_product(line)
        if not product or product not in ("GOA", "GOB", "SP95", "SP98"):
            continue

        price = None
        matches = price_pattern.findall(line)
        if matches:
            for token in matches:
                candidate = normalize_price(token)
                if candidate is not None:
                    price = candidate
                    break

        if price is None and idx + 1 < len(lines):
            price = normalize_price(lines[idx + 1])

        if price is None:
            continue

        key = (product, current_terminal, round(price, 3))
        if key in seen:
            continue
        seen.add(key)

        results.append({
            "supplier": supplier,
            "product": product,
            "terminal": current_terminal,
            "price": price,
            "includes_iiee": True,
            "date": msg_date,
        })

    if results:
        logger.info("[Generic regex] Extraidos %d precios para %s", len(results), supplier)

    return results


# ---------------------------------------------------------------------------
# IA Fallback â€” Gemini Flash (gratis, temperatura 0, JSON puro)
# ---------------------------------------------------------------------------

def _extract_prices_with_ai(supplier: str, email_text: str, msg_date: str) -> tuple[list, Optional[str]]:
    """
    Fallback de extracciÃ³n usando Gemini Flash.
    Solo se llama cuando el extractor regex no devuelve precios.

    Retorna la misma estructura que los extractores regex:
    [{"product": "GOA", "terminal": "MERIDA", "price": 1028.09, "date": "2026-03-02"}, ...]
    """
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        logger.warning("GEMINI_API_KEY no configurada â€” fallback IA desactivado")
        return [], "gemini_api_key_missing"

    try:
        import json as _json
        import urllib.request
        import urllib.error

        # Prompt muy estricto: solo JSON, nada de texto libre
        prompt = (
            f"Eres un extractor de precios de combustible. Analiza el siguiente correo del proveedor '{supplier}'.\n"
            f"Extrae ÃšNICAMENTE los precios de la terminal MERIDA (ignora otras terminales).\n"
            f"Responde SOLO con un array JSON, sin texto ni explicaciones.\n"
            f"Formato exacto:\n"
            f'[{{"product": "GOA", "price": 1028.09}}, {{"product": "GOB", "price": 985.44}}]\n'
            f"CÃ³digos de producto: GOA=GasÃ³leo A, GOB=GasÃ³leo B, SP95=Gasolina 95, SP98=Gasolina 98.\n"
            f"Si no encuentras precios de MÃ©rida, responde: []\n\n"
            f"--- CORREO ---\n{email_text[:4000]}"
        )

        payload = _json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": 512,
                "responseMimeType": "application/json",
            }
        }).encode("utf-8")

        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-2.5-flash:generateContent?key={api_key}"
        )
        req = urllib.request.Request(url, data=payload,
                                     headers={"Content-Type": "application/json"})

        with urllib.request.urlopen(req, timeout=20) as resp:
            body = _json.loads(resp.read().decode("utf-8"))

        raw = body["candidates"][0]["content"]["parts"][0]["text"].strip()
        # Limpiar posibles bloques de cÃ³digo markdown (```json ... ```)
        if raw.startswith("```"):
            raw = re.sub(r"^```[a-zA-Z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw).strip()
        try:
            items = _json.loads(raw)
        except _json.JSONDecodeError:
            # Retry by extracting the first JSON array from noisy model output.
            arr_match = re.search(r"\[[\s\S]*\]", raw)
            if not arr_match:
                return [], "gemini_json_parse_error"
            try:
                items = _json.loads(arr_match.group(0))
            except _json.JSONDecodeError:
                return [], "gemini_json_parse_error"

        if not isinstance(items, list):
            logger.warning("Gemini devolviÃ³ formato inesperado: %s", raw[:200])
            return [], "gemini_invalid_response_format"

        results = []
        for item in items:
            product = str(item.get("product", "")).upper()
            try:
                price = float(item.get("price", 0))
            except (TypeError, ValueError):
                continue

            # ValidaciÃ³n de rango: precios de combustible en EspaÃ±a (â‚¬/mÂ³)
            if product not in ("GOA", "GOB", "SP95", "SP98", "GOC"):
                logger.warning("Gemini devolviÃ³ producto desconocido: %s", product)
                continue
            if not (700 <= price <= 2000):
                logger.warning("Gemini devolviÃ³ precio fuera de rango: %s=%s", product, price)
                continue

            results.append({
                "product":  product,
                "terminal": "MERIDA",
                "price":    price,
                "date":     msg_date,
            })

        if results:
            logger.info("Gemini extrajo %d precios para %s", len(results), supplier)
            return results, None
        else:
            logger.warning("Gemini no encontrÃ³ precios vÃ¡lidos para %s", supplier)
            return [], "gemini_no_valid_prices"

    except urllib.error.HTTPError as exc:
        logger.error("Error HTTP en fallback Gemini: %s", exc)
        return [], f"gemini_http_{exc.code}"

    except Exception as exc:
        logger.error("Error en fallback Gemini: %s", exc)
        return [], "gemini_exception"


# ---------------------------------------------------------------------------
# DetecciÃ³n de proveedor y despacho al extractor correcto
# ---------------------------------------------------------------------------

def identify_supplier(from_addr: str) -> Optional[str]:
    """Devuelve el nombre del proveedor o None."""
    from_lower = from_addr.lower()
    for supplier, config in SUPPLIER_CONFIG.items():
        for pattern in config["from_patterns"]:
            if pattern in from_lower:
                return supplier
    return None


def _identify_supplier_in_blob(blob: str, *, allow_forwarded_channel_suppliers: bool = False) -> Optional[str]:
    blob = (blob or "").lower()
    if not blob.strip():
        return None

    for supplier, config in SUPPLIER_CONFIG.items():
        if not allow_forwarded_channel_suppliers and supplier in FORWARDED_CHANNEL_SUPPLIERS:
            continue
        for pattern in config["from_patterns"]:
            if pattern and pattern.lower() in blob:
                return supplier

    return None


def identify_supplier_from_message_content(msg: email.message.Message) -> Optional[str]:
    """
    Detect supplier from message content (subject/body/PDF), useful for
    forwarded WhatsApp emails where sender is not the supplier.
    """
    chunks = [
        msg.get("Subject", "") or "",
        get_plain_text(msg) or "",
        get_all_text(msg) or "",
        get_pdf_attachments_text(msg) or "",
    ]
    blob = "\n".join(chunks).lower()
    if not blob.strip():
        return None

    subject_supplier = _identify_supplier_in_blob(msg.get("Subject", "") or "")
    if subject_supplier:
        return subject_supplier

    # Heuristics for forwarded WhatsApp/PDF messages where the sender is a
    # forwarding channel and the supplier only appears as a format clue.
    if (
        ("hq300" in blob or "hq400" in blob)
        and "exolum" in blob
        and any(token in blob for token in ("precios contado", "goa", "gn95", "gob"))
    ):
        return "Axoil"

    if (
        "productopvp con dto. prod. pleno" in blob
        or "producto pvp con dto. prod. pleno" in blob
        or ("gob movilidad" in blob and "i062clh - merida" in blob)
        or ("precios avia" in blob and "esergui" in blob)
    ):
        return "AVIA"

    blob_supplier = _identify_supplier_in_blob(blob)
    if blob_supplier:
        return blob_supplier

    explicit = re.search(r"(?im)\bproveedor\s*[:\-]\s*([^\r\n]{2,80})", blob)
    if explicit:
        hint = explicit.group(1).strip()
        hint_supplier = _identify_supplier_in_blob(hint)
        if hint_supplier:
            return hint_supplier

    return None


def process_email_message(msg: email.message.Message) -> dict:
    """
    Procesa un mensaje de correo completo.
    Retorna dict con 'supplier', 'subject', 'date', 'prices', 'error'.
    """
    result = {
        "supplier": None,
        "subject": msg.get("Subject", ""),
        "sender": msg.get("From", ""),
        "date": None,
        "prices": [],
        "error": None,
        "ai_fallback_used": False,
        "method_used": "none",
        "fallback_reason": None,
    }

    # Fecha del mensaje
    date_str = msg.get("Date", "")
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(date_str)
        result["date"] = dt.date().isoformat()
    except Exception:
        result["date"] = date.today().isoformat()

    if is_veeder_tank_email(msg):
        tank_result = extract_veeder_tank_readings(msg)
        tank_result["date"] = tank_result.get("date") or result["date"]
        return tank_result

    # Detectar proveedor (buscar en el FROM original, que puede estar reenviado)
    from_header = msg.get("From", "")
    # Si el correo estÃ¡ reenviado ("RV:"), buscar en el cuerpo original
    forwarded_channel_supplier = None
    if "forwarded-prices@example.com" in from_header.lower():
        forwarded_channel_supplier = "Forwarded Prices Channel"
        supplier = None
    else:
        supplier = identify_supplier(from_header)

    # Si no encontramos en FROM (es porque es un reenvÃ­o desde EXAMPLE COMPANY.com),
    # buscar el FROM original en el texto plano
    if not supplier:
        plain = get_plain_text(msg)
        # Buscar patrÃ³n "De: correo@proveedor.com"
        forwarded_from = extract_forwarded_from_address(plain)
        if forwarded_from:
            supplier = identify_supplier(forwarded_from)

    if not supplier:
        supplier = identify_supplier_from_message_content(msg)

    if not supplier and forwarded_channel_supplier:
        supplier = forwarded_channel_supplier

    if not supplier:
        result["error"] = f"Proveedor no reconocido: {from_header}"
        result["fallback_reason"] = "supplier_unrecognized"
        logger.warning(result["error"])
        return result

    result["supplier"] = supplier

    # Llamar al extractor correspondiente
    extractor_name = SUPPLIER_CONFIG[supplier]["extractor"]
    extractor_fn = globals().get(extractor_name)

    if not extractor_fn:
        result["error"] = f"No hay extractor para {supplier}"
        result["fallback_reason"] = "supplier_extractor_missing"
        return result

    try:
        prices = extractor_fn(msg, result["date"])
        if prices:
            result["prices"] = _select_preferred_terminal_prices(prices)
            result["method_used"] = "regex_supplier"
            return result

        result["fallback_reason"] = "supplier_regex_no_prices"

        # Fallback 1: generic regex over combined plain + html text
        generic_prices = extract_generic_prices(msg, result["date"], supplier)
        if generic_prices:
            result["prices"] = _select_preferred_terminal_prices(generic_prices)
            result["method_used"] = "regex_generic"
            return result

        # Fallback 2: Gemini
        logger.info("Regex sin precios para %s - intentando Gemini", supplier)
        full_text = get_all_text(msg)
        ai_prices, ai_error = _extract_prices_with_ai(supplier, full_text, result["date"])
        if ai_prices:
            result["prices"] = _select_preferred_terminal_prices(ai_prices)
            result["ai_fallback_used"] = True
            result["method_used"] = "gemini_fallback"
            return result

        result["fallback_reason"] = f"{result['fallback_reason']};{ai_error or 'gemini_unknown_error'}"
        if has_no_availability_notice(msg):
            result["fallback_reason"] = f"{result['fallback_reason']};supplier_no_availability"
            result["error"] = "Sin precios disponibles en productos/terminales (sin existencias o no disponible)"
        else:
            result["error"] = "No se extrajeron precios (regex proveedor, regex generico ni IA)"
    except Exception as e:
        logger.exception("Error extrayendo precios de %s", supplier)
        result["fallback_reason"] = "supplier_regex_exception"

        # Fallback 1: generic regex when supplier extractor crashes
        try:
            generic_prices = extract_generic_prices(msg, result["date"], supplier)
            if generic_prices:
                result["prices"] = _select_preferred_terminal_prices(generic_prices)
                result["method_used"] = "regex_generic"
                return result
        except Exception:
            logger.exception("Error en fallback regex generico para %s", supplier)

        # Fallback 2: Gemini when supplier extractor crashes
        full_text = get_all_text(msg)
        ai_prices, ai_error = _extract_prices_with_ai(supplier, full_text, result["date"])
        if ai_prices:
            result["prices"] = _select_preferred_terminal_prices(ai_prices)
            result["ai_fallback_used"] = True
            result["method_used"] = "gemini_fallback"
            return result

        result["fallback_reason"] = f"supplier_regex_exception;{ai_error or 'gemini_unknown_error'}"
        if has_no_availability_notice(msg):
            result["fallback_reason"] = f"{result['fallback_reason']};supplier_no_availability"
            result["error"] = "Sin precios disponibles en productos/terminales (sin existencias o no disponible)"
        else:
            result["error"] = f"No se extrajeron precios tras excepcion del extractor: {e}"

    return result


# ---------------------------------------------------------------------------
# MÃ³dulo IMAP - Polling de correos
# ---------------------------------------------------------------------------

def fetch_new_emails(
    imap_host: str,
    imap_port: int,
    username: str,
    password: str,
    folder: str = "INBOX",
    mark_seen: bool = True,
) -> list:
    """
    Conecta a un servidor IMAP, busca correos NO VISTOS de proveedores conocidos
    y retorna una lista de resultados procesados.

    Args:
        imap_host:  Servidor IMAP (ej: 'imap.gmail.com')
        imap_port:  Puerto (ej: 993 para SSL)
        username:   Email (ej: 'operations@example-company.com')
        password:   ContraseÃ±a o app password
        folder:     Carpeta a revisar (default: INBOX)
        mark_seen:  Si True, marca los correos como leÃ­dos tras procesarlos

    Returns:
        Lista de dicts con la info extraÃ­da de cada correo procesado
    """
    results = []
    mail = None

    try:
        logger.info(f"[IMAP] Conectando a {imap_host}:{imap_port}")
        mail = imaplib.IMAP4_SSL(imap_host, imap_port)
        mail.login(username, password)
        mail.select(folder)

        # Buscar correos no vistos de proveedores conocidos
        # Usamos UNSEEN para no reprocesar correos ya leÃ­dos
        status, message_ids = mail.search(None, "UNSEEN")

        if status != "OK":
            logger.warning("[IMAP] No se pudieron buscar correos")
            return results

        ids = message_ids[0].split()
        logger.info(f"[IMAP] {len(ids)} correos no vistos encontrados")

        for msg_id in ids:
            try:
                status, data = mail.fetch(msg_id, "(RFC822)")
                if status != "OK":
                    continue

                raw_email = data[0][1]
                msg = BytesParser(policy=policy.default).parsebytes(raw_email)

                # Verificar si es de un proveedor conocido antes de procesar
                from_addr = msg.get("From", "")
                plain = get_plain_text(msg)
                forwarded_from = extract_forwarded_from_address(plain)
                original_from = forwarded_from or from_addr

                content_supplier = identify_supplier_from_message_content(msg)
                if (
                    not identify_supplier(from_addr)
                    and not identify_supplier(original_from)
                    and not content_supplier
                ):
                    # Correo no relacionado, omitir
                    continue

                # Procesar
                result = process_email_message(msg)
                results.append(result)
                logger.info(
                    f"[IMAP] Procesado: {result['supplier']} | "
                    f"{len(result['prices'])} precios | "
                    f"Error: {result['error']}"
                )

                # Marcar como visto si corresponde
                if mark_seen and result["prices"]:
                    mail.store(msg_id, "+FLAGS", "\\Seen")

            except Exception as e:
                logger.exception(f"[IMAP] Error procesando mensaje {msg_id}: {e}")

    except imaplib.IMAP4.error as e:
        logger.error(f"[IMAP] Error de conexiÃ³n: {e}")
    finally:
        if mail:
            try:
                mail.close()
                mail.logout()
            except Exception:
                pass

    return results


def process_and_save_prices(db_session, results: list, supplier_map: dict) -> int:
    """
    Guarda los precios extraÃ­dos en la base de datos.

    Args:
        db_session:   SesiÃ³n SQLAlchemy activa
        results:      Lista de resultados de fetch_new_emails()
        supplier_map: Dict {nombre_proveedor: objeto_Supplier} de la BD

    Returns:
        NÃºmero de precios guardados
    """
    from models import Price  # Import local para evitar circular imports
    saved = 0

    for result in results:
        if not result["prices"]:
            continue

        supplier_name = result["supplier"]
        supplier_obj = supplier_map.get(supplier_name)

        if not supplier_obj:
            logger.warning(f"Proveedor '{supplier_name}' no encontrado en BD")
            continue

        for price_data in result["prices"]:
            try:
                # Evitar duplicados: mismo proveedor + producto + terminal + fecha
                from models import Price
                existing = db_session.query(Price).filter_by(
                    supplier_id=supplier_obj.id,
                    product=price_data["product"],
                    date=datetime.fromisoformat(price_data["date"]).date(),
                ).first()

                if existing:
                    # Actualizar precio si ya existe para hoy
                    existing.base_price = price_data["price"]
                    logger.debug(f"Precio actualizado: {supplier_name} {price_data['product']}")
                else:
                    new_price = Price(
                        supplier_id=supplier_obj.id,
                        product=price_data["product"],
                        base_price=price_data["price"],
                        date=datetime.fromisoformat(price_data["date"]).date(),
                    )
                    db_session.add(new_price)
                    saved += 1

            except Exception as e:
                logger.exception(f"Error guardando precio: {e}")

    try:
        db_session.commit()
    except Exception as e:
        db_session.rollback()
        logger.error(f"Error en commit: {e}")

    return saved


# ---------------------------------------------------------------------------
# FunciÃ³n de prueba: procesar ficheros .eml locales
# ---------------------------------------------------------------------------

def test_local_eml(file_path: str) -> dict:
    """
    Carga y procesa un fichero .eml local. Ãštil para pruebas sin IMAP.

    Usage:
        result = test_local_eml("C:/Downloads/email.eml")
        for p in result["prices"]:
            print(p)
    """
    with open(file_path, "rb") as f:
        msg = BytesParser(policy=policy.default).parse(f)
    return process_email_message(msg)


if __name__ == "__main__":
    import json
    import sys

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    if len(sys.argv) < 2:
        print("Uso: python email_processor.py <ruta_al_archivo.eml>")
        print("\nEjemplo:")
        print('  python email_processor.py "C:\\Downloads\\dyneff.eml"')
        sys.exit(1)

    file_path = sys.argv[1]
    result = test_local_eml(file_path)

    print(f"\n{'='*60}")
    print(f"Proveedor : {result['supplier']}")
    print(f"Fecha     : {result['date']}")
    print(f"Asunto    : {result['subject']}")
    print(f"Error     : {result['error']}")
    print(f"Precios   : {len(result['prices'])}")
    print("-" * 60)
    for p in result["prices"]:
        print(f"  {p['product']:6} | {p['terminal'] or 'N/A':12} | {p['price']:10.3f} â‚¬/mÂ³")
    print("=" * 60)
