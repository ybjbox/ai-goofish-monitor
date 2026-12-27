import asyncio
import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from src.services import ai_rate_store as store
from src.services import reanalyze_service as reanalyze
from src.services.auto_reanalyze_service import AutoReanalyzeWorker


@pytest.fixture()
def auto_db(tmp_path):
    path = str(tmp_path / "auto_reanalyze.sqlite3")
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
        "CREATE TABLE tasks (id INTEGER PRIMARY KEY, task_name TEXT,"
        " ai_prompt_base_file TEXT, ai_prompt_criteria_file TEXT)"
    )
    now = datetime(2026, 12, 27, 10, 0, 0)
    old_ts = (now - timedelta(minutes=30)).isoformat()
    fresh_ts = (now - timedelta(minutes=2)).isoformat()

    rows = [
        # 1) 符合条件：30分钟前失败，0次重试 -> 应选中并成功推荐
        (
            "af1.jsonl", "空军一号", old_ts, "¥180", "item-ok", "纯黑空军43码", 0,
            json.dumps({"商品信息": {"商品ID": "item-ok", "商品标题": "纯黑空军43码", "商品图片列表": []}}),
            "failed",
        ),
        # 2) 仍在冷静期内：2分钟前刚失败 -> 应跳过
        (
            "af1.jsonl", "空军一号", fresh_ts, "¥190", "item-cool", "刚失败商品", 0,
            json.dumps({"商品信息": {"商品ID": "item-cool", "商品标题": "刚失败商品", "商品图片列表": []}}),
            "failed",
        ),
        # 3) 已达自动重试上限 3 次 -> 自动巡检应跳过，但手动仍可选中
        (
            "af1.jsonl", "空军一号", old_ts, "¥170", "item-exhausted", "永久坏记录", 0,
            json.dumps({
                "商品信息": {"商品ID": "item-exhausted", "商品标题": "永久坏记录", "商品图片列表": []},
                "auto_reanalyze_attempts": 3,
                "auto_reanalyze_last_at": old_ts,
            }),
            "failed",
        ),
        # 4) 符合条件但本次仍失败 -> 应将 auto_reanalyze_attempts 从 0 增至 1
        (
            "af1.jsonl", "空军一号", old_ts, "¥160", "item-still-fail", "持续失败商品", 0,
            json.dumps({"商品信息": {"商品ID": "item-still-fail", "商品标题": "持续失败商品", "商品图片列表": []}}),
            "failed",
        ),
    ]
    for r in rows:
        conn.execute(
            "INSERT INTO result_items (result_filename, task_name, crawl_time, price_display,"
            " item_id, title, is_recommended, raw_json, analysis_status) VALUES (?,?,?,?,?,?,?,?,?)",
            r,
        )
    conn.commit()
    conn.close()
    store._SCHEMA_READY.discard(path)
    store.ensure_schema(path)
    return path, now


def test_auto_reanalyze_guards_and_sweep(monkeypatch, auto_db):
    db_path, now = auto_db
    cfg = store.get_settings(db_path)
    assert cfg["auto_reanalyze_enabled"] is True
    assert cfg["auto_reanalyze_interval_minutes"] == 30
    assert cfg["auto_reanalyze_max_retries"] == 3
    assert cfg["auto_reanalyze_batch_limit"] == 20

    # 手动列表包含全部 4 条；自动候选仅包含 item-ok 和 item-still-fail
    assert len(reanalyze.select_failed_records("af1.jsonl", limit=20, db_path=db_path)) == 4
    auto_cands = reanalyze.select_auto_reanalyze_records(
        "af1.jsonl", limit=20, max_retries=3, cooldown_minutes=10, now=now, db_path=db_path
    )
    assert [c["record"]["商品信息"]["商品ID"] for c in auto_cands] == ["item-ok", "item-still-fail"]

    # 关闭总开关时巡检不执行任何分析
    store.update_settings({"auto_reanalyze_enabled": False}, db_path)
    worker = AutoReanalyzeWorker()
    res_off = asyncio.run(worker.run_once(db_path=db_path, now=now))
    assert res_off["last_selected"] == 0

    # 打开总开关执行一轮自动巡检
    store.update_settings({"auto_reanalyze_enabled": True}, db_path)
    import src.ai_handler as ai_handler
    notified_ids: list[str] = []

    async def fake_ai(record, _imgs, _prompt):
        iid = record["商品信息"]["商品ID"]
        if iid == "item-ok":
            return {"is_recommended": True, "reason": "自动补跑命中好鞋", "prompt_version": "v1"}
        raise RuntimeError("Connection error.")

    async def fake_notify(item, _reason):
        notified_ids.append(item["商品ID"])

    monkeypatch.setattr(ai_handler, "get_ai_analysis", fake_ai)
    monkeypatch.setattr(ai_handler, "send_ntfy_notification", fake_notify)
    reanalyze._REANALYZE_JOBS.clear()
    reanalyze._REANALYZE_TASKS.clear()

    status = asyncio.run(worker.run_once(db_path=db_path, now=now))
    assert status["last_selected"] == 2
    assert status["last_succeeded"] == 1
    assert status["last_still_failed"] == 1
    assert status["last_notified"] == 1
    assert notified_ids == ["item-ok"]
    assert "自动补跑 2 条" in status["last_summary"]

    # 检查数据库状态：item-ok 变 success 且推荐；item-still-fail 记录重试次数=1
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ok_row = conn.execute("SELECT analysis_status, is_recommended, raw_json FROM result_items WHERE item_id='item-ok'").fetchone()
    fail_row = conn.execute("SELECT analysis_status, raw_json FROM result_items WHERE item_id='item-still-fail'").fetchone()
    conn.close()

    assert ok_row["analysis_status"] == "success"
    assert ok_row["is_recommended"] == 1
    assert "auto_reanalyze_attempts" not in json.loads(ok_row["raw_json"])

    assert fail_row["analysis_status"] == "failed"
    fail_json = json.loads(fail_row["raw_json"])
    assert fail_json["auto_reanalyze_attempts"] == 1
    assert fail_json.get("auto_reanalyze_last_at")
