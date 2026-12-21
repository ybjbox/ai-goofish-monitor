"""
失败商品重新分析路由（fork 新增，挂在 /api/results 前缀下）。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from src.services.result_file_service import validate_result_filename

router = APIRouter(prefix="/api/results", tags=["reanalyze"])


@router.get("/{filename}/failed-count")
async def get_failed_count(filename: str):
    from src.services.reanalyze_service import failed_count

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"filename": filename, "failed_count": failed_count(filename)}


@router.post("/{filename}/reanalyze")
async def post_reanalyze(filename: str, limit: int = Query(20, ge=1, le=200)):
    from src.services.reanalyze_service import reanalyze_failed

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return await reanalyze_failed(filename, limit=limit)
