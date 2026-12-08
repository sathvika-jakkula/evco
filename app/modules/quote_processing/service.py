"""Quote processing pipeline result/exception persistence (T17-T20) and the
final move-to-folder step (T22). T18-T20 are not yet implemented."""

import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import List
from uuid import UUID

from app.core.exceptions import BusinessException
from app.core.folder_access import ensure_folder_access
from app.database.api_audit_log_repository import ApiAuditLogRepository
from app.database.quote_processing_repository import QuoteProcessingRepository
from app.database.file_lock_repository import FileLockRepository
from app.database.quote_scan_repository import QuoteScanRepository
from app.database.review_row_repository import ReviewRowRepository
from app.modules.quote_processing.schemas import (
    ExceptionRecordData,
    GetReviewRowsData,
    MoveQuoteFileRequest,
    ProcessingReviewRows,
    MoveQuoteFileResponseData,
    RecordExceptionRequest,
    RecordReviewRowsData,
    RecordReviewRowsRequest,
    ReviewRowDetail,
)

logger = logging.getLogger(__name__)


class QuoteProcessingResultService:
    def __init__(
        self, processing_repository: QuoteProcessingRepository | None = None,
        scan_repository: QuoteScanRepository | None = None,
        audit_log_repository: ApiAuditLogRepository | None = None,
        review_row_repository: ReviewRowRepository | None = None,
        lock_repository: FileLockRepository | None = None,
    ) -> None:
        self.processing_repository = processing_repository or QuoteProcessingRepository()
        self.scan_repository = scan_repository or QuoteScanRepository()
        self.audit_log_repository = audit_log_repository or ApiAuditLogRepository()
        self.review_row_repository = review_row_repository or ReviewRowRepository()
        self.lock_repository = lock_repository or FileLockRepository()

    def record_exception(self, req: RecordExceptionRequest) -> ExceptionRecordData:
        created_at = datetime.now(timezone.utc)
        exception_id = self.processing_repository.record_exception(
            processing_id=req.processing_id,
            agent_name=req.agent_name,
            tool_name=req.tool_name,
            exception_code=req.exception_code,
            exception_message=req.exception_message,
            line_item_id=req.line_item_id,
            retry_attempt=req.retry_attempt,
            max_retry_count=req.max_retry_count,
            is_retryable=req.is_retryable,
            resolved=req.resolved,
            resolved_by=req.resolved_by,
            resolved_time=req.resolved_time,
        )
        return ExceptionRecordData(
            exception_id=exception_id,
            processing_id=req.processing_id,
            line_item_id=req.line_item_id,
            agent_name=req.agent_name,
            tool_name=req.tool_name,
            exception_code=req.exception_code,
            exception_message=req.exception_message,
            retry_attempt=req.retry_attempt,
            max_retry_count=req.max_retry_count,
            is_retryable=req.is_retryable,
            resolved=req.resolved,
            resolved_by=req.resolved_by,
            resolved_time=req.resolved_time,
            created_at=created_at,
        )

    def move_quote_file(self, req: MoveQuoteFileRequest) -> MoveQuoteFileResponseData:
        ensure_folder_access(req.from_folder)
        ensure_folder_access(req.to_folder)
        source_folder = Path(req.from_folder).expanduser().resolve()
        source_path = source_folder / req.filename
        if not source_path.exists() or not source_path.is_file():
            # A missing source file is a caller error (wrong filename/folder), not a
            # business exception worth recording - matches the existing 404 contract.
            raise BusinessException(
                message="Quote file not found in the given from_folder",
                code="QUOTE_FILE_NOT_FOUND",
                status_code=404,
                details={"filename": req.filename, "from_folder": str(source_folder)},
            )

        destination_dir = Path(req.to_folder).expanduser().resolve()
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination_path = destination_dir / source_path.name

        started_at = datetime.now(timezone.utc)
        try:
            shutil.move(str(source_path), str(destination_path))
        except OSError as exc:
            duration_ms = int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000)
            self._log_move_call("FAILED", duration_ms, req, str(exc))
            return MoveQuoteFileResponseData(
                filename=source_path.name,
                outcome=req.outcome,
                source_path=str(source_path),
                destination_path=str(destination_path),
                moved=False,
            )

        duration_ms = int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000)
        self._log_move_call("SUCCESS", duration_ms, req, None)
        try:
            self.scan_repository.mark_file_moved(req.filename)
        except Exception:
            logger.exception("Failed to mark quote_scan_files.file_status=MOVED for %s", req.filename)
        try:
            self.lock_repository.release(source_path)
        except Exception:
            logger.exception("Failed to release the file lock for %s", source_path)

        return MoveQuoteFileResponseData(
            filename=source_path.name,
            outcome=req.outcome,
            source_path=str(source_path),
            destination_path=str(destination_path),
            moved=True,
        )

    def _log_move_call(self, status: str, duration_ms: int, req: MoveQuoteFileRequest, error: str | None) -> None:
        try:
            self.audit_log_repository.log_call(
                endpoint="/quote-processing/move-quote-file", http_method="POST", status=status,
                duration_ms=duration_ms,
                request_payload=req.model_dump(mode="json"),
                response_payload={"error": error} if error else None,
            )
        except Exception:
            logger.exception("Failed to record api_audit_logs entry for move-quote-file (%s)", req.filename)


# Singleton instance, mirroring the other services in this codebase

    def record_review_rows(self, req: RecordReviewRowsRequest) -> RecordReviewRowsData:
        """Store the rows one review agent returned for one line. Replaces that area's previous rows."""
        line_context = {
            "line_number": req.line_number,
            "evco_part_number": req.evco_part_number,
            "mold_number": req.mold_number,
            "manufacturing_bom_number": req.manufacturing_bom_number,
            "customer_number": req.customer_number,
            "customer_name": req.customer_name,
        }
        rows = [row.model_dump(mode="json") for row in req.rows]
        review_row_ids, replaced = self.review_row_repository.replace_rows(
            processing_id=req.processing_id,
            line_item_id=req.line_item_id,
            review_area=req.review_area.value,
            quote_number=req.quote_number,
            line_context=line_context,
            rows=rows,
        )
        return RecordReviewRowsData(
            rows_stored=len(review_row_ids),
            rows_replaced=replaced,
            review_row_ids=review_row_ids,
        )


    def get_review_rows(self, processing_ids: List[UUID]) -> GetReviewRowsData:
        """Stored review rows for each requested processing_id, in the order requested.
        A processing_id with no rows is still returned, with an empty rows list."""
        unique_ids = list(dict.fromkeys(processing_ids))
        grouped: dict[UUID, list[ReviewRowDetail]] = {pid: [] for pid in unique_ids}
        for record in self.review_row_repository.get_rows_for_processings(unique_ids):
            record = dict(record)
            record["check"] = record.pop("check_name")
            grouped.setdefault(record.pop("processing_id"), []).append(ReviewRowDetail(**record))
        processings = [
            ProcessingReviewRows(processing_id=pid, row_count=len(rows), rows=rows)
            for pid, rows in grouped.items()
        ]
        return GetReviewRowsData(processings=processings, total_rows=sum(p.row_count for p in processings))


quote_processing_result_service = QuoteProcessingResultService()
