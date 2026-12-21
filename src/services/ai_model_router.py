"""
多模型按优先级调用（fork 新增模块）。

- 模型列表存 ai_models 表，按 priority 升序调用。
- 遇到限额（429 / 日上限 / 排队超时）或 503 自动切换下一个模型，
  失败模型进入冷却（默认 60 秒或 Retry-After），冷却期内跳过。
- 未配置任何启用模型时回退到 .env 单模型，行为与上游一致。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from src.services import ai_rate_store as store
from src.services.ai_rate_limiter import (
    DailyLimitExceeded,
    RateLimitQueueTimeout,
    error_status_code,
    extract_retry_after,
)

ENV_MODEL_KEY = "env-default"
DEFAULT_COOLDOWN_SECONDS = 60.0


@dataclass
class ModelCandidate:
    model_key: str          # 限流/日计数维度
    name: str
    base_url: str
    api_key: str
    model: str
    preset_id: int | None = None
    model_id: int | None = None   # ai_models.id，env 模型为 None
    cooldown_until: float = 0.0

    @property
    def is_env_default(self) -> bool:
        return self.model_id is None


def list_candidates(db_path: str | None = None, *,
                    now: float | None = None) -> list[ModelCandidate]:
    """启用且不在冷却期的模型（按优先级）；无配置时返回空列表走 env。"""
    now = time.time() if now is None else now
    candidates = []
    for row in store.list_models(db_path):
        if not row["enabled"]:
            continue
        if row["cooldown_until"] and row["cooldown_until"] > now:
            continue
        candidates.append(ModelCandidate(
            model_key=f"model:{row['id']}",
            name=row["name"],
            base_url=row["base_url"],
            api_key=row["api_key"],
            model=row["model"],
            preset_id=row["preset_id"],
            model_id=row["id"],
            cooldown_until=row["cooldown_until"],
        ))
    return candidates


def has_configured_models(db_path: str | None = None) -> bool:
    return any(row["enabled"] for row in store.list_models(db_path))


def should_switch_model(exc: Exception) -> bool:
    """限额类错误（429/503/日上限/排队超时）切换下一个模型。"""
    if isinstance(exc, (DailyLimitExceeded, RateLimitQueueTimeout)):
        return True
    return error_status_code(exc) in (429, 503)


def mark_cooldown(candidate: ModelCandidate, exc: Exception,
                  db_path: str | None = None, *, now: float | None = None) -> float:
    """把失败模型置入冷却，返回冷却截止时间戳。env 模型不记录。"""
    now = time.time() if now is None else now
    retry_after = extract_retry_after(exc)
    cooldown = retry_after if retry_after else DEFAULT_COOLDOWN_SECONDS
    until = now + cooldown
    if candidate.model_id is not None:
        store.set_model_cooldown(candidate.model_id, until, db_path)
    candidate.cooldown_until = until
    return until
