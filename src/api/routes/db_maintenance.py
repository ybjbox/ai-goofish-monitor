"""
数据库空间体检、一键压缩与安全预览清理路由（fork 新增，挂在 /api/db 前缀）。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.services.db_maintenance_service import (
    compact_database,
    delete_result_items_by_ids,
    get_db_stats,
    preview_cleanup_by_age,
)

router = APIRouter(prefix="/api/db", tags=["db-maintenance"])


class AgePreviewPayload(BaseModel):
    days: int = Field(default=30, ge=1, le=3650)
    include_recommended: bool = False
    filename: Optional[str] = None
    limit: int = Field(default=500, ge=1, le=1000)


class DeleteIdsPayload(BaseModel):
    row_ids: list[int]
    compact_after: bool = False


@router.get("/stats")
async def api_get_db_stats():
    return get_db_stats()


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
