"""Runtime locks used to serialize long-running background writes on SQLite."""

import threading


# SQLite allows a single writer at a time. This lock serializes the long-running
# background jobs that write many rows, such as IMAP processing and Proconsi import.
background_db_job_lock = threading.Lock()

# A Proconsi import should never run twice at the same time, regardless of the
# database backend. Parallel imports touch the same customers, locations and
# orders and can deadlock even on PostgreSQL.
delivery_import_lock = threading.Lock()


def should_serialize_background_db_jobs(database_uri: str | None) -> bool:
    """Only serialize long-running writers when using SQLite."""
    return str(database_uri or "").strip().lower().startswith("sqlite:")
