"""Per-file locks (quote_file_locks), so two people never process the same quote PDF at once."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from app.database.connection import DatabaseConnection

UNKNOWN_OWNER = "Unknown"


def file_key(path: Path) -> str:
    """Windows paths are case-insensitive, so the lock key is the full path in lower case."""
    return str(path).casefold()


class FileLockRepository:
    def __init__(self, connection: DatabaseConnection | None = None) -> None:
        self.connection = connection or DatabaseConnection()

    def claim(
        self, paths: list[Path], owner: str, scan_id: UUID, lock_minutes: int,
    ) -> tuple[list[Path], list[dict]]:
        """Lock each file for owner. A file is taken when it is free, its lock expired, or owner already
        holds it. Returns (claimed paths, [{path, locked_by, locked_at, expires_at}] held by someone else)."""
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=lock_minutes)
        claimed: list[Path] = []
        locked: list[dict] = []
        with self.connection.connect() as db, db.cursor() as cursor:
            for path in paths:
                cursor.execute(
                    """INSERT INTO quote_file_locks (file_key, file_path, locked_by, scan_id, locked_at, expires_at)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (file_key) DO UPDATE
                       SET file_path = EXCLUDED.file_path, locked_by = EXCLUDED.locked_by,
                           scan_id = EXCLUDED.scan_id, locked_at = EXCLUDED.locked_at,
                           expires_at = EXCLUDED.expires_at
                       WHERE quote_file_locks.expires_at < %s OR quote_file_locks.locked_by = EXCLUDED.locked_by
                       RETURNING file_key""",
                    (file_key(path), str(path), owner, scan_id, now, expires_at, now),
                )
                if cursor.fetchone():
                    claimed.append(path)
                    continue
                cursor.execute(
                    "SELECT locked_by, locked_at, expires_at FROM quote_file_locks WHERE file_key = %s",
                    (file_key(path),),
                )
                holder = cursor.fetchone()
                locked.append({
                    "path": path,
                    "locked_by": holder[0] if holder else UNKNOWN_OWNER,
                    "locked_at": holder[1] if holder else None,
                    "expires_at": holder[2] if holder else None,
                })
        return claimed, locked

    def release(self, path: Path) -> None:
        with self.connection.connect() as db, db.cursor() as cursor:
            cursor.execute("DELETE FROM quote_file_locks WHERE file_key = %s", (file_key(path),))
