"""
失败商品重新分析（fork 新增模块）。

上游把 AI 分析失败的记录也存库并按链接去重，永远不会重试。
这里按 analysis_status='failed' 选出记录，用存档的商品信息和
图片 URL 重新分析，成功后更新原记录并补发通知。
prompt 按任务名从任务配置查，任务已删则用默认 prompt。
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services import ai_rate_store as store

_REANALYZE_JOBS: dict[str, dict] = {}
_REANALYZE_TASKS: dict[str, asyncio.Task] = {}
_CONSECUTIVE_FAIL_STOP_THRESHOLD = 5

DEFAULT_BASE_PROMPT_FILE = "prompts/base_prompt.txt"
DEFAULT_CRITERIA = (
    "请根据商品标题、价格、描述和图片判断该商品是否值得购买，"
    "成色良好、价格合理、无明显瑕疵或风险时推荐。"
)


def _append_task_log(task_name: str, line: str, db_path: str | None = None) -> None:
    """把重分析进度追加到任务的运行日志文件（前端「运行日志」读的就是它）。"""
    try:
        from datetime import datetime

        from src.utils import resolve_task_log_path

        store.ensure_schema(db_path)
        with sqlite_connection(db_path) as conn:
            row = conn.execute(
                "SELECT id FROM tasks WHERE task_name = ? LIMIT 1", (task_name,)
            ).fetchone()
        if row is None:
            return
        path = resolve_task_log_path(int(row["id"]), task_name)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {line}\n")
    except Exception:
        pass


def failed_count(filename: str, db_path: str | None = None) -> int:
    store.ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(1) AS total FROM result_items"
            " WHERE result_filename = ? AND analysis_status = 'failed'",
            (filename,),
        ).fetchone()
    return int(row["total"]) if row else 0


def list_filenames_with_failed(db_path: str | None = None) -> list[str]:
    """返回当前存在失败记录的结果文件名列表。"""
    store.ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT result_filename FROM result_items
            WHERE analysis_status = 'failed' AND result_filename IS NOT NULL AND result_filename != ''
            ORDER BY result_filename ASC
            """
        ).fetchall()
    return [str(r["result_filename"]) for r in rows]


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def select_auto_reanalyze_records(
    filename: str,
    *,
    limit: int = 20,
    max_retries: int = 3,
    cooldown_minutes: int = 10,
    now: datetime | None = None,
    db_path: str | None = None,
) -> list[dict]:
    """筛出符合自动重分析条件的失败记录（未超重试上限且已过失败冷却期）。"""
    store.ensure_schema(db_path)
    ref_now = (now or datetime.now()).replace(tzinfo=None)
    cooldown_sec = max(0, int(cooldown_minutes)) * 60
    max_attempts = max(1, int(max_retries))

    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, task_name, crawl_time, raw_json FROM result_items
            WHERE result_filename = ? AND analysis_status = 'failed'
            ORDER BY id ASC
            """,
            (filename,),
        ).fetchall()

    selected: list[dict] = []
    for row in rows:
        if len(selected) >= max(1, int(limit)):
            break
        try:
            record = json.loads(row["raw_json"])
        except json.JSONDecodeError:
            continue
        attempts = int(record.get("auto_reanalyze_attempts") or 0)
        if attempts >= max_attempts:
            continue
        last_ts = _parse_iso_dt(record.get("auto_reanalyze_last_at")) or _parse_iso_dt(row["crawl_time"])
        if last_ts is not None and cooldown_sec > 0:
            age_sec = (ref_now - last_ts).total_seconds()
            if age_sec < cooldown_sec:
                continue
        selected.append({
            "row_id": row["id"],
            "task_name": row["task_name"],
            "record": record,
        })
    return selected


def select_failed_records(filename: str, limit: int = 20,
                          db_path: str | None = None) -> list[dict]:
    store.ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, task_name, raw_json FROM result_items
            WHERE result_filename = ? AND analysis_status = 'failed'
            ORDER BY id ASC LIMIT ?
            """,
            (filename, max(1, limit)),
        ).fetchall()
    records = []
    for row in rows:
        try:
            record = json.loads(row["raw_json"])
        except json.JSONDecodeError:
            continue
        records.append({
            "row_id": row["id"],
            "task_name": row["task_name"],
            "record": record,
        })
    return records


def resolve_prompt(task_name: str, db_path: str | None = None) -> str:
    """按任务名查 prompt 文件组合；任务已删或文件缺失用默认 prompt。"""
    base_file = DEFAULT_BASE_PROMPT_FILE
    criteria_text = DEFAULT_CRITERIA
    store.ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            "SELECT ai_prompt_base_file, ai_prompt_criteria_file FROM tasks"
            " WHERE task_name = ? LIMIT 1",
            (task_name,),
        ).fetchone()
    if row is not None:
        if row["ai_prompt_base_file"]:
            base_file = row["ai_prompt_base_file"]
        criteria_file = row["ai_prompt_criteria_file"]
        if criteria_file and os.path.exists(criteria_file):
            with open(criteria_file, encoding="utf-8") as handle:
                criteria_text = handle.read()
    if os.path.exists(base_file):
        with open(base_file, encoding="utf-8") as handle:
            return handle.read().replace("{{CRITERIA_SECTION}}", criteria_text)
    return criteria_text


def _update_record(row_id: int, record: dict, analysis: dict,
                   db_path: str | None = None) -> None:
    record["ai_analysis"] = analysis
    status = store.derive_analysis_status(analysis)
    with sqlite_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE result_items
            SET raw_json = ?, is_recommended = ?, analysis_status = ?
            WHERE id = ?
            """,
            (
                json.dumps(record, ensure_ascii=False),
                1 if analysis.get("is_recommended") else 0,
                status,
                row_id,
            ),
        )
        conn.commit()


def _log_reanalyze(task_names: set[str], message: str, db_path: str | None = None) -> None:
    print(message, flush=True)
    for task_name in task_names:
        if task_name:
            _append_task_log(task_name, message, db_path)


def _is_job_running(filename: str) -> bool:
    task = _REANALYZE_TASKS.get(filename)
    return task is not None and not task.done()


def get_reanalyze_status(filename: str, db_path: str | None = None) -> dict:
    """获取指定结果集当前（或最近一次）后台重分析任务状态。"""
    running = _is_job_running(filename)
    rem = failed_count(filename, db_path)
    job = _REANALYZE_JOBS.get(filename)
    if not job:
        return {
            "filename": filename,
            "running": False,
            "stop_requested": False,
            "status": "idle",
            "total": 0,
            "done": 0,
            "succeeded": 0,
            "still_failed": 0,
            "notified": 0,
            "remaining_failed": rem,
            "current_title": "",
            "started_at": None,
            "finished_at": None,
            "message": "",
        }
    return {
        **job,
        "running": running,
        "remaining_failed": rem,
    }


def stop_reanalyze_background(filename: str, db_path: str | None = None) -> dict:
    """请求平滑停止正在运行的后台重分析任务（当前商品跑完后停下）。"""
    job = _REANALYZE_JOBS.get(filename)
    if job and _is_job_running(filename):
        job["stop_requested"] = True
        job["message"] = "已请求停止，当前商品分析完后将安全结束"
    return get_reanalyze_status(filename, db_path)


async def _run_reanalyze_entries(
    filename: str,
    selected: list[dict],
    *,
    job: dict | None = None,
    is_auto: bool = False,
    db_path: str | None = None,
) -> dict:
    from src.ai_handler import download_all_images, get_ai_analysis, send_ntfy_notification

    succeeded = 0
    still_failed = 0
    notified = 0
    consecutive_failures = 0
    stopped_reason = ""
    total = len(selected)
    task_names = {e["task_name"] for e in selected if e.get("task_name")}
    tag = "[自动重分析]" if is_auto else "[重新分析]"

    start_msg = (
        f"{tag} 共 {total} 条失败记录待重分析（后台持续执行，可自由切换页面）"
        if job is not None
        else f"{tag} 共 {total} 条失败记录待重分析"
    )
    print(f"{tag} {filename}: {start_msg.replace(f'{tag} ', '')}", flush=True)
    for task_name in task_names:
        _append_task_log(task_name, start_msg, db_path)

    for index, entry in enumerate(selected, start=1):
        if job is not None and job.get("stop_requested"):
            stopped_reason = "已手动停止"
            _log_reanalyze(
                task_names,
                f"{tag} 收到手动停止信号，已完成 {index - 1}/{total} 条",
                db_path,
            )
            break

        record = entry["record"]
        item = record.get("商品信息", {}) or {}
        title = str(item.get("商品标题", ""))[:40]
        if job is not None:
            job["current_title"] = title

        prompt_text = resolve_prompt(entry["task_name"], db_path)
        image_urls = item.get("商品图片列表", []) or []
        image_paths: list[str] = []
        try:
            if image_urls:
                image_paths = await download_all_images(
                    str(item.get("商品ID", "reanalyze")),
                    image_urls,
                    entry["task_name"] or "reanalyze",
                )
            analysis = await get_ai_analysis(record, image_paths, prompt_text)
            if not analysis:
                raise ValueError("AI analysis returned None after retries.")
            analysis.setdefault("analysis_source", "ai")
            analysis.setdefault("keyword_hit_count", 0)
        except Exception as exc:
            analysis = {
                "analysis_source": "ai",
                "is_recommended": False,
                "reason": f"AI分析异常: {exc}",
                "error": str(exc),
                "keyword_hit_count": 0,
            }
        finally:
            for path in image_paths:
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except OSError:
                    pass

        is_success = store.derive_analysis_status(analysis) == "success"
        if is_success:
            record.pop("auto_reanalyze_attempts", None)
            record.pop("auto_reanalyze_last_at", None)
        elif is_auto:
            record["auto_reanalyze_attempts"] = int(record.get("auto_reanalyze_attempts") or 0) + 1
            record["auto_reanalyze_last_at"] = datetime.now().isoformat()

        _update_record(entry["row_id"], record, analysis, db_path)
        if is_success:
            succeeded += 1
            consecutive_failures = 0
            verdict = "推荐" if analysis.get("is_recommended") else "不推荐"
            line = f"{tag} ({index}/{total}) 成功({verdict}): {title}"
            print(line, flush=True)
            _append_task_log(entry["task_name"], line, db_path)
            if analysis.get("is_recommended"):
                try:
                    await send_ntfy_notification(item, analysis.get("reason", "无"))
                    notified += 1
                except Exception:
                    pass
        else:
            still_failed += 1
            consecutive_failures += 1
            attempt_suffix = (
                f"（自动重试第 {record.get('auto_reanalyze_attempts')} 次）"
                if is_auto
                else ""
            )
            line = (
                f"{tag} ({index}/{total}) 仍失败{attempt_suffix}: {title} - "
                f"{analysis.get('reason', '')}"
            )
            print(line, flush=True)
            _append_task_log(entry["task_name"], line, db_path)

        if job is not None:
            job["done"] = index
            job["succeeded"] = succeeded
            job["still_failed"] = still_failed
            job["notified"] = notified
            job["remaining_failed"] = failed_count(filename, db_path)

        if job is not None and consecutive_failures >= _CONSECUTIVE_FAIL_STOP_THRESHOLD:
            stopped_reason = f"连续 {_CONSECUTIVE_FAIL_STOP_THRESHOLD} 条失败，自动停止避免无效重试"
            _log_reanalyze(task_names, f"{tag} {stopped_reason}", db_path)
            break

    rem = failed_count(filename, db_path)
    suffix = f"（{stopped_reason}）" if stopped_reason else ""
    summary_line = (
        f"{tag} 完成{suffix}: 成功 {succeeded}, 仍失败 {still_failed}, "
        f"补发通知 {notified}, 库内剩余失败 {rem}"
    )
    print(f"{tag} {filename} {summary_line.replace(f'{tag} ', '')}", flush=True)
    for task_name in task_names:
        _append_task_log(task_name, summary_line, db_path)

    if job is not None:
        job["running"] = False
        job["current_title"] = ""
        job["finished_at"] = datetime.now().isoformat()
        job["remaining_failed"] = rem
        job["status"] = "stopped" if stopped_reason else "completed"
        job["message"] = stopped_reason or "后台重新分析已完成"

    return {
        "filename": filename,
        "selected": total,
        "succeeded": succeeded,
        "still_failed": still_failed,
        "notified": notified,
        "remaining_failed": rem,
    }


async def start_reanalyze_background(
    filename: str,
    limit: int = 200,
    db_path: str | None = None,
    *,
    selected_override: list[dict] | None = None,
    is_auto: bool = False,
) -> dict:
    """在后端异步启动批量重分析任务，立即返回状态；切换/关闭网页不中断。"""
    if _is_job_running(filename):
        status = get_reanalyze_status(filename, db_path)
        status["already_running"] = True
        return status

    selected = (
        selected_override
        if selected_override is not None
        else select_failed_records(filename, limit=limit, db_path=db_path)
    )
    total = len(selected)
    if total == 0:
        _REANALYZE_JOBS[filename] = {
            "filename": filename,
            "running": False,
            "stop_requested": False,
            "status": "completed",
            "total": 0,
            "done": 0,
            "succeeded": 0,
            "still_failed": 0,
            "notified": 0,
            "remaining_failed": failed_count(filename, db_path),
            "current_title": "",
            "started_at": datetime.now().isoformat(),
            "finished_at": datetime.now().isoformat(),
            "message": "没有待重新分析的失败记录",
        }
        return {**get_reanalyze_status(filename, db_path), "already_running": False}

    job = {
        "filename": filename,
        "running": True,
        "stop_requested": False,
        "status": "running",
        "is_auto": is_auto,
        "total": total,
        "done": 0,
        "succeeded": 0,
        "still_failed": 0,
        "notified": 0,
        "remaining_failed": failed_count(filename, db_path),
        "current_title": "",
        "started_at": datetime.now().isoformat(),
        "finished_at": None,
        "message": f"已在后台启动，共 {total} 条待处理",
    }
    _REANALYZE_JOBS[filename] = job

    async def _runner() -> None:
        try:
            await _run_reanalyze_entries(
                filename, selected, job=job, is_auto=is_auto, db_path=db_path
            )
        except Exception as exc:
            job["running"] = False
            job["status"] = "failed"
            job["finished_at"] = datetime.now().isoformat()
            job["message"] = f"后台重分析异常: {exc}"
            print(f"[重新分析] {filename} 后台异常: {exc}", flush=True)

    _REANALYZE_TASKS[filename] = asyncio.create_task(_runner())
    return {**get_reanalyze_status(filename, db_path), "already_running": False}


async def reanalyze_failed(filename: str, limit: int = 20,
                           db_path: str | None = None) -> dict:
    """顺序重分析失败记录（同步版本，供脚本/单测或显式同步请求使用）。"""
    selected = select_failed_records(filename, limit=limit, db_path=db_path)
    return await _run_reanalyze_entries(filename, selected, job=None, db_path=db_path)


async def reanalyze_single_item(
    filename: str,
    item_id: str,
    db_path: str | None = None,
) -> dict:
    """对结果集中的单条商品重新下载图片并调用 AI 重新分析。"""
    from src.ai_handler import download_all_images, get_ai_analysis, send_ntfy_notification

    store.ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, task_name, raw_json FROM result_items
            WHERE result_filename = ? AND item_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (filename, str(item_id)),
        ).fetchone()
    if row is None:
        raise LookupError("未找到该商品记录")

    record = json.loads(row["raw_json"])
    task_name = str(row["task_name"] or "")
    item = record.get("商品信息", {}) or {}
    prompt_text = resolve_prompt(task_name, db_path)
    image_urls = item.get("商品图片列表", []) or []
    image_paths: list[str] = []
    notified = False
    try:
        if image_urls:
            image_paths = await download_all_images(
                str(item.get("商品ID", item_id)),
                image_urls,
                task_name or "reanalyze",
            )
        analysis = await get_ai_analysis(record, image_paths, prompt_text)
        if not analysis:
            raise ValueError("AI analysis returned None after retries.")
        analysis.setdefault("analysis_source", "ai")
        analysis.setdefault("keyword_hit_count", 0)
    except Exception as exc:
        analysis = {
            "analysis_source": "ai",
            "is_recommended": False,
            "reason": f"AI分析异常: {exc}",
            "error": str(exc),
            "keyword_hit_count": 0,
        }
    finally:
        for path in image_paths:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass

    _update_record(int(row["id"]), record, analysis, db_path)
    status = store.derive_analysis_status(analysis)
    title = str(item.get("商品标题", ""))[:40]
    if status == "success":
        print(f"[单条重分析] 成功: {title}", flush=True)
        _append_task_log(task_name, f"[单条重分析] 成功: {title}", db_path)
        if analysis.get("is_recommended"):
            try:
                await send_ntfy_notification(item, analysis.get("reason", "无"))
                notified = True
            except Exception:
                pass
    else:
        print(f"[单条重分析] 失败: {title} - {analysis.get('reason', '')}", flush=True)
        _append_task_log(
            task_name,
            f"[单条重分析] 失败: {title} - {analysis.get('reason', '')}",
            db_path,
        )

    return {
        "filename": filename,
        "item_id": str(item_id),
        "status": status,
        "is_recommended": bool(analysis.get("is_recommended")),
        "reason": str(analysis.get("reason") or ""),
        "notified": notified,
    }
