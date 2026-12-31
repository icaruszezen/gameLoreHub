"""Pydantic schemas for per-game asynchronous jobs, batch VLM tagging, and vector reindexing."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.entities import UUID_LOWER_RE

MAX_JOB_ASSET_IDS = 500


def _normalize_job_asset_ids(values: list[str]) -> list[str]:
    if not values:
        raise ValueError("assetIds 不能为空")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in values:
        cleaned = item.strip()
        if not UUID_LOWER_RE.fullmatch(cleaned):
            raise ValueError(f"assetIds 包含非法的 UUID：{item}")
        if cleaned in seen:
            continue
        seen.add(cleaned)
        normalized.append(cleaned)
    if not normalized:
        raise ValueError("assetIds 不能为空")
    if len(normalized) > MAX_JOB_ASSET_IDS:
        raise ValueError(f"单次任务最多支持 {MAX_JOB_ASSET_IDS} 张素材")
    return normalized

JobType = Literal["doc_ingest", "vlm_batch", "rebuild_vectors"]
JobStatus = Literal["queued", "running", "done", "error", "cancelled"]

JOB_TYPES: tuple[JobType, ...] = ("doc_ingest", "vlm_batch", "rebuild_vectors")
JOB_STATUSES: tuple[JobStatus, ...] = ("queued", "running", "done", "error", "cancelled")


class JobItemErrorResponse(BaseModel):
    """Structured per-item error entry recorded inside a job's error_log."""

    assetId: str | None = None
    documentId: str | None = None
    label: str = ""
    error: str


class JobResponse(BaseModel):
    """Single background job snapshot persisted in a game's knowledge.db jobs table."""

    id: str
    type: JobType
    status: JobStatus
    total: int
    done: int
    failed: int
    processed: int
    progress: int
    message: str
    errorLog: str
    errors: list[JobItemErrorResponse] = Field(default_factory=list)
    failedAssetIds: list[str] = Field(default_factory=list)
    failedDocumentIds: list[str] = Field(default_factory=list)
    createdAt: str
    updatedAt: str


class JobListResponse(BaseModel):
    """Response wrapper for GET /api/v1/games/{gameId}/jobs."""

    items: list[JobResponse]
    total: int
    activeCount: int


class VlmBatchRequest(BaseModel):
    """Request body for POST /api/v1/games/{gameId}/assets/vlm-batch."""

    model_config = ConfigDict(extra="forbid")

    assetIds: list[str] | None = None
    force: bool = False
    overwriteManual: bool = False
    onlyFailed: bool = False

    @field_validator("assetIds")
    @classmethod
    def _validate_asset_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _normalize_job_asset_ids(value)

    @model_validator(mode="after")
    def _require_target_selection(self) -> VlmBatchRequest:
        if not self.assetIds and not self.onlyFailed:
            raise ValueError("必须指定 assetIds，或将 onlyFailed 设为 true 以重试失败项")
        return self


class VlmBatchResponse(BaseModel):
    """Response for POST /api/v1/games/{gameId}/assets/vlm-batch."""

    jobId: str | None = None
    job: JobResponse | None = None
    queuedCount: int = 0
    queuedAssetIds: list[str] = Field(default_factory=list)
    skippedDoneCount: int = 0
    skippedProtectedCount: int = 0
    skippedInProgressCount: int = 0
    missingAssetIds: list[str] = Field(default_factory=list)
    message: str


class ReindexResponse(BaseModel):
    """Response for POST /api/v1/games/{gameId}/reindex."""

    jobId: str
    job: JobResponse
