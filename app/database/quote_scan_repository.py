"""Persistence operations for the quote_scans / quote_scan_files tables."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.database.connection import DatabaseConnection


class QuoteScanRepository:
    def __init__(self, connection: DatabaseConnection | None = None) -> None:
        self.connection = connection or DatabaseConnection()

    def record_scan(
        self, scan_id: UUID, filenames: list[str], scan_started_at: datetime, initiated_by: str | None = None,
    ) -> None:
        """Insert one quote_scans row plus one quote_scan_files row per filename, in a single transaction."""
        now = datetime.now(timezone.utc)
        with self.connection.connect() as db, db.cursor() as cursor:
            cursor.execute(
                """INSERT INTO quote_scans (scan_id, scan_status, total_files_found, successful_files,
                   failed_files, scan_started_at, scan_completed_at, created_at, initiated_by)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (scan_id, "COMPLETED", len(filenames), 0, 0, scan_started_at, now, now, initiated_by),
            )
            for filename in filenames:
                cursor.execute(
                    """INSERT INTO quote_scan_files (scan_file_id, scan_id, filename, file_status, created_at)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (uuid4(), scan_id, filename, "SCANNED", now),
                )

    def resolve_scan_file_id(self, scan_id: UUID, filename: str) -> UUID | None:
        with self.connection.connect() as db, db.cursor() as cursor:
            cursor.execute(
                "SELECT scan_file_id FROM quote_scan_files WHERE scan_id = %s AND filename = %s",
                (scan_id, filename),
            )
            row = cursor.fetchone()
            return row[0] if row else None

    def get_processing_ids_for_scans(self, scan_ids: list[UUID]) -> list[UUID]:
        """Every processing_id whose quote came from one of the given scans, in scan-file order."""
        with self.connection.connect() as db, db.cursor() as cursor:
            cursor.execute(
                """SELECT qp.processing_id FROM quote_processing qp
                   JOIN quote_scan_files qsf ON qsf.scan_file_id = qp.scan_file_id
                   WHERE qsf.scan_id = ANY(%s)
                   ORDER BY qsf.created_at, qp.created_at""",
                (list(scan_ids),),
            )
            return [row[0] for row in cursor.fetchall()]

    def mark_file_moved(self, filename: str) -> None:
        """Advances file_status to MOVED for a scanned file once move-quote-file has relocated
        it - no scan_id is available at that call site, so this targets whichever row(s) for
        this filename are still SCANNED rather than a single row by primary key."""
        with self.connection.connect() as db, db.cursor() as cursor:
            cursor.execute(
                "UPDATE quote_scan_files SET file_status = 'MOVED' WHERE filename = %s AND file_status = 'SCANNED'",
                (filename,),
            )
