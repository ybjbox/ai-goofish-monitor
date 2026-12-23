"""
任务运行日志实时进度解析器（fork 独立模块）。

从任务日志文件尾部定位最近一轮运行（以「--- 开始执行监控任务 ---」为界），
同时兼容新版结构化进度行（[抓取进度] / [AI进度] / [本轮战报]）与历史旧日志格式，
供前端日志页顶部「本轮实时进度看板」展示。
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any

MAX_PARSE_BYTES = 512 * 1024  # 仅读取尾部 512KB，足够覆盖完整单轮日志

_RE_TIMESTAMP = re.compile(r"\[\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]")
_RE_PAGE_START = re.compile(r"开始处理第\s*(\d+)/(\d+)\s*页")
_RE_NEW_COUNT = re.compile(r"累计处理\s*(\d+)\s*个新商品")
_RE_FINAL_COUNT = re.compile(r"本次运行共处理了\s*(\d+)\s*个新商品")
_RE_ITEM_LIMIT = re.compile(r"已达到单次运行最多抓取新商品上限\s*\((\d+)\s*条\)")
_RE_SCRAPE_PROGRESS = re.compile(
    r"\[抓取进度\]\s*第\s*(\d+)/(\d+)\s*页完成：累计扫描\s*(\d+)\s*条"
    r"（新详情\s*(\d+)(?:/(\d+))?\s*·\s*已存在跳过\s*(\d+)\s*·\s*前置过滤\s*(\d+)"
    r"(?:\s*·\s*降价重评\s*(\d+))?）"
)
_RE_AI_PROGRESS = re.compile(
    r"\[AI进度\s*(\d+)/(\d+)\]\s*(?:✅ 推荐|➖ 不推荐|⚠ 分析失败).*?"
    r"（累计：推荐\s*(\d+)\s*/\s*不推荐\s*(\d+)\s*/\s*失败\s*(\d+)）"
)
_RE_BATTLE_REPORT = re.compile(
    r"\[本轮战报\]\s*耗时\s*(\d+):(\d+)\s*\|\s*处理\s*(\d+)/(\d+)\s*页\s*\|\s*"
    r"扫描\s*(\d+)\s*条（新详情\s*(\d+)\s*/\s*已存在\s*(\d+)\s*/\s*前置拦截\s*(\d+)\s*/\s*降价重评\s*(\d+)）\|\s*"
    r"AI\s*分析\s*(\d+)/(\d+)（推荐\s*(\d+)\s*/\s*不推荐\s*(\d+)\s*/\s*失败\s*(\d+)）"
)


def _read_tail_text(log_path: str, max_bytes: int = MAX_PARSE_BYTES) -> str:
    if not log_path or not os.path.exists(log_path):
        return ""
    try:
        with open(log_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            raw = fh.read()
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


def _parse_dt(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def parse_log_progress_text(
    text: str,
    *,
    is_running: bool = False,
    is_queued: bool = False,
    queue_position: int | None = None,
    configured_max_pages: int = 0,
    configured_item_limit: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """解析日志文本中最近一轮运行的抓取与 AI 分析进度。"""
    lines = text.splitlines() if text else []
    start_idx = 0
    has_run = False
    for idx in range(len(lines) - 1, -1, -1):
        if "--- 开始执行监控任务 ---" in lines[idx]:
            start_idx = idx
            has_run = True
            break

    run_lines = lines[start_idx:] if has_run else lines
    if not has_run and any(l.strip() for l in run_lines):
        has_run = True

    started_at: str | None = None
    ended_at: str | None = None
    current_page = 0
    max_pages = max(0, int(configured_max_pages or 0))
    scanned = 0
    skipped_existing = 0
    skipped_prefilter = 0
    price_drops = 0
    new_items = 0
    item_limit = max(0, int(configured_item_limit or 0))
    hit_item_limit = False

    has_structured_ai = False
    ai_submitted = 0
    ai_completed = 0
    ai_recommended = 0
    ai_rejected = 0
    ai_failed = 0
    legacy_ai_ok = 0
    legacy_ai_fail = 0

    waiting_ai = False
    finished = False
    risk_blocked = False
    has_battle_report = False
    report_elapsed_sec: int | None = None

    for line in run_lines:
        m_ts = _RE_TIMESTAMP.search(line)
        if m_ts:
            ts = m_ts.group(1)
            if started_at is None:
                started_at = ts
            ended_at = ts

        m_page = _RE_PAGE_START.search(line)
        if m_page:
            current_page = max(current_page, int(m_page.group(1)))
            max_pages = max(max_pages, int(m_page.group(2)))
            continue

        if "已存在，跳过。" in line:
            skipped_existing += 1
            scanned += 1
            continue

        if "[前置过滤-" in line:
            skipped_prefilter += 1
            scanned += 1
            continue

        if "[降价重评] 发现降价商品" in line:
            price_drops += 1
            continue

        m_new = _RE_NEW_COUNT.search(line)
        if m_new:
            new_items = max(new_items, int(m_new.group(1)))
            continue

        m_lim = _RE_ITEM_LIMIT.search(line)
        if m_lim:
            hit_item_limit = True
            item_limit = int(m_lim.group(1))
            continue

        m_sp = _RE_SCRAPE_PROGRESS.search(line)
        if m_sp:
            current_page = max(current_page, int(m_sp.group(1)))
            max_pages = max(max_pages, int(m_sp.group(2)))
            scanned = max(scanned, int(m_sp.group(3)))
            new_items = max(new_items, int(m_sp.group(4)))
            if m_sp.group(5):
                item_limit = int(m_sp.group(5))
            skipped_existing = max(skipped_existing, int(m_sp.group(6)))
            skipped_prefilter = max(skipped_prefilter, int(m_sp.group(7)))
            if m_sp.group(8):
                price_drops = max(price_drops, int(m_sp.group(8)))
            continue

        m_ai = _RE_AI_PROGRESS.search(line)
        if m_ai:
            has_structured_ai = True
            ai_completed = max(ai_completed, int(m_ai.group(1)))
            ai_submitted = max(ai_submitted, int(m_ai.group(2)))
            ai_recommended = max(ai_recommended, int(m_ai.group(3)))
            ai_rejected = max(ai_rejected, int(m_ai.group(4)))
            ai_failed = max(ai_failed, int(m_ai.group(5)))
            continue

        m_rep = _RE_BATTLE_REPORT.search(line)
        if m_rep:
            has_battle_report = True
            has_structured_ai = True
            report_elapsed_sec = int(m_rep.group(1)) * 60 + int(m_rep.group(2))
            current_page = int(m_rep.group(3))
            max_pages = int(m_rep.group(4))
            scanned = int(m_rep.group(5))
            new_items = int(m_rep.group(6))
            skipped_existing = int(m_rep.group(7))
            skipped_prefilter = int(m_rep.group(8))
            price_drops = int(m_rep.group(9))
            ai_completed = int(m_rep.group(10))
            ai_submitted = int(m_rep.group(11))
            ai_recommended = int(m_rep.group(12))
            ai_rejected = int(m_rep.group(13))
            ai_failed = int(m_rep.group(14))
            continue

        if "等待后台" in line and "分析" in line:
            waiting_ai = True
            continue

        if "CRITICAL BLOCK DETECTED" in line or "FAIL_SYS_USER_VALIDATE" in line or "baxia-dialog" in line:
            risk_blocked = True
            continue

        if "任务执行完毕" in line or "--- 所有任务执行完毕 ---" in line:
            finished = True
            continue

        m_fin = _RE_FINAL_COUNT.search(line)
        if m_fin:
            new_items = max(new_items, int(m_fin.group(1)))
            finished = True
            continue

        if "响应格式验证通过" in line:
            legacy_ai_ok += 1
        elif "AI分析异常" in line or "AI analysis returned None" in line:
            legacy_ai_fail += 1

    # 扫描总数至少不低于 新详情 + 已存在 + 前置拦截
    scanned = max(scanned, new_items + skipped_existing + skipped_prefilter)

    # AI 提交总数至少不低于 new_items
    if has_structured_ai:
        ai_submitted = max(ai_submitted, new_items, ai_completed)
    else:
        ai_submitted = max(new_items, legacy_ai_ok + legacy_ai_fail)
        ai_completed = min(ai_submitted, legacy_ai_ok + legacy_ai_fail)
        ai_failed = legacy_ai_fail

    ai_pending = max(0, ai_submitted - ai_completed)

    # 耗时计算
    elapsed_seconds = 0
    if report_elapsed_sec is not None:
        elapsed_seconds = report_elapsed_sec
    else:
        dt_start = _parse_dt(started_at)
        if dt_start is not None:
            dt_end = (now or datetime.now()) if is_running else (_parse_dt(ended_at) or dt_start)
            elapsed_seconds = max(0, int((dt_end - dt_start).total_seconds()))

    # 判定当前阶段
    if is_queued and not is_running:
        stage = "queued"
        stage_label = f"排队等待中（第 {queue_position} 位）" if queue_position else "排队等待中"
    elif is_running:
        if waiting_ai and not finished:
            stage = "analyzing"
            stage_label = f"AI 后台分析中（{ai_completed}/{ai_submitted}）"
        elif current_page > 0:
            stage = "scraping"
            stage_label = f"抓取中（第 {current_page}/{max_pages or '?'} 页）"
        else:
            stage = "starting"
            stage_label = "启动与筛选中…"
    elif risk_blocked:
        stage = "risk_blocked"
        stage_label = "触发风控已中止"
    elif finished:
        stage = "completed"
        stage_label = "本轮已完成"
    elif has_run:
        stage = "stopped"
        stage_label = "已停止"
    else:
        stage = "idle"
        stage_label = "暂无运行记录"

    return {
        "has_log": has_run,
        "stage": stage,
        "stage_label": stage_label,
        "is_running": is_running,
        "is_queued": is_queued,
        "queue_position": queue_position,
        "started_at": started_at,
        "ended_at": ended_at,
        "elapsed_seconds": elapsed_seconds,
        "current_page": current_page,
        "max_pages": max_pages,
        "scanned": scanned,
        "skipped_existing": skipped_existing,
        "skipped_prefilter": skipped_prefilter,
        "price_drops": price_drops,
        "new_items": new_items,
        "item_limit": item_limit,
        "hit_item_limit": hit_item_limit,
        "has_structured_ai": has_structured_ai,
        "has_battle_report": has_battle_report,
        "ai_submitted": ai_submitted,
        "ai_completed": ai_completed,
        "ai_recommended": ai_recommended,
        "ai_rejected": ai_rejected,
        "ai_failed": ai_failed,
        "ai_pending": ai_pending,
        "risk_blocked": risk_blocked,
    }


def parse_task_log_progress(
    log_path: str,
    *,
    is_running: bool = False,
    is_queued: bool = False,
    queue_position: int | None = None,
    configured_max_pages: int = 0,
    configured_item_limit: int = 0,
) -> dict[str, Any]:
    text = _read_tail_text(log_path)
    return parse_log_progress_text(
        text,
        is_running=is_running,
        is_queued=is_queued,
        queue_position=queue_position,
        configured_max_pages=configured_max_pages,
        configured_item_limit=configured_item_limit,
    )
