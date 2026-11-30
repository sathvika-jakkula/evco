"""Filesystem-backed quote scan service."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from app.core.exceptions import BusinessException, TechnicalException
from app.database.quote_scan_repository import QuoteScanRepository


class MonitoringService:
    """Lists quote PDFs from a monitored incoming folder and records each scan."""

    def __init__(self, scan_repository: QuoteScanRepository | None = None) -> None:
        self.scan_repository = scan_repository or QuoteScanRepository()

    def scan_and_claim(
        self, folder_path: str, recursive: bool, file_names: list[str] | None = None,
        wxo_username: str | None = None,
    ) -> tuple[UUID, datetime, list[str]]:
        scan_started_at = datetime.now(timezone.utc)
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
        self.scan_repository.record_scan(scan_id, detected_files, scan_started_at, initiated_by=username)
        return scan_id, datetime.now(timezone.utc), detected_files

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
