"""
从服务商 /models 接口获取可用模型列表（fork 新增模块）。

SSRF 基本防护：仅 http/https；拒绝云元数据地址与链路本地段；
允许局域网地址（NAS 内网 OmniRoute 等自建网关场景）。
"""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlparse

import httpx

from src.services.ai_rate_executor import resolve_proxy_for_url

BLOCKED_HOSTS = {
    "169.254.169.254",          # 云元数据
    "metadata.google.internal",
    "metadata.goog",
}
FETCH_TIMEOUT_SECONDS = 15.0


class ModelListFetchError(Exception):
    """获取模型列表失败，消息可直接展示给用户。"""


def validate_base_url(base_url: str) -> str:
    """校验并规范化 base_url，返回去掉尾部斜杠的地址。"""
    raw = (base_url or "").strip()
    if not raw:
        raise ModelListFetchError("base_url 不能为空")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ModelListFetchError("base_url 只允许 http/https")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ModelListFetchError("base_url 缺少主机名")
    if host in BLOCKED_HOSTS:
        raise ModelListFetchError("拒绝访问云元数据地址")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_link_local or ip.is_multicast or ip.is_unspecified):
        raise ModelListFetchError("拒绝访问链路本地/组播地址")
    return raw.rstrip("/")


def parse_model_list(payload) -> list[str]:
    """
    解析不同服务商的 /models 返回格式，提取模型 ID 列表（去重保序）。
    支持：OpenAI 标准 {data:[{id}]}、{models:[{id|name}]}、裸数组、
    {data:[{name}]}（部分国产网关）、字符串数组。
    """
    items = None
    if isinstance(payload, dict):
        for key in ("data", "models", "result"):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
    elif isinstance(payload, list):
        items = payload
    if items is None:
        raise ModelListFetchError("无法识别的模型列表返回格式")

    model_ids: list[str] = []
    seen: set[str] = set()
    for item in items:
        model_id = None
        if isinstance(item, str):
            model_id = item
        elif isinstance(item, dict):
            model_id = item.get("id") or item.get("name") or item.get("model")
        if model_id and str(model_id) not in seen:
            seen.add(str(model_id))
            model_ids.append(str(model_id))
    return model_ids


async def fetch_model_list(base_url: str, api_key: str = "") -> list[str]:
    """后端代理 GET {base_url}/models，带 Authorization。"""
    base = validate_base_url(base_url)
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    proxy_url = resolve_proxy_for_url(base)
    client_kwargs = {"timeout": FETCH_TIMEOUT_SECONDS}
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            response = await client.get(f"{base}/models", headers=headers)
    except httpx.TimeoutException:
        raise ModelListFetchError(
            f"请求 {base}/models 超时（{int(FETCH_TIMEOUT_SECONDS)} 秒）"
        )
    except httpx.HTTPError as exc:
        raise ModelListFetchError(f"请求 {base}/models 失败: {exc}")
    if response.status_code != 200:
        raise ModelListFetchError(
            f"服务商返回 HTTP {response.status_code}: {response.text[:200]}"
        )
    try:
        payload = response.json()
    except ValueError:
        raise ModelListFetchError("服务商返回的不是 JSON")
    return parse_model_list(payload)
