"""Per-game asynchronous jobs and vector reindex REST endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.schemas.jobs import (
    JobListResponse,
    JobResponse,
    JobStatus,
    JobType,
    ReindexResponse,
)
from app.workers.job_manager import JobManager

router = APIRouter(prefix="/api/v1/games/{game_id}", tags=["jobs"])


def _get_job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


@router.get(
    "/jobs",
    response_model=JobListResponse,
    summary="查询单游戏异步任务列表（VLM 打标 / 向量重建 / 文档入库）",
)
async def list_jobs(
    game_id: str,
    request: Request,
    job_type: Annotated[JobType | None, Query(alias="type")] = None,
    status: Annotated[JobStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> JobListResponse:
    """List recent background jobs persisted in the game's isolated knowledge.db."""
    return await _get_job_manager(request).list_jobs(
        game_id,
        job_type=job_type,
        status=status,
        limit=limit,
    )


@router.get(
    "/jobs/{job_id}",
    response_model=JobResponse,
    summary="查询单个异步任务实时进度与失败明细",
)
async def get_job(
    game_id: str,
    job_id: str,
    request: Request,
) -> JobResponse:
    """Fetch status, counters, and structured errors for a single background job."""
    return await _get_job_manager(request).get_job(game_id, job_id)


@router.post(
    "/jobs/{job_id}/cancel",
    response_model=JobResponse,
    summary="取消正在排队或执行中的异步任务",
)
async def cancel_job(
    game_id: str,
    job_id: str,
    request: Request,
) -> JobResponse:
    """Cancel an active background job cleanly without leaving assets stuck in queued/running."""
    return await _get_job_manager(request).cancel_job(game_id, job_id)


@router.post(
    "/reindex",
    response_model=ReindexResponse,
    summary="按当前全局 Embedding 配置重建单游戏向量索引（后台异步执行）",
)
async def reindex_game_vectors(
    game_id: str,
    request: Request,
) -> ReindexResponse:
    """Trigger a rebuild_vectors background job for the specified game."""
    return await _get_job_manager(request).enqueue_rebuild_vectors(game_id)
