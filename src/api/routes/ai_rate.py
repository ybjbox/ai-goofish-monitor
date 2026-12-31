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
    slim_ai_payload: Optional[bool] = None
    task_queue_enabled: Optional[bool] = None
    max_concurrent_tasks: Optional[int] = Field(default=None, ge=1)
    task_cooldown_min_seconds: Optional[int] = Field(default=None, ge=0)
    task_cooldown_max_seconds: Optional[int] = Field(default=None, ge=0)
    cron_jitter_seconds: Optional[int] = Field(default=None, ge=0)
    max_items_per_run: Optional[int] = Field(default=None, ge=0)
    price_drop_reeval_enabled: Optional[bool] = None
    price_drop_min_amount: Optional[float] = Field(default=None, ge=0)
    price_drop_min_percent: Optional[float] = Field(default=None, ge=0)
    auto_reanalyze_enabled: Optional[bool] = None
    auto_reanalyze_interval_minutes: Optional[int] = Field(default=None, ge=5, le=1440)
    auto_reanalyze_max_retries: Optional[int] = Field(default=None, ge=1, le=20)
    auto_reanalyze_batch_limit: Optional[int] = Field(default=None, ge=1, le=200)
    snapshot_auto_cleanup_enabled: Optional[bool] = None
    snapshot_retention_days: Optional[int] = Field(default=None, ge=1, le=365)
    log_auto_trim_enabled: Optional[bool] = None
    log_max_size_mb: Optional[int] = Field(default=None, ge=1, le=50)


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
    model_id: Optional[int] = None
    use_env_key: bool = False


class TestModelPayload(BaseModel):
    model_id: Optional[int] = None
    base_url: str = ""
    api_key: str = ""
    model: str = ""


# ---------- 生效参数 ----------

@router.get("/settings")
async def get_rate_settings():
    from src.services.auto_reanalyze_service import auto_reanalyze_worker

    settings = store.get_settings()
    settings["today_count"] = store.daily_count("env-default")
    settings["auto_reanalyze_status"] = auto_reanalyze_worker.get_status()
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
        raise HTTPException(status_code=404, detail="预设不存在")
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
    api_key = payload.api_key
    if not api_key and payload.model_id:
        saved = store.get_model(payload.model_id, include_key=True)
        if saved:
            api_key = saved.get("api_key", "")
    if not api_key and payload.use_env_key:
        from src.infrastructure.config.env_manager import env_manager
        api_key = env_manager.get_value("OPENAI_API_KEY", "") or ""
    try:
        model_ids = await fetch_model_list(payload.base_url, api_key)
    except ModelListFetchError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"models": model_ids}


@router.post("/models/test")
async def test_model_connection(payload: TestModelPayload):
    """测试多模型列表中单个模型（已保存或编辑中）的连接是否可用。"""
    import httpx
    from openai import AsyncOpenAI
    from src.infrastructure.external.ai_client import _sanitize_no_proxy_env
    from src.services.ai_rate_executor import resolve_proxy_for_url
    from src.services.ai_request_compat import (
        CHAT_COMPLETIONS_API_MODE,
        RESPONSES_API_MODE,
        build_ai_request_params,
        create_ai_response_async,
        is_chat_completions_api_unsupported_error,
    )
    from src.services.ai_response_parser import extract_ai_response_content

    base_url = (payload.base_url or "").strip()
    api_key = payload.api_key or ""
    model_name = (payload.model or "").strip()

    if payload.model_id:
        saved = store.get_model(payload.model_id, include_key=True)
        if saved is None:
            raise HTTPException(status_code=404, detail="模型不存在")
        base_url = base_url or saved.get("base_url", "")
        api_key = api_key or saved.get("api_key", "")
        model_name = model_name or saved.get("model", "")

    if not base_url or not model_name:
        raise HTTPException(status_code=400, detail="请填写 Base URL 和模型 ID")

    try:
        _sanitize_no_proxy_env()
        client_params = {
            "api_key": api_key or "not-needed",
            "base_url": base_url,
            "timeout": 30.0,
        }
        proxy_url = resolve_proxy_for_url(base_url)
        if proxy_url:
            client_params["http_client"] = httpx.AsyncClient(proxy=proxy_url)

        client = AsyncOpenAI(**client_params)
        messages = [{"role": "user", "content": "Hello, this is a test message. Please reply with 'OK'."}]
        api_mode = CHAT_COMPLETIONS_API_MODE
        try:
            response = await create_ai_response_async(
                client,
                api_mode,
                build_ai_request_params(
                    api_mode,
                    model=model_name,
                    messages=messages,
                    max_output_tokens=16,
                ),
            )
        except Exception as exc:
            if not is_chat_completions_api_unsupported_error(exc):
                raise
            api_mode = RESPONSES_API_MODE
            response = await create_ai_response_async(
                client,
                api_mode,
                build_ai_request_params(
                    api_mode,
                    model=model_name,
                    messages=messages,
                    max_output_tokens=16,
                ),
            )
        return {
            "success": True,
            "message": f"模型 {model_name} 连接测试成功！",
            "response": extract_ai_response_content(response),
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"模型连接测试失败: {exc}")


def _mask(model: dict) -> dict:
    model = dict(model)
    model["api_key_set"] = bool(model.pop("api_key", ""))
    return model
