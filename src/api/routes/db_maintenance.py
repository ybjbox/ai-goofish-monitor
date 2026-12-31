"""
数据库空间体检、一键压缩与安全预览清理路由（fork 新增，挂在 /api/db 前缀）。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.services.db_maintenance_service import (
    cleanup_old_price_snapshots,
    compact_database,
    delete_result_items_by_ids,
    get_db_stats,
    preview_cleanup_by_age,
    trim_oversized_task_logs,
)
from src.services.storage_maintenance_worker import storage_maintenance_worker

router = APIRouter(prefix="/api/db", tags=["db-maintenance"])


class AgePreviewPayload(BaseModel):
    days: int = Field(default=30, ge=1, le=3650)
    include_recommended: bool = False
    filename: Optional[str] = None
    limit: int = Field(default=500, ge=1, le=1000)


class DeleteIdsPayload(BaseModel):
    row_ids: list[int]
    compact_after: bool = False


class SnapshotCleanupPayload(BaseModel):
    days: int = Field(default=14, ge=1, le=365)
    compact_after: bool = True


class TrimLogsPayload(BaseModel):
    max_mb: float = Field(default=5.0, ge=1.0, le=50.0)
    keep_mb: float = Field(default=2.0, ge=0.5, le=25.0)


@router.get("/stats")
async def api_get_db_stats():
    stats = get_db_stats()
    stats["maintenance_status"] = storage_maintenance_worker.get_status()
    return stats


@router.post("/compact")
async def api_compact_db():
    try:
        return compact_database()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"压缩数据库失败: {exc}")


@router.post("/cleanup/preview-by-age")
async def api_preview_cleanup_by_age(payload: AgePreviewPayload):
    return preview_cleanup_by_age(
        days=payload.days,
        include_recommended=payload.include_recommended,
        filename=payload.filename,
        limit=payload.limit,
    )


@router.post("/cleanup/delete-ids")
async def api_delete_by_ids(payload: DeleteIdsPayload):
    try:
        return delete_result_items_by_ids(
            payload.row_ids,
            compact_after=payload.compact_after,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"清理记录失败: {exc}")


@router.post("/cleanup/snapshots")
async def api_cleanup_snapshots(payload: SnapshotCleanupPayload):
    try:
        res = cleanup_old_price_snapshots(
            keep_days=payload.days,
            compact_after=payload.compact_after,
        )
        res["stats"]["maintenance_status"] = storage_maintenance_worker.get_status()
        return res
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"清理旧价格快照失败: {exc}")


@router.post("/cleanup/trim-logs")
async def api_trim_logs(payload: TrimLogsPayload):
    try:
        res = trim_oversized_task_logs(
            max_mb=payload.max_mb,
            keep_mb=payload.keep_mb,
        )
        stats = get_db_stats()
        stats["maintenance_status"] = storage_maintenance_worker.get_status()
        res["stats"] = stats
        return res
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"日志瘦身失败: {exc}")
