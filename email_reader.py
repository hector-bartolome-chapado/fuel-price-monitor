"""
Email reader module.
Connects to IMAP server and reads fuel price emails.
"""
import imaplib
import email
import socket
from email.header import decode_header
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta
import re
import hashlib
import os
import io
import logging
import time

logger = logging.getLogger(__name__)


class EmailReader:
    """Reads emails via IMAP and extracts content + attachments."""

    def __init__(self, server, port, address, password, timeout_seconds=30, max_runtime_seconds=50):
        self.server = server
        self.port = port
        self.address = address
        self.password = password
        self.timeout_seconds = timeout_seconds
        self.max_runtime_seconds = max_runtime_seconds
        self.connection = None

    def connect(self):
        """Establish IMAP connection."""
        try:
            self.connection = imaplib.IMAP4_SSL(self.server, self.port, timeout=self.timeout_seconds)
            self.connection.login(self.address, self.password)
            logger.info("Connected to IMAP server %s", self.server)
            return True
        except Exception as e:
            logger.error("IMAP connection failed: %s", str(e))
            return False

    def disconnect(self):
        """Close IMAP connection."""
        if self.connection:
            try:
                self.connection.logout()
            except Exception:
                pass
            self.connection = None

    def _list_mailboxes(self):
        """Return mailbox names reported by IMAP LIST."""
        if not self.connection:
            return []
        names = []
        try:
            status, data = self.connection.list()
            if status != "OK" or not data:
                return []
            for raw in data:
                text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
                match = re.match(r'^\(.*\)\s+"[^"]*"\s+(.*)$', text)
                if match:
                    mailbox = match.group(1).strip()
                    if mailbox.startswith('"') and mailbox.endswith('"'):
                        mailbox = mailbox[1:-1]
                    names.append(mailbox)
                else:
                    parts = text.rsplit(" ", 1)
                    if parts:
                        mailbox = parts[-1].strip().strip('"')
                        names.append(mailbox)
        except Exception:
            return []
        # Deduplicate while preserving order.
        deduped = []
        seen = set()
        for n in names:
            if not n or n in seen:
                continue
            seen.add(n)
            deduped.append(n)
        return deduped

    def _resolve_folder_name(self, requested_name, available_folders):
        """
        Resolve a requested folder against available mailbox names.
        Accepts exact, case-insensitive, and suffix matches (e.g. INBOX/Precios).
        """
        if not requested_name:
            return requested_name
        req = requested_name.strip().lower()
        if not req:
            return requested_name

        # Exact / case-insensitive
        for name in available_folders:
            if name.strip().lower() == req:
                return name

        # Match by tail segment, e.g. request "Precios" -> "INBOX.Precios"
        for name in available_folders:
            low = name.strip().lower()
            tail = re.split(r"[./\\\\]", low)[-1]
            if tail == req:
                return name

        # Suffix match by common delimiters
        for name in available_folders:
            low = name.strip().lower()
            if low.endswith("/" + req) or low.endswith("." + req):
                return name
            # quoted separators occasionally appear escaped
            if low.endswith("\\" + req):
                return name

        return requested_name

    def _decode_header_value(self, value):
        """Decode an email header value."""
        if value is None:
            return ""
        decoded_parts = decode_header(value)
        result = []
        for part, charset in decoded_parts:
            if isinstance(part, bytes):
                try:
                    result.append(part.decode(charset or "utf-8", errors="replace"))
                except (LookupError, UnicodeDecodeError):
                    result.append(part.decode("utf-8", errors="replace"))
            else:
                result.append(part)
        return " ".join(result)

    def _get_text_content(self, msg):
        """Extract text content from an email message."""
        text_parts = []

        if msg.is_multipart():
            for part in msg.walk():
                content_type = part.get_content_type()
                content_disposition = str(part.get("Content-Disposition", ""))

                # Skip attachments for text extraction
                if "attachment" in content_disposition:
                    continue

                if content_type == "text/plain":
                    try:
                        charset = part.get_content_charset() or "utf-8"
                        payload = part.get_payload(decode=True)
                        if payload:
                            text_parts.append(payload.decode(charset, errors="replace"))
                    except Exception as e:
                        logger.warning("Could not decode text part: %s", e)

                elif content_type == "text/html" and not text_parts:
                    try:
                        charset = part.get_content_charset() or "utf-8"
                        payload = part.get_payload(decode=True)
                        if payload:
                            # Basic HTML to text (strip tags)
                            import re
                            html = payload.decode(charset, errors="replace")
                            # Remove style and script tags
                            html = re.sub(r'<(style|script)[^>]*>.*?</\1>', '', html, flags=re.DOTALL | re.IGNORECASE)
                            # Replace <br>, <p>, <tr>, <li> with newlines
                            html = re.sub(r'<br\s*/?>', '\n', html, flags=re.IGNORECASE)
                            html = re.sub(r'</(p|tr|li|div|h[1-6])>', '\n', html, flags=re.IGNORECASE)
                            # Replace <td> with tab
                            html = re.sub(r'<td[^>]*>', '\t', html, flags=re.IGNORECASE)
                            # Strip remaining tags
                            text = re.sub(r'<[^>]+>', '', html)
                            # Decode HTML entities
                            import html as html_module
                            text = html_module.unescape(text)
                            text_parts.append(text)
                    except Exception as e:
                        logger.warning("Could not decode HTML part: %s", e)
        else:
            try:
                charset = msg.get_content_charset() or "utf-8"
                payload = msg.get_payload(decode=True)
                if payload:
                    text_parts.append(payload.decode(charset, errors="replace"))
            except Exception as e:
                logger.warning("Could not decode message body: %s", e)

        return "\n".join(text_parts)

    def _get_attachments(self, msg):
        """Extract file attachments from an email message."""
        attachments = []

        if not msg.is_multipart():
            return attachments

        for part in msg.walk():
            content_disposition = str(part.get("Content-Disposition", ""))
            if "attachment" not in content_disposition:
                # Also check for inline PDFs and spreadsheets
                content_type = part.get_content_type()
                if content_type not in [
                    "application/pdf",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "application/vnd.ms-excel",
                    "text/csv",
                    "application/octet-stream",
                ]:
                    continue

            filename = part.get_filename()
            if filename:
                filename = self._decode_header_value(filename)
            else:
                content_type = part.get_content_type()
                ext_map = {
                    "application/pdf": ".pdf",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
                    "application/vnd.ms-excel": ".xls",
                    "text/csv": ".csv",
                }
                ext = ext_map.get(content_type, ".bin")
                filename = f"attachment{ext}"

            payload = part.get_payload(decode=True)
            if payload:
                attachments.append({
                    "filename": filename,
                    "content_type": part.get_content_type(),
                    "data": payload,
                })

        return attachments

    def _parse_message_date(self, value):
        """Parse RFC2822 date header into local naive datetime."""
        if not value:
            return None
        try:
            parsed = parsedate_to_datetime(value)
            if parsed is None:
                return None
            if parsed.tzinfo is not None:
                return parsed.astimezone().replace(tzinfo=None)
            return parsed
        except Exception:
            return None

    def _parse_internal_date(self, fetch_meta):
        """
        Parse IMAP INTERNALDATE from FETCH metadata into local naive datetime.
        Example token inside metadata:
          INTERNALDATE "05-Mar-2026 12:34:56 +0100"
        """
        if not fetch_meta:
            return None
        try:
            if isinstance(fetch_meta, bytes):
                meta_text = fetch_meta.decode("utf-8", errors="replace")
            else:
                meta_text = str(fetch_meta)

            match = re.search(r'INTERNALDATE "([^"]+)"', meta_text)
            if not match:
                return None

            parsed = parsedate_to_datetime(match.group(1))
            if parsed is None:
                return None
            if parsed.tzinfo is not None:
                return parsed.astimezone().replace(tzinfo=None)
            return parsed
        except Exception:
            return None

    def _build_dedup_message_id(self, header_message_id, sender, subject, effective_dt, folder_name):
        """
        Build a stable dedup id that avoids false collisions when providers reuse Message-ID.
        """
        header_mid = (header_message_id or "").strip()
        if header_mid:
            dt_part = effective_dt.strftime("%Y%m%d%H%M%S") if effective_dt else "nodt"
            raw = f"{header_mid}::{dt_part}"
        else:
            dt_part = effective_dt.strftime("%Y%m%d%H%M%S") if effective_dt else "nodt"
            raw = f"{dt_part}::{(sender or '').strip()}::{(subject or '').strip()}::{(folder_name or '').strip()}"

        # Keep within DB column limit.
        if len(raw) > 490:
            digest = hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()
            return f"dedup:{digest}"
        return raw

    def fetch_emails_since(self, since_dt, processed_message_ids=None, folders=None, expand_inbox_folders=False):
        """
        Fetch unprocessed emails since a datetime from one or more folders.

        Args:
            since_dt: Datetime lower bound (inclusive).
            processed_message_ids: Set of already processed message IDs to skip.
            folders: Optional list of IMAP folders to scan.

        Returns:
            List of dicts with email data.
        """
        if processed_message_ids is None:
            processed_message_ids = set()
        if folders is None or not folders:
            folders = ["INBOX"]
        if since_dt is None:
            since_dt = datetime.now() - timedelta(hours=24)

        if not self.connection:
            if not self.connect():
                return []

        deadline = time.monotonic() + max(5, int(self.max_runtime_seconds or 50))
        results = []
        skipped_duplicates = 0
        duplicate_samples = []
        batch_seen_message_ids = set()
        moeve_total_seen = 0
        moeve_new_candidates = 0
        moeve_dedup_skipped = 0
        total_scanned_ids = 0

        def is_moeve_email(sender_value, subject_value):
            blob = f"{sender_value} {subject_value}".lower()
            return (
                "moeve" in blob
                or "prices@supplier-g.example" in blob
                or "orders@supplier-g.example" in blob
            )

        try:
            search_since = since_dt.strftime("%d-%b-%Y")
            available_folders = self._list_mailboxes()
            if available_folders:
                logger.info("IMAP folders available: %s", ", ".join(available_folders[:20]))
            folders_to_scan = list(folders)
            if expand_inbox_folders and available_folders:
                skip_tokens = (
                    "trash", "eliminados", "spam", "junk", "sent",
                    "enviados", "draft", "borrador",
                    "correo electr", "no deseado",
                )
                for name in available_folders:
                    low = name.lower()
                    if not low.startswith("inbox."):
                        continue
                    if any(token in low for token in skip_tokens):
                        continue
                    if name not in folders_to_scan:
                        folders_to_scan.append(name)
            requested_display = ",".join(folders_to_scan)

            for folder in folders_to_scan:
                if time.monotonic() >= deadline:
                    logger.warning("Email fetch stopped by max runtime before scanning folder %s", folder)
                    break
                resolved_folder = self._resolve_folder_name(folder, available_folders)
                # imaplib requires double-quoting folder names that contain spaces or
                # special characters (e.g. "INBOX.5 PRECIOS").
                imap_folder_arg = (
                    f'"{resolved_folder}"'
                    if (" " in resolved_folder and not resolved_folder.startswith('"'))
                    else resolved_folder
                )
                status, _ = self.connection.select(imap_folder_arg)
                if status != "OK":
                    logger.warning(
                        "Could not select IMAP folder '%s' (resolved='%s') from requested=%s",
                        folder,
                        resolved_folder,
                        requested_display,
                    )
                    continue

                status, message_ids = self.connection.search(None, f'(SINCE "{search_since}")')
                if status != "OK" or not message_ids or not message_ids[0]:
                    continue

                ids = message_ids[0].split()
                total_scanned_ids += len(ids)

                for email_id in ids:
                    if time.monotonic() >= deadline:
                        logger.warning("Email fetch stopped by max runtime while scanning folder %s", resolved_folder)
                        break
                    try:
                        status, msg_data = self.connection.fetch(email_id, "(INTERNALDATE RFC822)")
                        if status != "OK":
                            continue

                        fetch_meta = msg_data[0][0] if msg_data and msg_data[0] else b""
                        raw_bytes = msg_data[0][1] if msg_data and msg_data[0] else b""
                        if not raw_bytes:
                            continue

                        msg = email.message_from_bytes(raw_bytes)
                        sender = self._decode_header_value(msg.get("From", ""))
                        subject = self._decode_header_value(msg.get("Subject", ""))
                        is_moeve = is_moeve_email(sender, subject)
                        if is_moeve:
                            moeve_total_seen += 1

                        date_str = msg.get("Date", "")
                        msg_dt = self._parse_message_date(date_str)
                        internal_dt = self._parse_internal_date(fetch_meta)
                        effective_dt = internal_dt or msg_dt
                        if effective_dt is not None and effective_dt < since_dt:
                            continue

                        # Build robust message id for deduplication.
                        original_message_id = (msg.get("Message-ID", "") or "").strip()
                        message_id = self._build_dedup_message_id(
                            original_message_id,
                            sender,
                            subject,
                            effective_dt,
                            resolved_folder,
                        )

                        if message_id in processed_message_ids or message_id in batch_seen_message_ids:
                            skipped_duplicates += 1
                            if is_moeve:
                                moeve_dedup_skipped += 1
                            if len(duplicate_samples) < 5:
                                duplicate_samples.append({
                                    "message_id": message_id,
                                    "sender": sender,
                                    "subject": subject,
                                })
                            continue

                        if is_moeve:
                            moeve_new_candidates += 1

                        # Extract content
                        text_content = self._get_text_content(msg)
                        attachments = self._get_attachments(msg)
                        batch_seen_message_ids.add(message_id)
                        results.append({
                            "message_id": message_id,
                            "original_message_id": original_message_id,
                            "subject": subject,
                            "sender": sender,
                            "date": date_str,
                            "date_parsed": msg_dt,
                            "internal_date_parsed": internal_dt,
                            "text_content": text_content,
                            "attachments": attachments,
                            "raw_bytes": raw_bytes,
                        })

                    except socket.timeout as e:
                        logger.error("Timeout processing email %s in folder %s: %s", email_id, resolved_folder, str(e))
                        self.disconnect()
                        return results
                    except Exception as e:
                        logger.error("Error processing email %s in folder %s: %s", email_id, resolved_folder, str(e))
                        continue

        except socket.timeout as e:
            logger.error("IMAP timeout fetching emails: %s", str(e))
            self.disconnect()
        except Exception as e:
            logger.error("Error fetching emails: %s", str(e))
            # Try to reconnect
            self.disconnect()

        logger.info(
            "Scanned %d emails since %s in folders=%s. New candidates=%d",
            total_scanned_ids,
            since_dt.strftime("%Y-%m-%d %H:%M:%S"),
            ",".join(folders),
            len(results),
        )

        if moeve_total_seen:
            logger.info(
                "[MOEVE-CHECK] Found %d Moeve emails since %s (new=%d, dedup_skipped=%d).",
                moeve_total_seen,
                since_dt.strftime("%Y-%m-%d %H:%M:%S"),
                moeve_new_candidates,
                moeve_dedup_skipped,
            )
        else:
            logger.info("[MOEVE-CHECK] No Moeve emails found since %s.", since_dt.strftime("%Y-%m-%d %H:%M:%S"))

        if skipped_duplicates:
            logger.info(
                "Skipped %d emails already processed (message_id dedup).",
                skipped_duplicates,
            )
            for sample in duplicate_samples:
                logger.info(
                    "Dedup sample | sender=%s | subject=%s | message_id=%s",
                    sample["sender"],
                    sample["subject"],
                    sample["message_id"],
                )

        return results

    def fetch_todays_emails(self, processed_message_ids=None):
        """
        Backward-compatible wrapper: fetch emails from today's midnight.
        """
        day_start = datetime.combine(datetime.now().date(), datetime.min.time())
        return self.fetch_emails_since(day_start, processed_message_ids=processed_message_ids, folders=["INBOX"])
