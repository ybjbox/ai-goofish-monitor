"""
AI 分析失败自动巡检重分析后台服务（fork 独立模块）。

- 周期扫描数据库中的失败记录，按 4 重保护（总开关 / 失败冷静期 10 分钟 / 单条重试上限 / 单轮条数上限 & 连续失败熔断）自动后台补跑；
- 复用 reanalyze_service 的后台任务管理，与手动重分析互斥且共享进度状态；
- 完全不访问闲鱼页面，0 闲鱼风控风险，AI 调用统一受全局限速器治理。
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import datetime
from typing import Any

from src.services import ai_rate_store as store
from src.services import reanalyze_service as reanalyze

STARTUP_DELAY_SECONDS = 90
POLL_TICK_SECONDS = 30
FAILURE_COOLDOWN_MINUTES = 10


class AutoReanalyzeWorker:
    """进程级定时巡检补跑失败 AI 分析的轻量协程。"""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running_sweep = False
        self._last_sweep_monotonic: float = 0.0
        self._status: dict[str, Any] = {
            "sweeping": False,
            "last_run_at": None,
            "last_selected": 0,
            "last_succeeded": 0,
            "last_still_failed": 0,
            "last_notified": 0,
            "last_summary": "尚未执行巡检",
        }

    def get_status(self) -> dict[str, Any]:
        return {**self._status, "sweeping": self._running_sweep}

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._loop())

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None or task.done():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _loop(self) -> None:
        try:
            await asyncio.sleep(STARTUP_DELAY_SECONDS)
            while True:
                try:
                    cfg = store.get_settings()
                    enabled = bool(cfg.get("auto_reanalyze_enabled", True))
                    interval_sec = max(5, int(cfg.get("auto_reanalyze_interval_minutes") or 30)) * 60
                    now_mono = time.monotonic()
                    if enabled and (
                        self._last_sweep_monotonic == 0.0
                        or (now_mono - self._last_sweep_monotonic) >= interval_sec
                    ):
                        await self.run_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print(f"[自动重分析] 后台巡检异常: {exc}", flush=True)
                await asyncio.sleep(POLL_TICK_SECONDS)
        except asyncio.CancelledError:
            raise

    async def run_once(
        self,
        *,
        db_path: str | None = None,
        now: datetime | None = None,
        cooldown_minutes: int = FAILURE_COOLDOWN_MINUTES,
    ) -> dict[str, Any]:
        """执行一轮巡检：按预算依次自动补跑各结果集中符合条件的失败记录。"""
        if self._running_sweep:
            return self.get_status()

        cfg = store.get_settings(db_path)
        self._last_sweep_monotonic = time.monotonic()
        if not bool(cfg.get("auto_reanalyze_enabled", True)):
            return self.get_status()

        max_retries = max(1, int(cfg.get("auto_reanalyze_max_retries") or 3))
        budget = max(1, int(cfg.get("auto_reanalyze_batch_limit") or 20))

        self._running_sweep = True
        total_selected = 0
        total_succeeded = 0
        total_still_failed = 0
        total_notified = 0
        now_str = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")

        try:
            filenames = reanalyze.list_filenames_with_failed(db_path)
            for fname in filenames:
                if budget <= 0:
                    break
                if reanalyze._is_job_running(fname):
                    continue
                candidates = reanalyze.select_auto_reanalyze_records(
                    fname,
                    limit=budget,
                    max_retries=max_retries,
                    cooldown_minutes=cooldown_minutes,
                    now=now,
                    db_path=db_path,
                )
                if not candidates:
                    continue

                started = await reanalyze.start_reanalyze_background(
                    fname,
                    limit=len(candidates),
                    db_path=db_path,
                    selected_override=candidates,
                    is_auto=True,
                )
                if started.get("already_running"):
                    continue

                bg_task = reanalyze._REANALYZE_TASKS.get(fname)
                if bg_task is not None:
                    await bg_task

                done_status = reanalyze.get_reanalyze_status(fname, db_path)
                total_selected += int(done_status.get("done") or 0)
                total_succeeded += int(done_status.get("succeeded") or 0)
                total_still_failed += int(done_status.get("still_failed") or 0)
                total_notified += int(done_status.get("notified") or 0)
                budget -= len(candidates)

            if total_selected > 0:
                summary = (
                    f"上次巡检 {now_str[11:16]}：自动补跑 {total_selected} 条，"
                    f"成功 {total_succeeded} / 仍失败 {total_still_failed}"
                    + (f" / 补推 {total_notified}" if total_notified else "")
                )
            else:
                summary = f"上次巡检 {now_str[11:16]}：暂无符合条件的待补跑记录"

            self._status = {
                "sweeping": False,
                "last_run_at": now_str,
                "last_selected": total_selected,
                "last_succeeded": total_succeeded,
                "last_still_failed": total_still_failed,
                "last_notified": total_notified,
                "last_summary": summary,
            }
            return self.get_status()
        finally:
            self._running_sweep = False


auto_reanalyze_worker = AutoReanalyzeWorker()
