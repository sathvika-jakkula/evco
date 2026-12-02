from datetime import datetime
from uuid import UUID

from typing import Optional

from pydantic import BaseModel, Field


class ScanRequest(BaseModel):
    folder_path: str = Field(..., min_length=1, description="Absolute or relative incoming-folder path")
    recursive: bool = Field(default=False, description="Include subfolders in the scan")
    wxo_username: Optional[str] = Field(
        default=None, max_length=200,
        description="watsonx Orchestrate user who started this run. Stored on the scan and shown as "
                    "'Initiated By' in the report.",
    )
    file_names: Optional[list[str]] = Field(
        default=None,
        description="Optional PDF file names (or paths relative to the folder). When given, only those files are returned.",
    )


class LockedFile(BaseModel):
    file_name: str = Field(..., description="PDF another user is already processing")
    locked_by: str = Field(..., description="wxo_username that holds the lock")
    locked_at: Optional[datetime] = None
    lock_expires_at: Optional[datetime] = Field(None, description="When the lock is released if the file is not moved")


class ScanResponseData(BaseModel):
    scan_id: UUID = Field(..., description="Unique scan event identifier")
    scan_timestamp: datetime = Field(..., description="UTC time at which the scan was executed")
    files_detected: list[str] = Field(default_factory=list, description="PDFs claimed by this scan")
    file_count: int = Field(..., ge=0, description="Number of PDFs claimed by this scan")
    locked_files: list[LockedFile] = Field(
        default_factory=list, description="PDFs skipped because another user is processing them")
