"""
AI 限速 / 多模型配置的 SQLite 存储层（fork 新增模块）。

上游没有通用设置表，预设、生效参数、每日计数、令牌桶状态、
多模型列表都存这里的新表，避免改动上游 schema 定义文件。
所有表都是 CREATE TABLE IF NOT EXISTS 追加式创建。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import date

from src.infrastructure.persistence.sqlite_connection import sqlite_connection

_LOCK = threading.Lock()
_SCHEMA_READY: set[str] = set()

# 内置平台预设（免费层）：rpm/tpm/daily_limit 为 0 表示不限。
BUILTIN_PRESETS = (
    # name, rpm, tpm, concurrency, max_images, retry_base_delay, daily_limit
    ("智谱免费", 20, 0, 1, 10, 5.0, 0),
    ("Agnes AI", 9, 0, 2, 10, 5.0, 0),
    ("Groq免费", 10, 7000, 1, 3, 5.0, 100),
    ("Gemini免费", 15, 250000, 2, 10, 5.0, 500),
    ("OpenRouter免费", 20, 0, 2, 10, 5.0, 50),
)

PRESET_FIELDS = (
    "name", "rpm", "tpm", "concurrency", "max_images",
    "retry_base_delay", "daily_limit",
)

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS ai_rate_presets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        rpm INTEGER NOT NULL DEFAULT 0,
        tpm INTEGER NOT NULL DEFAULT 0,
        concurrency INTEGER NOT NULL DEFAULT 1,
        max_images INTEGER NOT NULL DEFAULT 10,
        retry_base_delay REAL NOT NULL DEFAULT 5,
        daily_limit INTEGER NOT NULL DEFAULT 0,
        is_builtin INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_rate_settings (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        rpm INTEGER NOT NULL DEFAULT 0,
        tpm INTEGER NOT NULL DEFAULT 0,
        concurrency INTEGER NOT NULL DEFAULT 1,
        max_images INTEGER NOT NULL DEFAULT 10,
        retry_base_delay REAL NOT NULL DEFAULT 5,
        daily_limit INTEGER NOT NULL DEFAULT 0,
        queue_timeout_seconds REAL NOT NULL DEFAULT 300,
        active_preset_id INTEGER,
        fallback_to_env INTEGER NOT NULL DEFAULT 0,
        slim_ai_payload INTEGER NOT NULL DEFAULT 1,
        task_queue_enabled INTEGER NOT NULL DEFAULT 1,
        max_concurrent_tasks INTEGER NOT NULL DEFAULT 1,
        task_cooldown_min_seconds INTEGER NOT NULL DEFAULT 30,
        task_cooldown_max_seconds INTEGER NOT NULL DEFAULT 90,
        cron_jitter_seconds INTEGER NOT NULL DEFAULT 60,
        max_items_per_run INTEGER NOT NULL DEFAULT 20,
        price_drop_reeval_enabled INTEGER NOT NULL DEFAULT 1,
        price_drop_min_amount REAL NOT NULL DEFAULT 10.0,
        price_drop_min_percent REAL NOT NULL DEFAULT 2.0,
        auto_reanalyze_enabled INTEGER NOT NULL DEFAULT 1,
        auto_reanalyze_interval_minutes INTEGER NOT NULL DEFAULT 30,
        auto_reanalyze_max_retries INTEGER NOT NULL DEFAULT 3,
        auto_reanalyze_batch_limit INTEGER NOT NULL DEFAULT 20,
        snapshot_auto_cleanup_enabled INTEGER NOT NULL DEFAULT 1,
        snapshot_retention_days INTEGER NOT NULL DEFAULT 14,
        log_auto_trim_enabled INTEGER NOT NULL DEFAULT 1,
        log_max_size_mb INTEGER NOT NULL DEFAULT 5
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_daily_counts (
        day TEXT NOT NULL,
        model_key TEXT NOT NULL,
        count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, model_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_rate_buckets (
        model_key TEXT PRIMARY KEY,
        rpm_tokens REAL NOT NULL,
        tpm_tokens REAL NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_rate_slots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        model_key TEXT NOT NULL,
        acquired_at REAL NOT NULL,
        expires_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_models (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL DEFAULT '',
        api_key TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL,
        preset_id INTEGER,
        priority INTEGER NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1,
        cooldown_until REAL NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_rate_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)

BUILTIN_PRESETS_SEED_KEY = "builtin_presets_seeded"
BUILTIN_PRESETS_SEED_VERSION = "v2"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def env_default_settings() -> dict:
    """生效参数的 env 默认值（DB 无记录时使用）。"""
    return {
        "rpm": _env_int("AI_RPM_LIMIT", 0),
        "tpm": _env_int("AI_TPM_LIMIT", 0),
        "concurrency": max(1, _env_int("AI_GLOBAL_CONCURRENCY", 1)),
        "max_images": max(1, _env_int("AI_MAX_IMAGES", 10)),
        "retry_base_delay": _env_float("AI_RETRY_BASE_DELAY_SECONDS", 5.0),
        "daily_limit": _env_int("AI_DAILY_LIMIT", 0),
        "queue_timeout_seconds": _env_float("AI_QUEUE_TIMEOUT_SECONDS", 300.0),
        "active_preset_id": None,
        "fallback_to_env": _env_bool("AI_FALLBACK_TO_ENV", False),
        "slim_ai_payload": _env_bool("AI_SLIM_PAYLOAD", True),
        "task_queue_enabled": _env_bool("TASK_QUEUE_ENABLED", True),
        "max_concurrent_tasks": max(1, _env_int("TASK_MAX_CONCURRENT", 1)),
        "task_cooldown_min_seconds": max(0, _env_int("TASK_COOLDOWN_MIN_SECONDS", 30)),
        "task_cooldown_max_seconds": max(0, _env_int("TASK_COOLDOWN_MAX_SECONDS", 90)),
        "cron_jitter_seconds": max(0, _env_int("TASK_CRON_JITTER_SECONDS", 60)),
        "max_items_per_run": max(0, _env_int("TASK_MAX_ITEMS_PER_RUN", 20)),
        "price_drop_reeval_enabled": _env_bool("PRICE_DROP_REEVAL_ENABLED", True),
        "price_drop_min_amount": max(0.0, _env_float("PRICE_DROP_MIN_AMOUNT", 10.0)),
        "price_drop_min_percent": max(0.0, _env_float("PRICE_DROP_MIN_PERCENT", 2.0)),
        "auto_reanalyze_enabled": _env_bool("AUTO_REANALYZE_ENABLED", True),
        "auto_reanalyze_interval_minutes": max(5, _env_int("AUTO_REANALYZE_INTERVAL_MINUTES", 30)),
        "auto_reanalyze_max_retries": max(1, _env_int("AUTO_REANALYZE_MAX_RETRIES", 3)),
        "auto_reanalyze_batch_limit": max(1, _env_int("AUTO_REANALYZE_BATCH_LIMIT", 20)),
        "snapshot_auto_cleanup_enabled": _env_bool("SNAPSHOT_AUTO_CLEANUP_ENABLED", True),
        "snapshot_retention_days": max(1, _env_int("SNAPSHOT_RETENTION_DAYS", 14)),
        "log_auto_trim_enabled": _env_bool("LOG_AUTO_TRIM_ENABLED", True),
        "log_max_size_mb": max(1, _env_int("LOG_MAX_SIZE_MB", 5)),
    }


def _migrate_rate_settings(conn) -> None:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(ai_rate_settings)").fetchall()]
    if not cols:
        return
    migrations = (
        ("fallback_to_env", "INTEGER NOT NULL DEFAULT 0"),
        ("slim_ai_payload", "INTEGER NOT NULL DEFAULT 1"),
        ("task_queue_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("max_concurrent_tasks", "INTEGER NOT NULL DEFAULT 1"),
        ("task_cooldown_min_seconds", "INTEGER NOT NULL DEFAULT 30"),
        ("task_cooldown_max_seconds", "INTEGER NOT NULL DEFAULT 90"),
        ("cron_jitter_seconds", "INTEGER NOT NULL DEFAULT 60"),
        ("max_items_per_run", "INTEGER NOT NULL DEFAULT 20"),
        ("price_drop_reeval_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("price_drop_min_amount", "REAL NOT NULL DEFAULT 10.0"),
        ("price_drop_min_percent", "REAL NOT NULL DEFAULT 2.0"),
        ("auto_reanalyze_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("auto_reanalyze_interval_minutes", "INTEGER NOT NULL DEFAULT 30"),
        ("auto_reanalyze_max_retries", "INTEGER NOT NULL DEFAULT 3"),
        ("auto_reanalyze_batch_limit", "INTEGER NOT NULL DEFAULT 20"),
        ("snapshot_auto_cleanup_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("snapshot_retention_days", "INTEGER NOT NULL DEFAULT 14"),
        ("log_auto_trim_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("log_max_size_mb", "INTEGER NOT NULL DEFAULT 5"),
    )
    for col_name, col_def in migrations:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE ai_rate_settings ADD COLUMN {col_name} {col_def}")


def ensure_schema(db_path: str | None = None) -> None:
    """幂等建表 + analysis_status 迁移 + 内置预设种子。"""
    from src.infrastructure.persistence.sqlite_connection import get_database_path

    from pathlib import Path

    path = str(Path(db_path or get_database_path()).resolve())
    with _LOCK:
        if path in _SCHEMA_READY:
            return
        with sqlite_connection(db_path) as conn:
            for statement in _SCHEMA:
                conn.execute(statement)
            _migrate_rate_settings(conn)
            _migrate_analysis_status(conn)
            _seed_builtin_presets(conn)
            _seed_settings(conn)
            conn.commit()
        _SCHEMA_READY.add(path)


def derive_analysis_status(analysis: dict | None) -> str:
    """从 ai_analysis 内容推导 success/failed（老记录回填与新记录共用）。"""
    if not isinstance(analysis, dict) or not analysis:
        return "failed"
    if analysis.get("error"):
        return "failed"
    reason = str(analysis.get("reason") or "")
    markers = ("AI分析异常", "returned None", "daily limit", "跳过分析", "未配置AI prompt")
    if any(marker in reason for marker in markers):
        return "failed"
    return "success"


def _migrate_analysis_status(conn) -> None:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(result_items)").fetchall()]
    if not cols:
        return  # result_items 尚未由上游 bootstrap 创建
    if "analysis_status" not in cols:
        conn.execute(
            "ALTER TABLE result_items ADD COLUMN analysis_status TEXT"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_results_filename_analysis_status"
        " ON result_items(result_filename, analysis_status)"
    )
    rows = conn.execute(
        "SELECT id, raw_json FROM result_items WHERE analysis_status IS NULL"
    ).fetchall()
    for row in rows:
        try:
            record = json.loads(row["raw_json"])
            status = derive_analysis_status(record.get("ai_analysis"))
        except (json.JSONDecodeError, AttributeError):
            status = "failed"
        conn.execute(
            "UPDATE result_items SET analysis_status = ? WHERE id = ?",
            (status, row["id"]),
        )


def _seed_builtin_presets(conn) -> None:
    row = conn.execute(
        "SELECT value FROM ai_rate_meta WHERE key = ?",
        (BUILTIN_PRESETS_SEED_KEY,),
    ).fetchone()
    if row is not None and row["value"] == BUILTIN_PRESETS_SEED_VERSION:
        return
    for name, rpm, tpm, conc, max_images, delay, daily in BUILTIN_PRESETS:
        conn.execute(
            """
            INSERT OR IGNORE INTO ai_rate_presets
                (name, rpm, tpm, concurrency, max_images, retry_base_delay,
                 daily_limit, is_builtin)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (name, rpm, tpm, conc, max_images, delay, daily),
        )
    conn.execute(
        """
        INSERT INTO ai_rate_meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (BUILTIN_PRESETS_SEED_KEY, BUILTIN_PRESETS_SEED_VERSION),
    )


def _seed_settings(conn) -> None:
    row = conn.execute("SELECT id FROM ai_rate_settings WHERE id = 1").fetchone()
    if row is not None:
        return
    s = env_default_settings()
    conn.execute(
        """
        INSERT INTO ai_rate_settings
            (id, rpm, tpm, concurrency, max_images, retry_base_delay,
             daily_limit, queue_timeout_seconds, active_preset_id, fallback_to_env,
             slim_ai_payload, task_queue_enabled, max_concurrent_tasks,
             task_cooldown_min_seconds, task_cooldown_max_seconds, cron_jitter_seconds,
             max_items_per_run,
             price_drop_reeval_enabled, price_drop_min_amount, price_drop_min_percent,
             auto_reanalyze_enabled, auto_reanalyze_interval_minutes,
             auto_reanalyze_max_retries, auto_reanalyze_batch_limit,
             snapshot_auto_cleanup_enabled, snapshot_retention_days,
             log_auto_trim_enabled, log_max_size_mb)
        VALUES (1, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (s["rpm"], s["tpm"], s["concurrency"], s["max_images"],
         s["retry_base_delay"], s["daily_limit"], s["queue_timeout_seconds"],
         1 if s["fallback_to_env"] else 0,
         1 if s["slim_ai_payload"] else 0,
         1 if s["task_queue_enabled"] else 0,
         s["max_concurrent_tasks"],
         s["task_cooldown_min_seconds"],
         s["task_cooldown_max_seconds"],
         s["cron_jitter_seconds"],
         s["max_items_per_run"],
         1 if s["price_drop_reeval_enabled"] else 0,
         s["price_drop_min_amount"],
         s["price_drop_min_percent"],
         1 if s["auto_reanalyze_enabled"] else 0,
         s["auto_reanalyze_interval_minutes"],
         s["auto_reanalyze_max_retries"],
         s["auto_reanalyze_batch_limit"],
         1 if s["snapshot_auto_cleanup_enabled"] else 0,
         s["snapshot_retention_days"],
         1 if s["log_auto_trim_enabled"] else 0,
         s["log_max_size_mb"]),
    )


def _row_to_preset(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "rpm": row["rpm"],
        "tpm": row["tpm"],
        "concurrency": row["concurrency"],
        "max_images": row["max_images"],
        "retry_base_delay": row["retry_base_delay"],
        "daily_limit": row["daily_limit"],
        "is_builtin": bool(row["is_builtin"]),
    }


# ---------- 预设 CRUD ----------

def list_presets(db_path: str | None = None) -> list[dict]:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM ai_rate_presets ORDER BY is_builtin DESC, id"
        ).fetchall()
    return [_row_to_preset(r) for r in rows]


def get_preset(preset_id: int, db_path: str | None = None) -> dict | None:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM ai_rate_presets WHERE id = ?", (preset_id,)
        ).fetchone()
    return _row_to_preset(row) if row else None


def create_preset(data: dict, db_path: str | None = None) -> dict:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO ai_rate_presets
                (name, rpm, tpm, concurrency, max_images, retry_base_delay,
                 daily_limit, is_builtin)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (data["name"], data.get("rpm", 0), data.get("tpm", 0),
             max(1, data.get("concurrency", 1)), max(1, data.get("max_images", 10)),
             data.get("retry_base_delay", 5.0), data.get("daily_limit", 0)),
        )
        conn.commit()
        preset_id = cur.lastrowid
    return get_preset(preset_id, db_path)


def update_preset(preset_id: int, data: dict, db_path: str | None = None) -> dict | None:
    ensure_schema(db_path)
    fields = [f for f in PRESET_FIELDS if f in data]
    if not fields:
        return get_preset(preset_id, db_path)
    assignments = ", ".join(f"{f} = ?" for f in fields)
    with sqlite_connection(db_path) as conn:
        cur = conn.execute(
            f"UPDATE ai_rate_presets SET {assignments} WHERE id = ?",
            tuple(data[f] for f in fields) + (preset_id,),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    return get_preset(preset_id, db_path)


def delete_preset(preset_id: int, db_path: str | None = None) -> bool:
    """删除预设（内置与自定义均可删除），并清理模型与全局设置中的悬空引用。"""
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM ai_rate_presets WHERE id = ?",
            (preset_id,),
        )
        if cur.rowcount > 0:
            conn.execute(
                "UPDATE ai_models SET preset_id = NULL WHERE preset_id = ?",
                (preset_id,),
            )
            conn.execute(
                "UPDATE ai_rate_settings SET active_preset_id = NULL WHERE active_preset_id = ?",
                (preset_id,),
            )
        conn.commit()
        return cur.rowcount > 0


def reset_builtin_presets(db_path: str | None = None) -> list[dict]:
    """恢复全部内置预设（已删除的重新补回，已修改的重置为默认参数）。"""
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        for name, rpm, tpm, conc, max_images, delay, daily in BUILTIN_PRESETS:
            existing = conn.execute(
                "SELECT id FROM ai_rate_presets WHERE name = ?", (name,)
            ).fetchone()
            if existing is not None:
                conn.execute(
                    """
                    UPDATE ai_rate_presets
                    SET rpm = ?, tpm = ?, concurrency = ?, max_images = ?,
                        retry_base_delay = ?, daily_limit = ?, is_builtin = 1
                    WHERE id = ?
                    """,
                    (rpm, tpm, conc, max_images, delay, daily, existing["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO ai_rate_presets
                        (name, rpm, tpm, concurrency, max_images, retry_base_delay,
                         daily_limit, is_builtin)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (name, rpm, tpm, conc, max_images, delay, daily),
                )
        conn.commit()
    return list_presets(db_path)


# ---------- 生效参数 ----------

def get_settings(db_path: str | None = None) -> dict:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM ai_rate_settings WHERE id = 1").fetchone()
    if row is None:
        return env_default_settings()
    keys = row.keys()
    return {
        "rpm": row["rpm"],
        "tpm": row["tpm"],
        "concurrency": row["concurrency"],
        "max_images": row["max_images"],
        "retry_base_delay": row["retry_base_delay"],
        "daily_limit": row["daily_limit"],
        "queue_timeout_seconds": row["queue_timeout_seconds"],
        "active_preset_id": row["active_preset_id"],
        "fallback_to_env": bool(row["fallback_to_env"]) if "fallback_to_env" in keys else False,
        "slim_ai_payload": bool(row["slim_ai_payload"]) if "slim_ai_payload" in keys else True,
        "task_queue_enabled": bool(row["task_queue_enabled"]) if "task_queue_enabled" in keys else True,
        "max_concurrent_tasks": int(row["max_concurrent_tasks"]) if "max_concurrent_tasks" in keys else 1,
        "task_cooldown_min_seconds": int(row["task_cooldown_min_seconds"]) if "task_cooldown_min_seconds" in keys else 30,
        "task_cooldown_max_seconds": int(row["task_cooldown_max_seconds"]) if "task_cooldown_max_seconds" in keys else 90,
        "cron_jitter_seconds": int(row["cron_jitter_seconds"]) if "cron_jitter_seconds" in keys else 60,
        "max_items_per_run": int(row["max_items_per_run"]) if "max_items_per_run" in keys else 20,
        "price_drop_reeval_enabled": bool(row["price_drop_reeval_enabled"]) if "price_drop_reeval_enabled" in keys else True,
        "price_drop_min_amount": float(row["price_drop_min_amount"]) if "price_drop_min_amount" in keys else 10.0,
        "price_drop_min_percent": float(row["price_drop_min_percent"]) if "price_drop_min_percent" in keys else 2.0,
        "auto_reanalyze_enabled": bool(row["auto_reanalyze_enabled"]) if "auto_reanalyze_enabled" in keys else True,
        "auto_reanalyze_interval_minutes": int(row["auto_reanalyze_interval_minutes"]) if "auto_reanalyze_interval_minutes" in keys else 30,
        "auto_reanalyze_max_retries": int(row["auto_reanalyze_max_retries"]) if "auto_reanalyze_max_retries" in keys else 3,
        "auto_reanalyze_batch_limit": int(row["auto_reanalyze_batch_limit"]) if "auto_reanalyze_batch_limit" in keys else 20,
        "snapshot_auto_cleanup_enabled": bool(row["snapshot_auto_cleanup_enabled"]) if "snapshot_auto_cleanup_enabled" in keys else True,
        "snapshot_retention_days": int(row["snapshot_retention_days"]) if "snapshot_retention_days" in keys else 14,
        "log_auto_trim_enabled": bool(row["log_auto_trim_enabled"]) if "log_auto_trim_enabled" in keys else True,
        "log_max_size_mb": int(row["log_max_size_mb"]) if "log_max_size_mb" in keys else 5,
    }


def update_settings(data: dict, db_path: str | None = None) -> dict:
    ensure_schema(db_path)
    bool_fields = {
        "fallback_to_env",
        "slim_ai_payload",
        "task_queue_enabled",
        "price_drop_reeval_enabled",
        "auto_reanalyze_enabled",
        "snapshot_auto_cleanup_enabled",
        "log_auto_trim_enabled",
    }
    allowed = (
        "rpm", "tpm", "concurrency", "max_images", "retry_base_delay",
        "daily_limit", "queue_timeout_seconds", "active_preset_id",
        "fallback_to_env", "slim_ai_payload", "task_queue_enabled",
        "max_concurrent_tasks", "task_cooldown_min_seconds",
        "task_cooldown_max_seconds", "cron_jitter_seconds",
        "max_items_per_run",
        "price_drop_reeval_enabled", "price_drop_min_amount",
        "price_drop_min_percent",
        "auto_reanalyze_enabled", "auto_reanalyze_interval_minutes",
        "auto_reanalyze_max_retries", "auto_reanalyze_batch_limit",
        "snapshot_auto_cleanup_enabled", "snapshot_retention_days",
        "log_auto_trim_enabled", "log_max_size_mb",
    )
    fields = [f for f in allowed if f in data]
    if fields:
        assignments = ", ".join(f"{f} = ?" for f in fields)
        values = tuple(
            (1 if data[f] else 0) if f in bool_fields else data[f]
            for f in fields
        )
        with sqlite_connection(db_path) as conn:
            conn.execute(
                f"UPDATE ai_rate_settings SET {assignments} WHERE id = 1",
                values,
            )
            conn.commit()
    return get_settings(db_path)


def apply_preset(preset_id: int, db_path: str | None = None) -> dict | None:
    preset = get_preset(preset_id, db_path)
    if preset is None:
        return None
    return update_settings(
        {
            "rpm": preset["rpm"],
            "tpm": preset["tpm"],
            "concurrency": preset["concurrency"],
            "max_images": preset["max_images"],
            "retry_base_delay": preset["retry_base_delay"],
            "daily_limit": preset["daily_limit"],
            "active_preset_id": preset_id,
        },
        db_path,
    )


def settings_for_preset(preset_id: int | None, db_path: str | None = None) -> dict:
    """模型绑定的预设参数；未绑定则用全局生效参数。"""
    base = get_settings(db_path)
    if preset_id:
        preset = get_preset(preset_id, db_path)
        if preset:
            for key in ("rpm", "tpm", "concurrency", "max_images",
                        "retry_base_delay", "daily_limit"):
                base[key] = preset[key]
    return base


# ---------- 每日计数 ----------

def daily_count(model_key: str, db_path: str | None = None,
                day: str | None = None) -> int:
    ensure_schema(db_path)
    day = day or date.today().isoformat()
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            "SELECT count FROM ai_daily_counts WHERE day = ? AND model_key = ?",
            (day, model_key),
        ).fetchone()
    return int(row["count"]) if row else 0


def try_increment_daily(model_key: str, daily_limit: int,
                        db_path: str | None = None,
                        day: str | None = None) -> bool:
    """原子检查+计数。daily_limit<=0 不限（仍计数便于展示）。超限返回 False 且不计数。"""
    ensure_schema(db_path)
    day = day or date.today().isoformat()
    with sqlite_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT count FROM ai_daily_counts WHERE day = ? AND model_key = ?",
                (day, model_key),
            ).fetchone()
            current = int(row["count"]) if row else 0
            if daily_limit > 0 and current >= daily_limit:
                conn.execute("ROLLBACK")
                return False
            conn.execute(
                """
                INSERT INTO ai_daily_counts (day, model_key, count) VALUES (?, ?, 1)
                ON CONFLICT(day, model_key) DO UPDATE SET count = count + 1
                """,
                (day, model_key),
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise


# ---------- 令牌桶状态（跨进程共享） ----------

def load_bucket(model_key: str, db_path: str | None = None) -> tuple[float, float, float] | None:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            "SELECT rpm_tokens, tpm_tokens, updated_at FROM ai_rate_buckets"
            " WHERE model_key = ?",
            (model_key,),
        ).fetchone()
    if row is None:
        return None
    return float(row["rpm_tokens"]), float(row["tpm_tokens"]), float(row["updated_at"])


def save_bucket(model_key: str, rpm_tokens: float, tpm_tokens: float,
                updated_at: float, db_path: str | None = None) -> None:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO ai_rate_buckets (model_key, rpm_tokens, tpm_tokens, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(model_key) DO UPDATE SET
                rpm_tokens = excluded.rpm_tokens,
                tpm_tokens = excluded.tpm_tokens,
                updated_at = excluded.updated_at
            """,
            (model_key, rpm_tokens, tpm_tokens, updated_at),
        )
        conn.commit()


def try_consume_bucket(model_key: str, *, rpm: int, tpm: int, token_cost: int,
                       now: float, db_path: str | None = None) -> float:
    """
    原子尝试消费 1 次请求 + token_cost 个 TPM 令牌。
    成功返回 0；不足返回需等待的秒数（不消费）。
    rpm/tpm 为 0 表示该维度不限。
    """
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT rpm_tokens, tpm_tokens, updated_at FROM ai_rate_buckets"
                " WHERE model_key = ?",
                (model_key,),
            ).fetchone()
            if row is None:
                rpm_tokens, tpm_tokens, updated_at = float(rpm), float(tpm), now
            else:
                rpm_tokens = float(row["rpm_tokens"])
                tpm_tokens = float(row["tpm_tokens"])
                updated_at = float(row["updated_at"])
            elapsed = max(0.0, now - updated_at)
            if rpm > 0:
                rpm_tokens = min(float(rpm), rpm_tokens + elapsed * rpm / 60.0)
            if tpm > 0:
                tpm_tokens = min(float(tpm), tpm_tokens + elapsed * tpm / 60.0)

            wait = 0.0
            cost = min(token_cost, tpm) if tpm > 0 else token_cost
            if rpm > 0 and rpm_tokens < 1.0:
                wait = max(wait, (1.0 - rpm_tokens) * 60.0 / rpm)
            if tpm > 0 and tpm_tokens < cost:
                wait = max(wait, (cost - tpm_tokens) * 60.0 / tpm)

            if wait > 0:
                # 写回 refill 后的状态，避免下次重复计算
                conn.execute(
                    """
                    INSERT INTO ai_rate_buckets (model_key, rpm_tokens, tpm_tokens, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(model_key) DO UPDATE SET
                        rpm_tokens = excluded.rpm_tokens,
                        tpm_tokens = excluded.tpm_tokens,
                        updated_at = excluded.updated_at
                    """,
                    (model_key, rpm_tokens, tpm_tokens, now),
                )
                conn.execute("COMMIT")
                return wait

            if rpm > 0:
                rpm_tokens -= 1.0
            if tpm > 0:
                tpm_tokens -= cost
            conn.execute(
                """
                INSERT INTO ai_rate_buckets (model_key, rpm_tokens, tpm_tokens, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(model_key) DO UPDATE SET
                    rpm_tokens = excluded.rpm_tokens,
                    tpm_tokens = excluded.tpm_tokens,
                    updated_at = excluded.updated_at
                """,
                (model_key, rpm_tokens, tpm_tokens, now),
            )
            conn.execute("COMMIT")
            return 0.0
        except Exception:
            conn.execute("ROLLBACK")
            raise


# ---------- 全局并发槽位（跨进程租约） ----------

def try_acquire_slot(model_key: str, concurrency: int, lease_seconds: float = 600.0,
                     db_path: str | None = None) -> int | None:
    """全局并发硬闸门：所有模型共用 concurrency 上限。成功返回槽位 id。"""
    ensure_schema(db_path)
    now = time.time()
    with sqlite_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM ai_rate_slots WHERE expires_at <= ?", (now,))
            row = conn.execute("SELECT COUNT(1) AS total FROM ai_rate_slots").fetchone()
            if int(row["total"]) >= max(1, concurrency):
                conn.execute("ROLLBACK")
                return None
            cur = conn.execute(
                "INSERT INTO ai_rate_slots (model_key, acquired_at, expires_at)"
                " VALUES (?, ?, ?)",
                (model_key, now, now + lease_seconds),
            )
            conn.execute("COMMIT")
            return int(cur.lastrowid)
        except Exception:
            conn.execute("ROLLBACK")
            raise


def release_slot(slot_id: int | None, db_path: str | None = None) -> None:
    if slot_id is None:
        return
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        conn.execute("DELETE FROM ai_rate_slots WHERE id = ?", (slot_id,))
        conn.commit()


# ---------- 多模型列表 ----------

def _row_to_model(row, *, include_key: bool = True) -> dict:
    data = {
        "id": row["id"],
        "name": row["name"],
        "base_url": row["base_url"],
        "model": row["model"],
        "preset_id": row["preset_id"],
        "priority": row["priority"],
        "enabled": bool(row["enabled"]),
        "cooldown_until": row["cooldown_until"],
    }
    if include_key:
        data["api_key"] = row["api_key"]
    else:
        data["api_key_set"] = bool(row["api_key"])
    return data


def get_model(model_id: int, db_path: str | None = None, *,
              include_key: bool = True) -> dict | None:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM ai_models WHERE id = ?", (model_id,)
        ).fetchone()
    return _row_to_model(row, include_key=include_key) if row else None


def list_models(db_path: str | None = None, *, include_key: bool = True) -> list[dict]:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM ai_models ORDER BY priority ASC, id ASC"
        ).fetchall()
    return [_row_to_model(r, include_key=include_key) for r in rows]


def create_model(data: dict, db_path: str | None = None) -> dict:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(priority), -1) + 1 AS next_priority FROM ai_models"
        ).fetchone()
        cur = conn.execute(
            """
            INSERT INTO ai_models
                (name, base_url, api_key, model, preset_id, priority, enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (data["name"], data.get("base_url", ""), data.get("api_key", ""),
             data["model"], data.get("preset_id"),
             data.get("priority", int(row["next_priority"])),
             1 if data.get("enabled", True) else 0),
        )
        conn.commit()
        model_id = cur.lastrowid
        row = conn.execute("SELECT * FROM ai_models WHERE id = ?", (model_id,)).fetchone()
    return _row_to_model(row)


def update_model(model_id: int, data: dict, db_path: str | None = None) -> dict | None:
    ensure_schema(db_path)
    allowed = ("name", "base_url", "api_key", "model", "preset_id",
               "priority", "enabled")
    fields = [f for f in allowed if f in data]
    if fields:
        values = []
        for f in fields:
            v = data[f]
            if f == "enabled":
                v = 1 if v else 0
            values.append(v)
        assignments = ", ".join(f"{f} = ?" for f in fields)
        with sqlite_connection(db_path) as conn:
            cur = conn.execute(
                f"UPDATE ai_models SET {assignments} WHERE id = ?",
                tuple(values) + (model_id,),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
    with sqlite_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM ai_models WHERE id = ?", (model_id,)).fetchone()
    return _row_to_model(row) if row else None


def delete_model(model_id: int, db_path: str | None = None) -> bool:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        cur = conn.execute("DELETE FROM ai_models WHERE id = ?", (model_id,))
        conn.commit()
        return cur.rowcount > 0


def reorder_models(ordered_ids: list[int], db_path: str | None = None) -> list[dict]:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        for index, model_id in enumerate(ordered_ids):
            conn.execute(
                "UPDATE ai_models SET priority = ? WHERE id = ?", (index, model_id)
            )
        conn.commit()
    return list_models(db_path)


def set_model_cooldown(model_id: int, cooldown_until: float,
                       db_path: str | None = None) -> None:
    ensure_schema(db_path)
    with sqlite_connection(db_path) as conn:
        conn.execute(
            "UPDATE ai_models SET cooldown_until = ? WHERE id = ?",
            (cooldown_until, model_id),
        )
        conn.commit()
