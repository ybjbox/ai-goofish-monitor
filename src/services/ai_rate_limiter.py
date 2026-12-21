"""
全局 AI 限流器（fork 新增模块）。

- RPM / TPM 令牌桶 + 每日计数 + 全局并发槽位，状态存 SQLite，
  多个爬虫子进程共享同一份限额（真正的全局硬闸门）。
- 按模型维度分别计数（model_key），全局并发所有模型共用。
- 达到每日上限抛 DailyLimitExceeded，不排队阻塞，调用方标记失败后靠重分析补跑。
- RPM/TPM 不足时排队等待，超过 queue_timeout_seconds 抛 RateLimitQueueTimeout。
"""
from __future__ import annotations

import asyncio
import random
import time
from contextlib import asynccontextmanager

from src.services import ai_rate_store as store


class DailyLimitExceeded(Exception):
    """当日请求数达到上限。消息含 'daily limit' 便于失败标记识别。"""


class RateLimitQueueTimeout(Exception):
    """排队等待令牌/并发槽位超时。"""


def estimate_input_tokens(text: str, image_count: int) -> int:
    """粗估输入 token：文本约 2 字符/token，图片约 1300 token/张。"""
    return max(1, len(text or "") // 2 + image_count * 1300)


def compute_backoff_delay(attempt: int, base_delay: float,
                          retry_after: float | None = None,
                          jitter_ratio: float = 0.2) -> float:
    """指数退避 + 抖动；有 Retry-After 时取两者较大值。"""
    delay = base_delay * (2 ** attempt)
    if retry_after is not None and retry_after > delay:
        delay = retry_after
    jitter = delay * jitter_ratio * random.random()
    return delay + jitter


def extract_retry_after(exc: Exception) -> float | None:
    """从 OpenAI SDK / httpx 风格异常里提取 Retry-After 秒数。"""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or getattr(exc, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get("retry-after") or headers.get("Retry-After")
    except AttributeError:
        return None
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def error_status_code(exc: Exception) -> int | None:
    for attr in ("status_code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def is_rate_limit_error(exc: Exception) -> bool:
    if isinstance(exc, (DailyLimitExceeded, RateLimitQueueTimeout)):
        return True
    if error_status_code(exc) in (429, 503):
        return True
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "rate_limit" in text


class GlobalRateLimiter:
    """进程内单例即可；状态在 DB，多进程共享。"""

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path

    def settings_for(self, preset_id: int | None = None) -> dict:
        return store.settings_for_preset(preset_id, self.db_path)

    @asynccontextmanager
    async def slot(self, model_key: str, *, preset_id: int | None = None,
                   estimated_tokens: int = 1):
        """
        获取一次调用许可：日上限检查 → RPM/TPM 令牌 → 全局并发槽位。
        日上限超限立即抛 DailyLimitExceeded；其余排队至超时。
        """
        settings = self.settings_for(preset_id)
        queue_timeout = float(settings.get("queue_timeout_seconds") or 300)
        deadline = time.monotonic() + queue_timeout

        # 每日上限：不排队，直接失败标记，靠重分析补跑
        daily_limit = int(settings.get("daily_limit") or 0)
        if not store.try_increment_daily(model_key, daily_limit, self.db_path):
            raise DailyLimitExceeded(
                f"daily limit reached for model {model_key}: "
                f"{daily_limit} requests/day"
            )

        # RPM / TPM 令牌桶排队
        rpm = int(settings.get("rpm") or 0)
        tpm = int(settings.get("tpm") or 0)
        while rpm > 0 or tpm > 0:
            wait = store.try_consume_bucket(
                model_key, rpm=rpm, tpm=tpm,
                token_cost=estimated_tokens, now=time.time(),
                db_path=self.db_path,
            )
            if wait <= 0:
                break
            if time.monotonic() + wait > deadline:
                raise RateLimitQueueTimeout(
                    f"rate limit queue timeout for model {model_key} "
                    f"(rpm={rpm}, tpm={tpm})"
                )
            await asyncio.sleep(min(wait, 5.0))

        # 全局并发硬闸门（所有模型/任务共用）
        concurrency = max(1, int(settings.get("concurrency") or 1))
        slot_id = None
        while slot_id is None:
            slot_id = store.try_acquire_slot(
                model_key, concurrency, db_path=self.db_path
            )
            if slot_id is not None:
                break
            if time.monotonic() >= deadline:
                raise RateLimitQueueTimeout(
                    f"global concurrency queue timeout for model {model_key} "
                    f"(concurrency={concurrency})"
                )
            await asyncio.sleep(0.5)
        try:
            yield settings
        finally:
            store.release_slot(slot_id, self.db_path)


_LIMITER: GlobalRateLimiter | None = None


def get_rate_limiter() -> GlobalRateLimiter:
    global _LIMITER
    if _LIMITER is None:
        _LIMITER = GlobalRateLimiter()
    return _LIMITER
