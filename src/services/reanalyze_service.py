"""
失败商品重新分析（fork 新增模块）。

上游把 AI 分析失败的记录也存库并按链接去重，永远不会重试。
这里按 analysis_status='failed' 选出记录，用存档的商品信息和
图片 URL 重新分析，成功后更新原记录并补发通知。
prompt 按任务名从任务配置查，任务已删则用默认 prompt。
"""
from __future__ import annotations

import json
import os

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services import ai_rate_store as store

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


async def reanalyze_failed(filename: str, limit: int = 20,
                           db_path: str | None = None) -> dict:
    """顺序重分析失败记录（限流器在 AI 调用层统一治理）。"""
    from src.ai_handler import download_all_images, get_ai_analysis, send_ntfy_notification

    selected = select_failed_records(filename, limit=limit, db_path=db_path)
    succeeded = 0
    still_failed = 0
    notified = 0
    total = len(selected)
    print(f"[重新分析] {filename}: 共 {total} 条失败记录待重分析", flush=True)
    for task_name in {e["task_name"] for e in selected}:
        _append_task_log(task_name, f"[重新分析] 共 {total} 条失败记录待重分析", db_path)
    for index, entry in enumerate(selected, start=1):
        record = entry["record"]
        item = record.get("商品信息", {}) or {}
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
        _update_record(entry["row_id"], record, analysis, db_path)
        title = str(item.get("商品标题", ""))[:40]
        if store.derive_analysis_status(analysis) == "success":
            print(f"[重新分析] ({index}/{total}) 成功: {title}", flush=True)
            _append_task_log(entry["task_name"],
                             f"[重新分析] ({index}/{total}) 成功: {title}", db_path)
            succeeded += 1
            if analysis.get("is_recommended"):
                try:
                    await send_ntfy_notification(item, analysis.get("reason", "无"))
                    notified += 1
                except Exception:
                    pass
        else:
            still_failed += 1
            print(f"[重新分析] ({index}/{total}) 仍失败: {title} - {analysis.get('reason', '')}",
                  flush=True)
            _append_task_log(entry["task_name"],
                             f"[重新分析] ({index}/{total}) 仍失败: {title} - "
                             f"{analysis.get('reason', '')}", db_path)
    print(f"[重新分析] {filename} 完成: 成功 {succeeded}, 仍失败 {still_failed}, "
          f"补发通知 {notified}", flush=True)
    for task_name in {e["task_name"] for e in selected}:
        _append_task_log(task_name,
                         f"[重新分析] 完成: 成功 {succeeded}, 仍失败 {still_failed}, "
                         f"补发通知 {notified}", db_path)
    return {
        "filename": filename,
        "selected": len(selected),
        "succeeded": succeeded,
        "still_failed": still_failed,
        "notified": notified,
        "remaining_failed": failed_count(filename, db_path),
    }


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
