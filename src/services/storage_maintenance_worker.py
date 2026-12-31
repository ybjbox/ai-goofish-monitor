"""
每日自动空间守护协程（fork 独立模块）。

- 启动后 2 分钟首次巡检，之后每 24 小时执行一次：
  1) 开启「旧价格快照自动清理」时，删除早于设定天数（默认 14 天）的 price_snapshots；
     若删掉较多行或数据库可回收空洞 >= 20 MB，自动执行一次数据库压缩回收磁盘空间。
  2) 开启「日志超限自动瘦身」时，将超过设定上限（默认 5 MB）的任务日志按行边界截断至约 2 MB。
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import datetime
from typing import Any

from src.services import ai_rate_store as store
from src.services.db_maintenance_service import (
    cleanup_old_price_snapshots,
    compact_database,
    get_db_stats,
    trim_oversized_task_logs,
)

STARTUP_DELAY_SECONDS = 120
SWEEP_INTERVAL_SECONDS = 24 * 3600
POLL_TICK_SECONDS = 60
AUTO_COMPACT_RECLAIM_THRESHOLD_MB = 20.0


class StorageMaintenanceWorker:
    """进程级每日自动空间清理协程。"""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False
        self._last_sweep_mono: float = 0.0
        self._status: dict[str, Any] = {
            "running": False,
            "last_run_at": None,
            "last_snapshots_deleted": 0,
            "last_compacted": False,
            "last_saved_mb": 0.0,
            "last_logs_trimmed": 0,
            "last_logs_reclaimed_mb": 0.0,
            "last_summary": "尚未执行自动空间巡检",
        }

    def get_status(self) -> dict[str, Any]:
        return {**self._status, "running": self._running}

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
                    now_mono = time.monotonic()
                    if (
                        self._last_sweep_mono == 0.0
                        or (now_mono - self._last_sweep_mono) >= SWEEP_INTERVAL_SECONDS
                    ):
                        await asyncio.to_thread(self.run_once)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print(f"[空间守护] 每日自动维护异常: {exc}", flush=True)
                await asyncio.sleep(POLL_TICK_SECONDS)
        except asyncio.CancelledError:
            raise

    def run_once(
        self,
        *,
        db_path: str | None = None,
        logs_dir: str = "logs",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if self._running:
            return self.get_status()

        self._running = True
        self._last_sweep_mono = time.monotonic()
        now_dt = now or datetime.now()
        now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        snap_deleted = 0
        compacted = False
        saved_mb = 0.0
        logs_trimmed = 0
        logs_reclaimed_mb = 0.0

        try:
            cfg = store.get_settings(db_path)
            parts: list[str] = []

            if bool(cfg.get("snapshot_auto_cleanup_enabled", True)):
                keep_days = max(1, int(cfg.get("snapshot_retention_days") or 14))
                snap_res = cleanup_old_price_snapshots(
                    keep_days=keep_days,
                    compact_after=False,
                    db_path=db_path,
                    now=now_dt,
                )
                snap_deleted = int(snap_res.get("deleted_count") or 0)
                stats_after = get_db_stats(db_path, logs_dir=logs_dir)
                if snap_deleted >= 5000 or stats_after["reclaimable_mb"] >= AUTO_COMPACT_RECLAIM_THRESHOLD_MB:
                    comp_res = compact_database(db_path)
                    compacted = True
                    saved_mb = float(comp_res.get("saved_mb") or 0.0)
                if snap_deleted > 0:
                    parts.append(f"清理旧快照 {snap_deleted} 条")
                if compacted:
                    parts.append(f"压缩回收 {saved_mb} MB")

            if bool(cfg.get("log_auto_trim_enabled", True)):
                max_mb = max(1.0, float(cfg.get("log_max_size_mb") or 5))
                keep_mb = max(1.0, round(max_mb * 0.4, 2))
                trim_res = trim_oversized_task_logs(
                    max_mb=max_mb,
                    keep_mb=keep_mb,
                    logs_dir=logs_dir,
                )
                logs_trimmed = int(trim_res.get("trimmed_count") or 0)
                logs_reclaimed_mb = float(trim_res.get("reclaimed_mb") or 0.0)
                if logs_trimmed > 0:
                    parts.append(f"瘦身日志 {logs_trimmed} 个（省 {logs_reclaimed_mb} MB）")

            summary = (
                f"上次巡检 {now_str[5:16]}：" + "，".join(parts)
                if parts
                else f"上次巡检 {now_str[5:16]}：空间健康，无需清理"
            )
            print(f"[空间守护] {summary}", flush=True)
            self._status = {
                "running": False,
                "last_run_at": now_str,
                "last_snapshots_deleted": snap_deleted,
                "last_compacted": compacted,
                "last_saved_mb": saved_mb,
                "last_logs_trimmed": logs_trimmed,
                "last_logs_reclaimed_mb": logs_reclaimed_mb,
                "last_summary": summary,
            }
            return self.get_status()
        finally:
            self._running = False


storage_maintenance_worker = StorageMaintenanceWorker()
