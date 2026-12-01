from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class CustomReportQueryRequest(BaseModel):
	project_id: UUID
	spec: Dict[str, Any] = Field(..., description="CustomReportSpec JSON; validated against the governed catalog")
	job_ids: Optional[List[UUID]] = Field(default=None, description="Optional DetectionJob IDs filter")
	date_from: Optional[datetime] = None
	date_to: Optional[datetime] = None
	label_source: Literal["VERIFIED_ONLY", "VERIFIED_WITH_DATASET_FALLBACK"] = "VERIFIED_WITH_DATASET_FALLBACK"


class CustomReportSaveRequest(BaseModel):
	project_id: UUID
	name: str = Field(..., min_length=1, max_length=255)
	description: Optional[str] = Field(default="", max_length=2000)
	spec: Dict[str, Any]


class CustomReportResponse(BaseModel):
	custom_report_id: UUID
	project_id: UUID
	owner_id: UUID
	name: str
	description: str = ""
	spec: Dict[str, Any]
	spec_version: int
	created_at: datetime
	updated_at: datetime
