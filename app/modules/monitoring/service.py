"""Filesystem-backed quote scan service."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from app.core.config import settings
from app.core.folder_access import ensure_folder_access
from app.core.exceptions import BusinessException, TechnicalException
from app.database.file_lock_repository import UNKNOWN_OWNER, FileLockRepository
from app.database.quote_scan_repository import QuoteScanRepository


class MonitoringService:
    """Lists quote PDFs from a monitored incoming folder, locks them for the caller and records the scan.

    A file locked by another user (an earlier scan that has not moved it yet) is not returned; it is
    listed in locked_files instead. The same user can scan their own locked files again.
    """

    def __init__(
        self, scan_repository: QuoteScanRepository | None = None, lock_repository: FileLockRepository | None = None,
    ) -> None:
        self.scan_repository = scan_repository or QuoteScanRepository()
        self.lock_repository = lock_repository or FileLockRepository()

    def scan_and_claim(
        self, folder_path: str, recursive: bool, file_names: list[str] | None = None,
        wxo_username: str | None = None,
    ) -> tuple[UUID, datetime, list[str], list[dict]]:
        scan_started_at = datetime.now(timezone.utc)
        ensure_folder_access(folder_path)
        incoming_folder = Path(folder_path).expanduser()
        try:
            incoming_folder = incoming_folder.resolve()
            folder_exists = incoming_folder.exists()
        except OSError as exc:
            if self._is_access_error(exc):
                raise self._no_access(incoming_folder) from exc
            raise
        if not folder_exists:
            raise BusinessException(
                message="The monitored folder does not exist",
                code="MONITORED_FOLDER_NOT_FOUND",
                status_code=404,
                details={"folder_path": str(incoming_folder)},
            )
        if not incoming_folder.is_dir():
            raise BusinessException(
                message="The monitored path must be a folder",
                code="MONITORED_PATH_NOT_DIRECTORY",
                status_code=400,
                details={"folder_path": str(incoming_folder)},
            )

        wanted = {n.strip().replace("\\", "/").casefold() for n in (file_names or []) if n and n.strip()}

        candidates = incoming_folder.rglob("*") if recursive else incoming_folder.glob("*")
        detected_files: list[str] = []
        try:
            for candidate in sorted(candidates, key=lambda item: str(item).casefold()):
                if not candidate.is_file() or candidate.suffix.casefold() != ".pdf":
                    continue
                relative_path = candidate.relative_to(incoming_folder)
                if wanted and relative_path.as_posix().casefold() not in wanted and candidate.name.casefold() not in wanted:
                    continue
                detected_files.append(relative_path.as_posix())
        except OSError as exc:
            if self._is_access_error(exc):
                raise self._no_access(incoming_folder) from exc
            raise TechnicalException(
                message="Unable to scan the monitored folder",
                code="FOLDER_SCAN_FAILED",
                details={"folder_path": str(incoming_folder)},
            ) from exc

        scan_id = uuid4()
        username = wxo_username.strip() if wxo_username and wxo_username.strip() else None
        claimed, held = self.lock_repository.claim(
            [incoming_folder / name for name in detected_files], username or UNKNOWN_OWNER, scan_id,
            settings.FILE_LOCK_MINUTES,
        )
        claimed_keys = {str(path) for path in claimed}
        claimed_files = [name for name in detected_files if str(incoming_folder / name) in claimed_keys]
        locked_files = [
            {
                "file_name": lock["path"].relative_to(incoming_folder).as_posix(),
                "locked_by": lock["locked_by"],
                "locked_at": lock["locked_at"],
                "lock_expires_at": lock["expires_at"],
            }
            for lock in held
        ]
        if detected_files and not claimed_files:
            in_use = ", ".join(f"{lock['file_name']} (locked by {lock['locked_by']})" for lock in locked_files)
            raise BusinessException(
                message=f"The requested file(s) are already being processed by another user: {in_use}. "
                        "Try again once they finish.",
                code="QUOTE_FILES_LOCKED",
                status_code=409,
                details={"folder_path": str(incoming_folder), "locked_files": [
                    {**lock, "locked_at": str(lock["locked_at"]), "lock_expires_at": str(lock["lock_expires_at"])}
                    for lock in locked_files
                ]},
            )
        self.scan_repository.record_scan(scan_id, claimed_files, scan_started_at, initiated_by=username)
        return scan_id, datetime.now(timezone.utc), claimed_files, locked_files

    # Windows errors for denied share/folder access: access denied, bad logon, logon restriction.
    _ACCESS_WINERRORS = {5, 1326, 1327, 1331, 1907, 86}

    @classmethod
    def _is_access_error(cls, exc: OSError) -> bool:
        return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in cls._ACCESS_WINERRORS

    @staticmethod
    def _no_access(folder: Path) -> BusinessException:
        return BusinessException(
            message="No access to the monitored folder. The API service account does not have permission to read it.",
            code="MONITORED_FOLDER_NO_ACCESS",
            status_code=403,
            details={"folder_path": str(folder)},
        )
