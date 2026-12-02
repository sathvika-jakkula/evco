from fastapi import APIRouter, Depends, status

from app.core.security import validate_access_token
from app.core.schemas import StandardResponse, success_response
from app.modules.monitoring.schemas import ScanRequest, ScanResponseData
from app.modules.monitoring.service import MonitoringService

router = APIRouter(prefix="/monitoring", dependencies=[Depends(validate_access_token)])
service = MonitoringService()


def scan_message(locked_files: list[dict]) -> str:
    """'Scan executed successfully. Skipped 1 file(s) locked by another user: A.pdf (locked by alice).'"""
    if not locked_files:
        return "Scan executed successfully"
    skipped = ", ".join(f"{lock['file_name']} (locked by {lock['locked_by']})" for lock in locked_files)
    return f"Scan executed successfully. Skipped {len(locked_files)} file(s) locked by another user: {skipped}"


@router.post(
    "/scan",
    response_model=StandardResponse[ScanResponseData],
    status_code=status.HTTP_200_OK,
    summary="T1 Scan and Claim Quote Files",
    description="Scans an incoming folder, locks the PDF quotes it returns for this user, and lists files "
                "another user is already processing in locked_files.",
)
def scan_quote_files(payload: ScanRequest):
    scan_id, scan_timestamp, files_detected, locked_files = service.scan_and_claim(
        folder_path=payload.folder_path,
        recursive=payload.recursive,
        file_names=payload.file_names,
        wxo_username=payload.wxo_username,
    )
    data = ScanResponseData(
        scan_id=scan_id,
        scan_timestamp=scan_timestamp,
        files_detected=files_detected,
        file_count=len(files_detected),
        locked_files=locked_files,
    )
    return success_response(
        data=data,
        message=scan_message(locked_files),
        status_code=status.HTTP_200_OK,
    )
