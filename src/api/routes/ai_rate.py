"""
AI 全局限速 / 平台预设 / 多模型列表路由（fork 新增）。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.services import ai_rate_store as store
from src.services.model_list_fetcher import ModelListFetchError, fetch_model_list

router = APIRouter(prefix="/api/ai-rate", tags=["ai-rate"])


class PresetPayload(BaseModel):
    name: str
    rpm: int = 0
    tpm: int = 0
    concurrency: int = Field(default=1, ge=1)
    max_images: int = Field(default=10, ge=1)
    retry_base_delay: float = Field(default=5.0, ge=0)
    daily_limit: int = 0


class SettingsPayload(BaseModel):
    rpm: Optional[int] = None
    tpm: Optional[int] = None
    concurrency: Optional[int] = Field(default=None, ge=1)
    max_images: Optional[int] = Field(default=None, ge=1)
    retry_base_delay: Optional[float] = Field(default=None, ge=0)
    daily_limit: Optional[int] = None
    queue_timeout_seconds: Optional[float] = Field(default=None, gt=0)
    fallback_to_env: Optional[bool] = None


class ModelPayload(BaseModel):
    name: str
    base_url: str = ""
    api_key: str = ""
    model: str
    preset_id: Optional[int] = None
    enabled: bool = True


class ModelUpdatePayload(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None
    preset_id: Optional[int] = None
    enabled: Optional[bool] = None


class ReorderPayload(BaseModel):
    ordered_ids: list[int]


class FetchModelsPayload(BaseModel):
    base_url: str
    api_key: str = ""


# ---------- 生效参数 ----------

@router.get("/settings")
async def get_rate_settings():
    settings = store.get_settings()
    settings["today_count"] = store.daily_count("env-default")
    return settings


@router.put("/settings")
async def put_rate_settings(payload: SettingsPayload):
    data = payload.model_dump(exclude_none=True)
    return store.update_settings(data)


# ---------- 平台预设 ----------

@router.get("/presets")
async def get_presets():
    return {"presets": store.list_presets()}


@router.post("/presets")
async def post_preset(payload: PresetPayload):
    try:
        return store.create_preset(payload.model_dump())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"创建预设失败: {exc}")


@router.put("/presets/{preset_id}")
async def put_preset(preset_id: int, payload: PresetPayload):
    preset = store.update_preset(preset_id, payload.model_dump())
    if preset is None:
        raise HTTPException(status_code=404, detail="预设不存在")
    return preset


@router.delete("/presets/{preset_id}")
async def delete_preset(preset_id: int):
    if not store.delete_preset(preset_id):
        raise HTTPException(status_code=400, detail="内置预设不可删除或预设不存在")
    return {"message": "预设已删除"}


@router.post("/presets/reset-builtins")
async def reset_builtins():
    return {"presets": store.reset_builtin_presets()}


@router.post("/apply/{preset_id}")
async def apply_preset(preset_id: int):
    settings = store.apply_preset(preset_id)
    if settings is None:
        raise HTTPException(status_code=404, detail="预设不存在")
    return settings


# ---------- 多模型列表 ----------

@router.get("/models")
async def get_models():
    models = store.list_models(include_key=False)
    for model in models:
        model["today_count"] = store.daily_count(f"model:{model['id']}")
    return {"models": models}


@router.post("/models")
async def post_model(payload: ModelPayload):
    return _mask(store.create_model(payload.model_dump()))


@router.put("/models/{model_id}")
async def put_model(model_id: int, payload: ModelUpdatePayload):
    data = payload.model_dump(exclude_unset=True)
    # api_key 传空字符串表示不修改，避免前端掩码回写清空
    if data.get("api_key") == "":
        data.pop("api_key")
    model = store.update_model(model_id, data)
    if model is None:
        raise HTTPException(status_code=404, detail="模型不存在")
    return _mask(model)


@router.delete("/models/{model_id}")
async def delete_model(model_id: int):
    if not store.delete_model(model_id):
        raise HTTPException(status_code=404, detail="模型不存在")
    return {"message": "模型已删除"}


@router.post("/models/reorder")
async def reorder_models(payload: ReorderPayload):
    models = store.reorder_models(payload.ordered_ids)
    return {"models": [_mask(m) for m in models]}


@router.post("/fetch-models")
async def fetch_models(payload: FetchModelsPayload):
    """后端代理请求服务商 /models，返回模型 ID 列表供下拉选择。"""
    try:
        model_ids = await fetch_model_list(payload.base_url, payload.api_key)
    except ModelListFetchError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"models": model_ids}


def _mask(model: dict) -> dict:
    model = dict(model)
    model["api_key_set"] = bool(model.pop("api_key", ""))
    return model
