import json
import sqlite3
from datetime import datetime

from src.failure_guard import FailureGuard
from src.services.item_status_service import (
    classify_item_page_status,
    update_single_item_status,
)
from src.services.price_drop_service import (
    evaluate_price_drop,
    load_active_item_prices,
)


def test_price_drop_dual_threshold_and_active_loading(tmp_path):
    # 同时满足金额 >= 10 且比例 >= 2% 才触发
    drop = evaluate_price_drop(300.0, "¥260", min_amount=10.0, min_percent=2.0)
    assert drop is not None
    assert drop.drop_amount == 40.0
    assert drop.drop_percent == 13.33

    # 降价金额不足 10 元不触发
    assert evaluate_price_drop(100.0, "¥95", min_amount=10.0, min_percent=2.0) is None
    # 降价比例不足 2% 不触发
    assert evaluate_price_drop(1000.0, "¥985", min_amount=10.0, min_percent=2.0) is None
    # 涨价或持平不触发
    assert evaluate_price_drop(200.0, "¥220", min_amount=10.0, min_percent=2.0) is None

    db_file = str(tmp_path / "drop.sqlite3")
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE result_items (result_filename TEXT, link_unique_key TEXT,"
        " price REAL, status TEXT)"
    )
    conn.execute(
        "INSERT INTO result_items VALUES ('xt6_full_data.jsonl', 'id=1', 320.0, 'active')"
    )
    conn.execute(
        "INSERT INTO result_items VALUES ('xt6_full_data.jsonl', 'id=2', 280.0, 'sold')"
    )
    conn.commit()
    conn.close()

    prices = load_active_item_prices("xt6", db_path=db_file)
    assert prices == {"id=1": 320.0}


def test_failure_guard_status_and_manual_unpause(tmp_path):
    guard = FailureGuard(path=str(tmp_path / "guard.json"), threshold=2, pause_seconds=3600)
    now = datetime(2026, 12, 23, 16, 0, 0)

    guard.record_failure("萨洛蒙XT6", reason="FAIL_SYS_USER_VALIDATE", now=now)
    st1 = guard.get_task_status("萨洛蒙XT6", now=now)
    assert st1["is_paused"] is False
    assert st1["consecutive_failures"] == 1

    guard.record_failure("萨洛蒙XT6", reason="FAIL_SYS_USER_VALIDATE", now=now)
    st2 = guard.get_task_status("萨洛蒙XT6", now=now)
    assert st2["is_paused"] is True
    assert st2["remaining_seconds"] == 3600
    assert "FAIL_SYS_USER_VALIDATE" in st2["last_failure_reason"]

    # 一键解冻
    st3 = guard.unpause_task("萨洛蒙XT6", now=now)
    assert st3["is_paused"] is False
    assert st3["consecutive_failures"] == 0
    assert st3["remaining_seconds"] == 0


def test_item_status_classification_and_update(tmp_path):
    assert classify_item_page_status("<div>宝贝已卖出</div>") == "sold"
    assert classify_item_page_status("<div>宝贝已下架</div>") == "expired"
    assert classify_item_page_status("<button>我想要</button>") == "active"
    assert classify_item_page_status("FAIL_SYS_USER_VALIDATE") == "risk"
    assert classify_item_page_status("<html>empty shell</html>") == "unknown"

    db_file = str(tmp_path / "status.sqlite3")
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE result_items (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " result_filename TEXT, item_id TEXT, status TEXT, raw_json TEXT)"
    )
    conn.execute(
        "INSERT INTO result_items (result_filename, item_id, status, raw_json)"
        " VALUES ('xt6.jsonl', '999', 'active', ?)",
        (json.dumps({"商品信息": {"商品ID": "999", "商品标题": "测试鞋"}}),),
    )
    conn.commit()
    conn.close()

    res = update_single_item_status("xt6.jsonl", "999", "sold", note="测试标记", db_path=db_file)
    assert res["status"] == "sold"
    conn = sqlite3.connect(db_file)
    row = conn.execute("SELECT status, raw_json FROM result_items WHERE item_id='999'").fetchone()
    conn.close()
    assert row[0] == "sold"
    assert json.loads(row[1])["live_status_check"]["status"] == "sold"
