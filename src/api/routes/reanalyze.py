"""
失败商品重新分析路由（fork 新增，挂在 /api/results 前缀下）。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from src.services.result_file_service import validate_result_filename

router = APIRouter(prefix="/api/results", tags=["reanalyze"])


class ItemStatusUpdatePayload(BaseModel):
    status: str
    note: str = ""


@router.get("/{filename}/failed-count")
async def get_failed_count(filename: str):
    from src.services.reanalyze_service import failed_count

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"filename": filename, "failed_count": failed_count(filename)}


@router.post("/{filename}/reanalyze")
async def post_reanalyze(
    filename: str,
    limit: int = Query(200, ge=1, le=500),
    background: bool = Query(True),
):
    from src.services.reanalyze_service import (
        reanalyze_failed,
        start_reanalyze_background,
    )

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if background:
        return await start_reanalyze_background(filename, limit=limit)
    return await reanalyze_failed(filename, limit=limit)


@router.get("/{filename}/reanalyze/status")
async def get_reanalyze_job_status(filename: str):
    from src.services.reanalyze_service import get_reanalyze_status

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return get_reanalyze_status(filename)


@router.post("/{filename}/reanalyze/stop")
async def post_stop_reanalyze(filename: str):
    from src.services.reanalyze_service import stop_reanalyze_background

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return stop_reanalyze_background(filename)


@router.post("/{filename}/items/{item_id}/reanalyze")
async def post_reanalyze_single_item(filename: str, item_id: str):
    from src.services.reanalyze_service import reanalyze_single_item

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        return await reanalyze_single_item(filename, item_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"单条重分析失败: {exc}")


@router.delete("/{filename}/items/{item_id}")
async def delete_single_item(filename: str, item_id: str):
    from src.services.db_maintenance_service import delete_single_result_item

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not delete_single_result_item(filename, item_id):
        raise HTTPException(status_code=404, detail="未找到该商品记录")
    return {"message": "商品记录已删除", "item_id": item_id}


@router.post("/{filename}/items/{item_id}/check-status")
async def post_check_item_live_status(filename: str, item_id: str):
    """按需向闲鱼发起单条商品实时在售/已售状态检查。"""
    from src.services.item_status_service import check_item_live_status

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        return await check_item_live_status(filename, item_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/{filename}/items/{item_id}/status")
async def patch_item_status(filename: str, item_id: str, payload: ItemStatusUpdatePayload):
    """手动标记单条商品状态（如已售出 / 在售中）。"""
    from src.services.item_status_service import update_single_item_status

    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        return update_single_item_status(
            filename,
            item_id,
            payload.status,
            note=payload.note or f"手动标记：{payload.status}",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
