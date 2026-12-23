"""
AI 多模型调度 + 全局限速 + 指数退避执行器（fork 独立模块）。

把原本塞在 src/ai_handler.py 中的 150+ 行调用逻辑完全抽离到这里，
让上游 src/ai_handler.py 仅保留极简入口，大幅降低日后同步上游时的合并冲突。
"""
from __future__ import annotations

import asyncio
import copy
import ipaddress
import json
import os
import traceback
from collections import OrderedDict
from urllib.parse import urlparse

import httpx

ANALYSIS_MAX_OUTPUT_TOKENS = 8192
_SLIM_ITEM_DROP_KEYS = {
    "商品图片列表",
    "商品主图链接",
    "商品链接",
    "imageUrls",
    "picUrl",
}
_SLIM_SELLER_DROP_KEYS = {
    "头像",
    "卖家头像",
    "avatar",
    "headImg",
    "bgImg",
    "商品链接",
    "商品主图链接",
    "商品图片列表",
    "图片",
    "图片列表",
    "picUrl",
    "imageUrl",
    "imageUrls",
    "itemId",
    "商品ID",
    "commentId",
    "评价ID",
    "userId",
}


def _strip_keys_recursive(obj, drop_keys: set[str]):
    if isinstance(obj, dict):
        return {
            k: _strip_keys_recursive(v, drop_keys)
            for k, v in obj.items()
            if k not in drop_keys
        }
    if isinstance(obj, list):
        return [_strip_keys_recursive(item, drop_keys) for item in obj]
    return obj


def slim_product_payload(product_data: dict) -> str:
    """
    AI 请求数据瘦身（可开关）：
    去掉卖家头像/评价图 URL/历史商品链接/图片 URL 列表与多余空白缩进，
    100% 保留商品标题、描述、价格、卖家文字信息与评价正文。
    """
    cloned = copy.deepcopy(product_data) if isinstance(product_data, dict) else {}
    if isinstance(cloned.get("商品信息"), dict):
        cloned["商品信息"] = {
            k: v for k, v in cloned["商品信息"].items() if k not in _SLIM_ITEM_DROP_KEYS
        }
    for key in ("卖家信息", "卖家评价", "卖家在售商品"):
        if key in cloned:
            cloned[key] = _strip_keys_recursive(cloned[key], _SLIM_SELLER_DROP_KEYS)
    return json.dumps(cloned, ensure_ascii=False, separators=(",", ":"))

from src.infrastructure.external.ai_client import _sanitize_no_proxy_env
from src.services import ai_rate_store as store
from src.services.ai_model_router import (
    ENV_MODEL_KEY,
    ModelCandidate,
    has_configured_models,
    list_candidates,
    mark_cooldown,
    should_switch_model,
)
from src.services.ai_rate_limiter import (
    compute_backoff_delay,
    estimate_input_tokens,
    extract_retry_after,
    get_rate_limiter,
)
from src.ai_message_builder import (
    build_analysis_text_prompt,
    build_user_message_content,
)
from src.services.ai_response_parser import (
    EmptyAIResponseError,
    extract_ai_response_content,
    parse_ai_response_json,
)
from src.services.ai_request_compat import (
    CHAT_COMPLETIONS_API_MODE,
    RESPONSES_API_MODE,
    build_ai_request_params,
    create_ai_response_async,
    is_chat_completions_api_unsupported_error,
    is_json_output_unsupported_error,
    is_responses_api_unsupported_error,
    is_temperature_unsupported_error,
    remove_temperature_param,
)

_CLIENT_CACHE: OrderedDict = OrderedDict()
_CLIENT_CACHE_MAX_SIZE = 32


def is_private_or_local_url(url: str) -> bool:
    """判断 URL 是否指向局域网/回环地址（内网网关不走外网 PROXY_URL）。"""
    host = (urlparse(url or "").hostname or "").lower()
    if not host:
        return False
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def resolve_proxy_for_url(url: str) -> str | None:
    """公网地址继承 PROXY_URL，内网/本地地址直连。"""
    proxy_url = (os.getenv("PROXY_URL") or "").strip()
    if not proxy_url or is_private_or_local_url(url):
        return None
    return proxy_url


def has_available_ai_candidate(default_client) -> bool:
    """检查是否存在可用的 AI 客户端（env 默认客户端或已启用的多模型）。"""
    return bool(default_client) or has_configured_models()


def get_client_for_candidate(candidate: ModelCandidate, default_client=None):
    """env 模型复用上游全局 client；多模型客户端按配置缓存并自动继承代理。"""
    if candidate.is_env_default:
        return default_client
    proxy_url = resolve_proxy_for_url(candidate.base_url)
    cache_key = (candidate.base_url, candidate.api_key, proxy_url or "")
    cached = _CLIENT_CACHE.get(cache_key)
    if cached is not None:
        _CLIENT_CACHE.move_to_end(cache_key)
        return cached

    from openai import AsyncOpenAI

    _sanitize_no_proxy_env()
    kwargs = {
        "api_key": candidate.api_key or "not-needed",
        "base_url": candidate.base_url or None,
    }
    if proxy_url:
        kwargs["http_client"] = httpx.AsyncClient(proxy=proxy_url)

    client_obj = AsyncOpenAI(**kwargs)
    _CLIENT_CACHE[cache_key] = client_obj
    while len(_CLIENT_CACHE) > _CLIENT_CACHE_MAX_SIZE:
        _CLIENT_CACHE.popitem(last=False)
    return client_obj


def build_execution_candidates(
    default_client,
    default_model: str | None,
    db_path: str | None = None,
) -> list[ModelCandidate]:
    """
    构建本次调用的有序候选模型列表：
    - 未配置多模型：走 .env 默认模型（与上游完全一致）。
    - 已配置多模型：按优先级使用未冷却的模型；若开启 fallback_to_env 且默认客户端可用，
      在队尾追加 .env 默认模型作为最终兜底。
    """
    configured = has_configured_models(db_path)
    env_candidate = (
        ModelCandidate(
            model_key=ENV_MODEL_KEY,
            name="env",
            base_url="",
            api_key="",
            model=default_model or "",
        )
        if default_client
        else None
    )
    if not configured:
        return [env_candidate] if env_candidate is not None else []

    candidates = list_candidates(db_path)
    settings = store.get_settings(db_path)
    if settings.get("fallback_to_env") and env_candidate is not None:
        candidates.append(env_candidate)
    return candidates


async def execute_ai_analysis(
    *,
    product_details_json: str,
    system_prompt: str,
    image_data_urls: list[str],
    default_client,
    default_model: str | None,
    enable_response_format: bool,
    ai_debug_mode: bool,
    safe_print,
    validate_response_fn,
    debug_summary_fn,
    client_factory=None,
    product_data: dict | None = None,
):
    """执行带限速、退避和多模型切换的 AI 商品分析。"""
    candidates = build_execution_candidates(default_client, default_model)
    if not candidates:
        if has_configured_models():
            raise RuntimeError("所有已配置AI模型均处于冷却中，且未开启 .env 默认模型回退。")
        safe_print("   [AI分析] 错误：AI客户端未初始化，跳过分析。")
        return None

    limiter = get_rate_limiter()
    global_settings = store.get_settings()
    effective_product_json = (
        slim_product_payload(product_data)
        if product_data is not None and global_settings.get("slim_ai_payload", True)
        else product_details_json
    )
    last_error: Exception | None = None

    for candidate_index, candidate in enumerate(candidates):
        settings = limiter.settings_for(candidate.preset_id)
        max_images = max(1, int(settings.get("max_images") or 10))
        candidate_images = image_data_urls[:max_images]
        if len(image_data_urls) > max_images:
            safe_print(
                f"   [AI分析] 图片 {len(image_data_urls)} 张超过上限 {max_images}，"
                f"截取前 {max_images} 张（模型 {candidate.name}）"
            )

        candidate_text = build_analysis_text_prompt(
            effective_product_json,
            system_prompt,
            include_images=bool(candidate_images),
        )
        messages = [
            {
                "role": "user",
                "content": build_user_message_content(candidate_text, candidate_images),
            }
        ]
        estimated_tokens = estimate_input_tokens(candidate_text, len(candidate_images))
        if client_factory is not None:
            candidate_client = client_factory(candidate)
        else:
            candidate_client = get_client_for_candidate(candidate, default_client)

        max_retries = 4
        api_mode = CHAT_COMPLETIONS_API_MODE
        use_response_format = enable_response_format
        use_temperature = True

        for attempt in range(max_retries):
            try:
                current_temperature = 0.1 if attempt == 0 else 0.05
                from src.config import get_ai_request_params

                request_params = build_ai_request_params(
                    api_mode,
                    model=candidate.model,
                    messages=messages,
                    temperature=current_temperature,
                    max_output_tokens=ANALYSIS_MAX_OUTPUT_TOKENS,
                    enable_json_output=use_response_format,
                )
                if not use_temperature:
                    request_params = remove_temperature_param(request_params)
                request_params = get_ai_request_params(**request_params)

                if ai_debug_mode:
                    safe_print(
                        f"\n--- [AI DEBUG] 模型 {candidate.name} 第{attempt + 1}次尝试 REQUEST ---"
                    )
                    safe_print(
                        json.dumps(
                            debug_summary_fn(api_mode, request_params),
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    safe_print("-----------------------------------\n")

                async with limiter.slot(
                    candidate.model_key,
                    preset_id=candidate.preset_id,
                    estimated_tokens=estimated_tokens,
                ):
                    response = await create_ai_response_async(
                        candidate_client,
                        api_mode,
                        request_params,
                    )
                ai_response_content = extract_ai_response_content(response)

                if ai_debug_mode:
                    safe_print(f"\n--- [AI DEBUG] 第{attempt + 1}次尝试 ---")
                    safe_print("--- RAW AI RESPONSE ---")
                    safe_print(ai_response_content)
                    safe_print("---------------------\n")

                try:
                    parsed_response = parse_ai_response_json(ai_response_content)
                    if validate_response_fn(parsed_response):
                        safe_print(
                            f"   [AI分析] 模型 {candidate.name} 第{attempt + 1}次尝试成功，响应格式验证通过"
                        )
                        return parsed_response
                    safe_print(f"   [AI分析] 第{attempt + 1}次尝试格式验证失败")
                    if attempt < max_retries - 1:
                        continue
                    raise ValueError("AI响应格式缺少必需字段或字段类型不正确。")
                except (json.JSONDecodeError, EmptyAIResponseError) as parse_error:
                    safe_print(
                        f"   [AI分析] 第{attempt + 1}次尝试响应解析失败: {parse_error}"
                    )
                    if attempt < max_retries - 1:
                        continue
                    raise parse_error

            except Exception as exc:
                last_error = exc
                if (
                    api_mode == CHAT_COMPLETIONS_API_MODE
                    and is_chat_completions_api_unsupported_error(exc)
                ):
                    api_mode = RESPONSES_API_MODE
                    safe_print(
                        "   [AI分析] 当前服务未实现 Chat Completions API，后续重试将自动回退到 Responses API。"
                    )
                elif (
                    api_mode == RESPONSES_API_MODE
                    and is_responses_api_unsupported_error(exc)
                ):
                    api_mode = CHAT_COMPLETIONS_API_MODE
                    safe_print(
                        "   [AI分析] 当前服务未实现 Responses API，后续重试将自动回退到 Chat Completions API。"
                    )
                if use_response_format and is_json_output_unsupported_error(exc):
                    use_response_format = False
                    safe_print(
                        "   [AI分析] 当前模型不支持结构化 JSON 输出，后续重试将自动禁用该参数。"
                    )
                if use_temperature and is_temperature_unsupported_error(exc):
                    use_temperature = False
                    safe_print(
                        "   [AI分析] 当前模型不支持 temperature 参数，后续重试将自动禁用该参数。"
                    )
                if ai_debug_mode:
                    safe_print(f"\n--- [AI DEBUG] 第{attempt + 1}次尝试 EXCEPTION ---")
                    safe_print(repr(exc))
                    safe_print(traceback.format_exc())
                    safe_print("-------------------------------------\n")
                safe_print(
                    f"   [AI分析] 模型 {candidate.name} 第{attempt + 1}次尝试AI调用失败: {exc}"
                )

                # 限额/503：冷却当前模型，切换到下一个优先级模型
                if should_switch_model(exc) and candidate_index < len(candidates) - 1:
                    mark_cooldown(candidate, exc)
                    safe_print(
                        f"   [AI分析] 模型 {candidate.name} 限额/不可用，切换到下一个模型"
                    )
                    break

                if attempt < max_retries - 1:
                    delay = compute_backoff_delay(
                        attempt,
                        float(settings.get("retry_base_delay") or 5.0),
                        retry_after=extract_retry_after(exc),
                    )
                    safe_print(f"   [AI分析] {delay:.1f} 秒后准备第{attempt + 2}次重试...")
                    await asyncio.sleep(delay)
                    continue

                if candidate_index < len(candidates) - 1:
                    safe_print(
                        f"   [AI分析] 模型 {candidate.name} 重试耗尽，切换到下一个模型"
                    )
                    break
                raise exc

    if last_error is not None:
        raise last_error
    return None
