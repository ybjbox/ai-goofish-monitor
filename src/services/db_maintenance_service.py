"""
数据库空间体检、一键压缩与安全预览清理服务（fork 独立模块）。

- 体检：统计总文件大小、有效数据大小、可回收空白空洞大小、商品与快照行数。
- 压缩：执行 WAL checkpoint + VACUUM，仅回收已删除记录留下的空白空洞，不删任何有效数据。
- 清理：严格实行「先预览清单 → 用户逐条勾选/剔除 → 仅按精确 ID 删除」两步机制。
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from src.infrastructure.persistence.sqlite_connection import (
    get_database_path,
    sqlite_connection,
)
from src.services.exclude_keywords_service import (
    evaluate_pre_filter,
    get_task_exclude_rule,
    resolve_task_name_for_result_file,
)
from src.services.result_blacklist_service import normalize_blacklist_keywords


def _get_logs_summary(logs_dir: str = "logs") -> tuple[float, int]:
    """统计任务日志文件（logs/*.log）总体积（MB）与数量。"""
    if not logs_dir or not os.path.isdir(logs_dir):
        return 0.0, 0
    total_bytes = 0
    count = 0
    try:
        for entry in os.scandir(logs_dir):
            if entry.is_file() and entry.name.endswith(".log"):
                total_bytes += entry.stat().st_size
                count += 1
    except OSError:
        pass
    return round(total_bytes / (1024 * 1024), 2), count


def get_db_stats(db_path: str | None = None, logs_dir: str = "logs") -> dict[str, Any]:
    path = db_path or get_database_path()
    file_bytes = os.path.getsize(path) if os.path.exists(path) else 0
    wal_path = f"{path}-wal"
    wal_bytes = os.path.getsize(wal_path) if os.path.exists(wal_path) else 0

    with sqlite_connection(db_path) as conn:
        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0] or 4096)
        page_count = int(conn.execute("PRAGMA page_count").fetchone()[0] or 0)
        freelist_count = int(conn.execute("PRAGMA freelist_count").fetchone()[0] or 0)

        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        result_items_count = 0
        recommended_count = 0
        price_snapshots_count = 0
        snapshots_size_mb: float | None = None
        if "result_items" in tables:
            row = conn.execute(
                "SELECT COUNT(1), COALESCE(SUM(CASE WHEN is_recommended = 1 THEN 1 ELSE 0 END), 0)"
                " FROM result_items"
            ).fetchone()
            result_items_count = int(row[0] or 0)
            recommended_count = int(row[1] or 0)
        if "price_snapshots" in tables:
            price_snapshots_count = int(
                conn.execute("SELECT COUNT(1) FROM price_snapshots").fetchone()[0] or 0
            )
            try:
                snap_bytes = conn.execute(
                    """
                    SELECT COALESCE(SUM(pgsize), 0) FROM dbstat
                    WHERE name = 'price_snapshots'
                       OR name LIKE 'idx_snapshots_%'
                       OR name LIKE 'sqlite_autoindex_price_snapshots%'
                    """
                ).fetchone()[0]
                snapshots_size_mb = round(int(snap_bytes or 0) / (1024 * 1024), 2)
            except sqlite3.Error:
                snapshots_size_mb = None

    logs_total_mb, logs_file_count = _get_logs_summary(logs_dir)
    reclaimable_bytes = freelist_count * page_size
    used_bytes = max(0, page_count * page_size - reclaimable_bytes)
    mb = 1024 * 1024
    return {
        "db_path": path,
        "file_size_mb": round(file_bytes / mb, 2),
        "wal_size_mb": round(wal_bytes / mb, 2),
        "used_size_mb": round(used_bytes / mb, 2),
        "reclaimable_mb": round(reclaimable_bytes / mb, 2),
        "result_items_count": result_items_count,
        "recommended_count": recommended_count,
        "price_snapshots_count": price_snapshots_count,
        "snapshots_size_mb": snapshots_size_mb,
        "logs_total_mb": logs_total_mb,
        "logs_file_count": logs_file_count,
    }


def compact_database(db_path: str | None = None) -> dict[str, Any]:
    """压缩数据库文件，回收已删除数据留下的空白空洞（不删除任何有效数据）。"""
    path = db_path or get_database_path()
    before = get_db_stats(path)

    # VACUUM 不能在事务中执行，使用 isolation_level=None（autocommit）独立连接
    conn = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()

    after = get_db_stats(path)
    saved_mb = round(max(0.0, before["file_size_mb"] - after["file_size_mb"]), 2)
    return {
        "before_mb": before["file_size_mb"],
        "after_mb": after["file_size_mb"],
        "saved_mb": saved_mb,
        "stats": after,
    }


def preview_cleanup_by_exclude_keywords(
    filename: str,
    keywords: list[str] | None = None,
    db_path: str | None = None,
    *,
    include_keywords: list[str] | None = None,
    include_enabled: bool | None = None,
    exclude_enabled: bool | None = None,
) -> dict[str, Any]:
    """扫描结果集中命中排除词或未命中必含词的已入库商品，返回待确认预览清单（纯只读）。"""
    task_name = resolve_task_name_for_result_file(filename, db_path)
    saved_rule = get_task_exclude_rule(task_name, db_path)
    effective_keywords = (
        saved_rule["keywords"] if keywords is None else normalize_blacklist_keywords(keywords)
    )
    effective_include = (
        saved_rule["include_keywords"]
        if include_keywords is None
        else normalize_blacklist_keywords(include_keywords)
    )
    effective_exclude_enabled = saved_rule["enabled"] if exclude_enabled is None else bool(exclude_enabled)
    effective_include_enabled = (
        saved_rule["include_enabled"] if include_enabled is None else bool(include_enabled)
    )
    eval_rule = {
        "enabled": effective_exclude_enabled,
        "keywords": effective_keywords,
        "include_enabled": effective_include_enabled,
        "include_keywords": effective_include,
    }

    if not (eval_rule["enabled"] and eval_rule["keywords"]) and not (
        eval_rule["include_enabled"] and eval_rule["include_keywords"]
    ):
        return {
            "filename": filename,
            "task_name": task_name,
            "keywords_used": effective_keywords,
            "include_keywords_used": effective_include,
            "total_matched": 0,
            "recommended_matched": 0,
            "items": [],
        }

    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, item_id, task_name, title, price_display, crawl_time,
                   is_recommended, raw_json
            FROM result_items
            WHERE result_filename = ?
            ORDER BY id DESC
            """,
            (filename,),
        ).fetchall()

    matched_items: list[dict[str, Any]] = []
    rec_count = 0
    for row in rows:
        title = str(row["title"] or "").strip()
        desc = ""
        try:
            raw = json.loads(row["raw_json"] or "{}")
            item_info = raw.get("商品信息") or {}
            if not title:
                title = str(item_info.get("商品标题") or "").strip()
            desc = str(item_info.get("商品描述") or "").strip()
        except json.JSONDecodeError:
            pass
        block_reason = evaluate_pre_filter(f"{title} {desc}", eval_rule)
        if not block_reason:
            continue
        is_rec = bool(row["is_recommended"])
        if is_rec:
            rec_count += 1
        matched_items.append(
            {
                "row_id": int(row["id"]),
                "item_id": str(row["item_id"] or ""),
                "result_filename": filename,
                "task_name": str(row["task_name"] or task_name),
                "title": title[:100] or "(无标题)",
                "price_display": str(row["price_display"] or ""),
                "crawl_time": str(row["crawl_time"] or ""),
                "is_recommended": is_rec,
                "reason_tag": block_reason,
            }
        )

    # 未推荐排在前面，已推荐排在后面方便重点核对
    matched_items.sort(key=lambda x: (x["is_recommended"], -x["row_id"]))
    return {
        "filename": filename,
        "task_name": task_name,
        "keywords_used": effective_keywords,
        "include_keywords_used": effective_include,
        "total_matched": len(matched_items),
        "recommended_matched": rec_count,
        "items": matched_items,
    }


def preview_cleanup_by_age(
    days: int = 30,
    include_recommended: bool = False,
    filename: str | None = None,
    limit: int = 500,
    db_path: str | None = None,
) -> dict[str, Any]:
    """按保留天数扫描过期历史记录，返回待确认预览清单（纯只读）。"""
    safe_days = max(1, int(days))
    cutoff = (datetime.now() - timedelta(days=safe_days)).isoformat()

    conditions = ["crawl_time < ?"]
    params: list[Any] = [cutoff]
    if not include_recommended:
        conditions.append("is_recommended = 0")
    if filename:
        conditions.append("result_filename = ?")
        params.append(filename)

    where_sql = " AND ".join(conditions)
    with sqlite_connection(db_path) as conn:
        total_row = conn.execute(
            f"SELECT COUNT(1) FROM result_items WHERE {where_sql}",
            tuple(params),
        ).fetchone()
        total_matched = int(total_row[0] or 0)

        rows = conn.execute(
            f"""
            SELECT id, item_id, result_filename, task_name, title, price_display,
                   crawl_time, is_recommended
            FROM result_items
            WHERE {where_sql}
            ORDER BY crawl_time ASC, id ASC
            LIMIT ?
            """,
            tuple(params) + (max(1, min(limit, 1000)),),
        ).fetchall()

    items: list[dict[str, Any]] = []
    rec_count = 0
    for row in rows:
        is_rec = bool(row["is_recommended"])
        if is_rec:
            rec_count += 1
        items.append(
            {
                "row_id": int(row["id"]),
                "item_id": str(row["item_id"] or ""),
                "result_filename": str(row["result_filename"] or ""),
                "task_name": str(row["task_name"] or ""),
                "title": str(row["title"] or "(无标题)")[:100],
                "price_display": str(row["price_display"] or ""),
                "crawl_time": str(row["crawl_time"] or ""),
                "is_recommended": is_rec,
                "reason_tag": f"超过 {safe_days} 天",
            }
        )

    return {
        "days": safe_days,
        "cutoff": cutoff,
        "include_recommended": include_recommended,
        "total_matched": total_matched,
        "preview_count": len(items),
        "recommended_matched": rec_count,
        "items": items,
    }


def delete_result_items_by_ids(
    row_ids: list[int],
    compact_after: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """严格按用户最终勾选确认的精确主键 row_id 列表删除记录。"""
    clean_ids = sorted({int(x) for x in row_ids if int(x) > 0})
    if not clean_ids:
        return {"deleted_count": 0, "compacted": False, "stats": get_db_stats(db_path)}

    deleted = 0
    with sqlite_connection(db_path) as conn:
        # 分批删除避免超过 SQLite 999 变量上限
        chunk_size = 400
        for i in range(0, len(clean_ids), chunk_size):
            batch = clean_ids[i : i + chunk_size]
            placeholders = ",".join("?" for _ in batch)
            cur = conn.execute(
                f"DELETE FROM result_items WHERE id IN ({placeholders})",
                tuple(batch),
            )
            deleted += int(cur.rowcount or 0)
        conn.commit()

    compact_info = None
    if compact_after and deleted > 0:
        compact_info = compact_database(db_path)

    return {
        "deleted_count": deleted,
        "compacted": bool(compact_info),
        "compact_info": compact_info,
        "stats": compact_info["stats"] if compact_info else get_db_stats(db_path),
    }


def delete_single_result_item(
    filename: str,
    item_id: str,
    db_path: str | None = None,
) -> bool:
    """按结果文件名 + 商品 ID 删除单条记录。"""
    with sqlite_connection(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM result_items WHERE result_filename = ? AND item_id = ?",
            (filename, str(item_id)),
        )
        conn.commit()
        return int(cur.rowcount or 0) > 0


def cleanup_old_price_snapshots(
    keep_days: int = 14,
    compact_after: bool = False,
    db_path: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """清理早于 keep_days 天的旧价格走势快照（不影响 result_items 商品与推荐记录）。"""
    safe_days = max(1, int(keep_days))
    ref_now = now or datetime.now()
    cutoff = (ref_now - timedelta(days=safe_days)).isoformat()

    deleted = 0
    with sqlite_connection(db_path) as conn:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='price_snapshots'"
        ).fetchone()
        if has_table:
            cur = conn.execute(
                "DELETE FROM price_snapshots WHERE snapshot_time < ?",
                (cutoff,),
            )
            deleted = int(cur.rowcount or 0)
            conn.commit()

    compact_info = None
    if compact_after and deleted > 0:
        compact_info = compact_database(db_path)

    return {
        "keep_days": safe_days,
        "cutoff": cutoff,
        "deleted_count": deleted,
        "compacted": bool(compact_info),
        "compact_info": compact_info,
        "stats": compact_info["stats"] if compact_info else get_db_stats(db_path),
    }


def trim_oversized_task_logs(
    max_mb: float = 5.0,
    keep_mb: float = 2.0,
    logs_dir: str = "logs",
) -> dict[str, Any]:
    """将超过 max_mb 的任务日志文件（logs/*.log）按行边界截断，只保留最新约 keep_mb 内容。"""
    max_bytes = max(1024 * 64, int(float(max_mb) * 1024 * 1024))
    keep_bytes = max(1024 * 32, min(max_bytes // 2, int(float(keep_mb) * 1024 * 1024)))
    trimmed_files: list[dict[str, Any]] = []
    total_reclaimed_bytes = 0

    if not logs_dir or not os.path.isdir(logs_dir):
        return {"trimmed_files": [], "trimmed_count": 0, "reclaimed_mb": 0.0}

    for entry in sorted(os.scandir(logs_dir), key=lambda e: e.name):
        if not entry.is_file() or not entry.name.endswith(".log"):
            continue
        try:
            orig_size = entry.stat().st_size
            if orig_size <= max_bytes:
                continue
            with open(entry.path, "rb") as fh:
                fh.seek(max(0, orig_size - keep_bytes))
                tail = fh.read()
            # 对齐到下一行开头，避免半截乱码
            nl = tail.find(b"\n")
            if nl != -1 and nl + 1 < len(tail):
                tail = tail[nl + 1 :]
            notice = (
                f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] "
                f"[日志自动瘦身] 原日志超过 {max_mb:g} MB，已保留最新约 {round(len(tail)/1024/1024, 2)} MB。\n"
            ).encode("utf-8")
            tmp_path = f"{entry.path}.trim.tmp"
            with open(tmp_path, "wb") as out:
                out.write(notice)
                out.write(tail)
            os.replace(tmp_path, entry.path)
            new_size = os.path.getsize(entry.path)
            saved = max(0, orig_size - new_size)
            total_reclaimed_bytes += saved
            trimmed_files.append({
                "file": entry.name,
                "before_mb": round(orig_size / (1024 * 1024), 2),
                "after_mb": round(new_size / (1024 * 1024), 2),
            })
        except OSError:
            continue

    return {
        "trimmed_files": trimmed_files,
        "trimmed_count": len(trimmed_files),
        "reclaimed_mb": round(total_reclaimed_bytes / (1024 * 1024), 2),
    }
