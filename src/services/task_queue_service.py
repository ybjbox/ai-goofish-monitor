"""
多任务爬虫全局排队、任务间冷却与同账号风控避让（fork 独立模块）。

解决多个定时任务在同一时间启动时并发打开多个 Chromium、共用同一账号和 IP
触发闲鱼 FAIL_SYS_USER_VALIDATE 风控及内存飙升的问题。
所有行为均通过 ai_rate_settings / 环境变量可开关。
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import random
import time
from collections import deque
from dataclasses import dataclass
from typing import Awaitable, Callable

from src.services import ai_rate_store as store

RISK_CONTROL_MARKERS = (
    "FAIL_SYS_USER_VALIDATE",
    "baxia-dialog",
    "检测到闲鱼反爬虫验证",
)
RISK_ACCOUNT_COOLDOWN_SECONDS = 900.0  # 同账号触发风控后，队列中同账号任务避让 15 分钟


@dataclass
class QueuedTask:
    task_id: int
    task_name: str
    cookie_key: str | None = None
    enqueued_at: float = 0.0


class TaskQueueCoordinator:
    """进程级爬虫任务串行/限并发排队协调器。"""

    def __init__(
        self,
        *,
        is_running_fn: Callable[[int], bool],
        running_count_fn: Callable[[], int],
        start_now_fn: Callable[[int, str], Awaitable[bool]],
        resolve_cookie_fn: Callable[[str], str | None],
        db_path: str | None = None,
    ):
        self._is_running = is_running_fn
        self._running_count = running_count_fn
        self._start_now = start_now_fn
        self._resolve_cookie = resolve_cookie_fn
        self._db_path = db_path
        self._queue: deque[QueuedTask] = deque()
        self._cooldown_until: float = 0.0
        self._account_risk_until: dict[str, float] = {}
        self._drain_handle: asyncio.Task | None = None

    def _get_config(self) -> dict:
        settings = store.get_settings(self._db_path)
        enabled = bool(settings.get("task_queue_enabled", True))
        max_concurrent = max(1, int(settings.get("max_concurrent_tasks") or 1))
        cd_min = max(0, int(settings.get("task_cooldown_min_seconds") or 0))
        cd_max = max(cd_min, int(settings.get("task_cooldown_max_seconds") or cd_min))
        return {
            "enabled": enabled,
            "max_concurrent": max_concurrent,
            "cooldown_min": cd_min,
            "cooldown_max": cd_max,
        }

    def is_queued(self, task_id: int) -> bool:
        return any(item.task_id == task_id for item in self._queue)

    def queue_position(self, task_id: int) -> int | None:
        for idx, item in enumerate(self._queue, start=1):
            if item.task_id == task_id:
                return idx
        return None

    def queued_task_ids(self) -> list[int]:
        return [item.task_id for item in self._queue]

    def cancel_queued(self, task_id: int) -> bool:
        before = len(self._queue)
        self._queue = deque(item for item in self._queue if item.task_id != task_id)
        return len(self._queue) < before

    def clear(self) -> None:
        self._queue.clear()
        if self._drain_handle and not self._drain_handle.done():
            self._drain_handle.cancel()
        self._drain_handle = None

    def reindex_after_delete(self, deleted_task_id: int) -> None:
        next_queue: deque[QueuedTask] = deque()
        for item in self._queue:
            if item.task_id == deleted_task_id:
                continue
            new_id = item.task_id - 1 if item.task_id > deleted_task_id else item.task_id
            next_queue.append(
                QueuedTask(
                    task_id=new_id,
                    task_name=item.task_name,
                    cookie_key=item.cookie_key,
                    enqueued_at=item.enqueued_at,
                )
            )
        self._queue = next_queue

    def _cookie_key(self, task_name: str) -> str:
        path = self._resolve_cookie(task_name)
        return os.path.abspath(path) if path else "__default__"

    def _is_account_in_risk_cooldown(self, cookie_key: str, now: float) -> float:
        until = self._account_risk_until.get(cookie_key, 0.0)
        return max(0.0, until - now)

    def _log_has_risk_control(self, log_path: str | None) -> bool:
        if not log_path or not os.path.exists(log_path):
            return False
        try:
            with open(log_path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 8192))
                tail = handle.read().decode("utf-8", errors="ignore")
            return any(marker in tail for marker in RISK_CONTROL_MARKERS)
        except OSError:
            return False

    async def submit(self, task_id: int, task_name: str) -> bool:
        """提交任务：未开排队或空闲无冷却时直接启动，否则进入 FIFO 队列。"""
        cfg = self._get_config()
        if not cfg["enabled"]:
            return await self._start_now(task_id, task_name)

        if self._is_running(task_id):
            print(f"任务 '{task_name}' (ID: {task_id}) 已在运行中")
            return False
        if self.is_queued(task_id):
            pos = self.queue_position(task_id)
            print(f"[任务队列] 任务 '{task_name}' (ID: {task_id}) 已在排队中（第 {pos} 位）")
            return True

        now = time.monotonic()
        cookie_key = self._cookie_key(task_name)
        risk_remaining = self._is_account_in_risk_cooldown(cookie_key, now)
        if risk_remaining > 0:
            print(
                f"[风控避让] 同账号刚触发风控，跳过启动任务 '{task_name}' "
                f"（剩余避让 {int(risk_remaining)} 秒）"
            )
            return False

        if self._running_count() < cfg["max_concurrent"] and now >= self._cooldown_until:
            return await self._start_now(task_id, task_name)

        self._queue.append(
            QueuedTask(
                task_id=task_id,
                task_name=task_name,
                cookie_key=cookie_key,
                enqueued_at=now,
            )
        )
        pos = len(self._queue)
        print(
            f"[任务队列] 当前已有 {self._running_count()} 个爬虫在运行或处于冷却，"
            f"任务 '{task_name}' 已入队（第 {pos} 位）"
        )
        self._ensure_drainer()
        return True

    def on_task_finished(self, task_name: str, log_path: str | None = None) -> None:
        """爬虫进程退出回调：检测风控并触发下一排队任务（带冷却）。"""
        cfg = self._get_config()
        now = time.monotonic()

        if self._log_has_risk_control(log_path):
            cookie_key = self._cookie_key(task_name)
            self._account_risk_until[cookie_key] = now + RISK_ACCOUNT_COOLDOWN_SECONDS
            print(
                f"[风控避让] 任务 '{task_name}' 检测到闲鱼反爬验证，"
                f"同账号后续任务将避让 {int(RISK_ACCOUNT_COOLDOWN_SECONDS // 60)} 分钟"
            )

        if cfg["enabled"] and self._queue:
            cooldown = random.uniform(cfg["cooldown_min"], cfg["cooldown_max"])
            self._cooldown_until = max(self._cooldown_until, now + cooldown)
            if cooldown > 0:
                print(
                    f"[任务队列] 任务 '{task_name}' 已结束，冷却 {cooldown:.0f} 秒后启动队列下一任务"
                    f"（待执行 {len(self._queue)} 个）"
                )
            self._ensure_drainer()

    def _ensure_drainer(self) -> None:
        if self._drain_handle is not None and not self._drain_handle.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._drain_handle = loop.create_task(self._drain_loop())

    async def _drain_loop(self) -> None:
        try:
            while self._queue:
                cfg = self._get_config()
                if self._running_count() >= cfg["max_concurrent"]:
                    return
                wait_seconds = self._cooldown_until - time.monotonic()
                if wait_seconds > 0:
                    await asyncio.sleep(min(wait_seconds, 5.0))
                    continue

                item = self._queue.popleft()
                if self._is_running(item.task_id):
                    continue
                cookie_key = item.cookie_key or self._cookie_key(item.task_name)
                risk_remaining = self._is_account_in_risk_cooldown(cookie_key, time.monotonic())
                if risk_remaining > 0:
                    print(
                        f"[风控避让] 队列任务 '{item.task_name}' 与刚触发风控的账号相同，"
                        f"自动跳过（剩余避让 {int(risk_remaining)} 秒）"
                    )
                    continue

                print(f"[任务队列] 轮到排队任务 '{item.task_name}'，准备启动...")
                await self._start_now(item.task_id, item.task_name)
                if self._running_count() >= cfg["max_concurrent"]:
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[任务队列] 调度下一任务时出错: {exc}")
        finally:
            with contextlib.suppress(Exception):
                if self._drain_handle and self._drain_handle.done():
                    self._drain_handle = None
