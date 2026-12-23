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
