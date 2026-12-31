import asyncio
import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from src.services import ai_rate_store as store
from src.services.db_maintenance_service import (
    compact_database,
    delete_result_items_by_ids,
    delete_single_result_item,
    get_db_stats,
    preview_cleanup_by_age,
    preview_cleanup_by_exclude_keywords,
)


@pytest.fixture()
def stage2_db(tmp_path):
    path = str(tmp_path / "stage2.sqlite3")
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE result_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            result_filename TEXT NOT NULL,
            task_name TEXT NOT NULL,
            crawl_time TEXT NOT NULL,
            price_display TEXT,
            item_id TEXT,
            title TEXT,
            is_recommended INTEGER NOT NULL DEFAULT 0,
            raw_json TEXT NOT NULL,
            analysis_status TEXT
        )
        """
    )
    conn.execute(
        "CREATE TABLE tasks (id INTEGER PRIMARY KEY, task_name TEXT, ai_prompt_base_file TEXT,"
        " ai_prompt_criteria_file TEXT)"
    )
    conn.execute("CREATE TABLE price_snapshots (id INTEGER PRIMARY KEY)")
    now = datetime.now()
    old_time = (now - timedelta(days=45)).isoformat()
    recent_time = (now - timedelta(days=2)).isoformat()
    rows = [
        ("xt6.jsonl", "萨洛蒙XT6", old_time, "¥200", "item-1", "技嘉1050显卡", 0,
         json.dumps({"商品信息": {"商品ID": "item-1", "商品标题": "技嘉1050显卡", "商品图片列表": []}})),
        ("xt6.jsonl", "萨洛蒙XT6", recent_time, "¥250", "item-2", "技嘉GTX显卡二手", 0,
         json.dumps({"商品信息": {"商品ID": "item-2", "商品标题": "技嘉GTX显卡二手", "商品图片列表": []}})),
        ("xt6.jsonl", "萨洛蒙XT6", old_time, "¥280", "item-3", "萨洛蒙XT6黑色43码", 1,
         json.dumps({"商品信息": {"商品ID": "item-3", "商品标题": "萨洛蒙XT6黑色43码", "商品图片列表": []}})),
        ("xt6.jsonl", "萨洛蒙XT6", recent_time, "¥299", "item-4", "萨洛蒙XT6白色40码", 0,
         json.dumps({"商品信息": {"商品ID": "item-4", "商品标题": "萨洛蒙XT6白色40码", "商品图片列表": []}})),
    ]
    for r in rows:
        conn.execute(
            "INSERT INTO result_items (result_filename, task_name, crawl_time, price_display,"
            " item_id, title, is_recommended, raw_json, analysis_status) VALUES (?,?,?,?,?,?,?,?, 'success')",
            r,
        )
    conn.commit()
    conn.close()
    store._SCHEMA_READY.discard(path)
    store.ensure_schema(path)
    return path


def test_exclude_preview_selective_delete_and_compact(stage2_db):
    preview = preview_cleanup_by_exclude_keywords("xt6.jsonl", ["显卡", "白色"], db_path=stage2_db)
    assert preview["total_matched"] == 3
    assert preview["recommended_matched"] == 0

    # 白名单模式扫描：不写任何排除词，仅靠必含词也能一次拦掉所有非萨洛蒙/非鞋类杂物
    wl_preview = preview_cleanup_by_exclude_keywords(
        "xt6.jsonl",
        keywords=[],
        exclude_enabled=False,
        include_keywords=["萨洛蒙", "salomon", "鞋"],
        include_enabled=True,
        db_path=stage2_db,
    )
    assert {it["item_id"] for it in wl_preview["items"]} == {"item-1", "item-2"}
    assert wl_preview["recommended_matched"] == 0
    assert all(it["reason_tag"] == "未命中任一必含词" for it in wl_preview["items"])

    # 模拟用户在预览清单中剔除不想删的单个商品（保留 item-4），仅删除其余 2 条精确 ID
    ids_to_delete = [it["row_id"] for it in preview["items"] if it["item_id"] != "item-4"]
    assert len(ids_to_delete) == 2

    res = delete_result_items_by_ids(ids_to_delete, compact_after=True, db_path=stage2_db)
    assert res["deleted_count"] == 2
    assert res["compacted"] is True
    assert res["stats"]["result_items_count"] == 2
    assert res["stats"]["recommended_count"] == 1


def test_age_preview_protects_recommended_and_single_delete(stage2_db):
    # 默认不包含已推荐商品，45 天前的 item-3（已推荐）必须被保护
    p_safe = preview_cleanup_by_age(days=30, include_recommended=False, db_path=stage2_db)
    assert [it["item_id"] for it in p_safe["items"]] == ["item-1"]

    # 开启 include_recommended 时才会列出 item-3，且标记 is_recommended=True
    p_all = preview_cleanup_by_age(days=30, include_recommended=True, db_path=stage2_db)
    assert {it["item_id"] for it in p_all["items"]} == {"item-1", "item-3"}

    # 单条删除
    assert delete_single_result_item("xt6.jsonl", "item-4", db_path=stage2_db) is True
    assert delete_single_result_item("xt6.jsonl", "item-4", db_path=stage2_db) is False

    stats = get_db_stats(stage2_db)
    assert stats["result_items_count"] == 3
    compact_res = compact_database(stage2_db)
    assert compact_res["after_mb"] <= compact_res["before_mb"]


def test_reanalyze_single_item(monkeypatch, stage2_db):
    import src.ai_handler as ai_handler
    from src.services.reanalyze_service import reanalyze_single_item

    async def fake_ai(_record, _imgs, _prompt):
        return {"is_recommended": True, "reason": "单条重分析命中", "prompt_version": "v1"}

    monkeypatch.setattr(ai_handler, "get_ai_analysis", fake_ai)
    async def fake_notify(_item, _reason):
        return {}
    monkeypatch.setattr(ai_handler, "send_ntfy_notification", fake_notify)

    res = asyncio.run(reanalyze_single_item("xt6.jsonl", "item-4", db_path=stage2_db))
    assert res["status"] == "success"
    assert res["is_recommended"] is True
    assert res["notified"] is True
    stats = get_db_stats(stage2_db)
    assert stats["recommended_count"] == 2


def test_reanalyze_background_runs_all_and_is_idempotent(monkeypatch, stage2_db):
    import src.ai_handler as ai_handler
    from src.services import reanalyze_service as svc

    # 将 3 条记录标记为 failed
    conn = sqlite3.connect(stage2_db)
    conn.execute("UPDATE result_items SET analysis_status = 'failed' WHERE item_id IN ('item-1', 'item-2', 'item-4')")
    conn.commit()
    conn.close()

    async def fake_ai(_record, _imgs, _prompt):
        await asyncio.sleep(0.02)
        return {"is_recommended": False, "reason": "后台重分析成功", "prompt_version": "v1"}

    monkeypatch.setattr(ai_handler, "get_ai_analysis", fake_ai)
    svc._REANALYZE_JOBS.clear()
    svc._REANALYZE_TASKS.clear()

    async def scenario():
        started = await svc.start_reanalyze_background("xt6.jsonl", limit=200, db_path=stage2_db)
        assert started["running"] is True
        assert started["total"] == 3
        assert started["already_running"] is False

        # 重复启动应幂等返回已在运行，不会并发双跑
        dup = await svc.start_reanalyze_background("xt6.jsonl", limit=200, db_path=stage2_db)
        assert dup["already_running"] is True
        assert dup["running"] is True

        await svc._REANALYZE_TASKS["xt6.jsonl"]
        done = svc.get_reanalyze_status("xt6.jsonl", db_path=stage2_db)
        assert done["running"] is False
        assert done["status"] == "completed"
        assert done["done"] == 3
        assert done["succeeded"] == 3
        assert done["remaining_failed"] == 0

    asyncio.run(scenario())


def test_snapshot_cleanup_log_trim_and_storage_worker(tmp_path):
    from src.services.db_maintenance_service import (
        cleanup_old_price_snapshots,
        trim_oversized_task_logs,
    )
    from src.services.storage_maintenance_worker import StorageMaintenanceWorker

    path = str(tmp_path / "storage.sqlite3")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE price_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, snapshot_time TEXT NOT NULL, title TEXT)"
    )
    now = datetime(2026, 12, 31, 12, 0, 0)
    old_ts = (now - timedelta(days=20)).isoformat()
    recent_ts = (now - timedelta(days=3)).isoformat()
    conn.execute("INSERT INTO price_snapshots (snapshot_time, title) VALUES (?, ?)", (old_ts, "old-1"))
    conn.execute("INSERT INTO price_snapshots (snapshot_time, title) VALUES (?, ?)", (old_ts, "old-2"))
    conn.execute("INSERT INTO price_snapshots (snapshot_time, title) VALUES (?, ?)", (recent_ts, "recent-1"))
    conn.commit()
    conn.close()

    store._SCHEMA_READY.discard(path)
    store.ensure_schema(path)

    # 创建 1 个大日志（~200KB）和 1 个小日志（~1KB）
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    big_log = logs_dir / "big_0.log"
    small_log = logs_dir / "small_1.log"
    big_log.write_text(("2026-12-31 sample log line for trim test\n" * 6000), encoding="utf-8")
    small_log.write_text("short log\n", encoding="utf-8")

    # 直接测日志截断（max_mb=0.1 -> ~102KB 触发截断，保留完整行）
    trim_res = trim_oversized_task_logs(max_mb=0.1, keep_mb=0.04, logs_dir=str(logs_dir))
    assert trim_res["trimmed_count"] == 1
    assert trim_res["trimmed_files"][0]["file"] == "big_0.log"
    trimmed_text = big_log.read_text(encoding="utf-8")
    assert "[日志自动瘦身]" in trimmed_text
    assert small_log.read_text(encoding="utf-8") == "short log\n"

    # 测自动空间守护 run_once：删除 20 天前的 2 条快照，保留 3 天前的 1 条
    worker = StorageMaintenanceWorker()
    status = worker.run_once(db_path=path, logs_dir=str(logs_dir), now=now)
    assert status["last_snapshots_deleted"] == 2
    assert "清理旧快照 2 条" in status["last_summary"]

    # 再次清理应返回 0 条，确认最近 3 天的快照完好
    res2 = cleanup_old_price_snapshots(keep_days=14, compact_after=True, db_path=path, now=now)
    assert res2["deleted_count"] == 0
    assert res2["stats"]["price_snapshots_count"] == 1
