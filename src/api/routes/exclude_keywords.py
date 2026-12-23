"""
任务前置排除词与 AI 自动推荐路由（fork 新增，挂在 /api/results 前缀下）。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from src.services.exclude_keywords_service import (
    get_task_exclude_rule,
    resolve_task_name_for_result_file,
    save_task_exclude_rule,
    suggest_exclude_keywords,
)
from src.services.result_file_service import validate_result_filename

router = APIRouter(prefix="/api/results", tags=["exclude-keywords"])


class ExcludeKeywordsPayload(BaseModel):
    keywords: list[str]
    enabled: bool = True


@router.get("/{filename}/exclude-keywords")
async def get_exclude_keywords(filename: str):
    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    task_name = resolve_task_name_for_result_file(filename)
    rule = get_task_exclude_rule(task_name)
    return {"filename": filename, **rule}


@router.put("/{filename}/exclude-keywords")
async def put_exclude_keywords(filename: str, payload: ExcludeKeywordsPayload):
    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    task_name = resolve_task_name_for_result_file(filename)
    rule = save_task_exclude_rule(task_name, payload.keywords, enabled=payload.enabled)
    return {"filename": filename, **rule}


@router.post("/{filename}/exclude-keywords/suggest")
async def post_suggest_exclude_keywords(
    filename: str,
    max_items: int = Query(150, ge=10, le=300),
):
    try:
        validate_result_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        return await suggest_exclude_keywords(filename, max_items=max_items)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
