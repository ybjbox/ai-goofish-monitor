import asyncio
import json
import sqlite3

import pytest

from src.services import ai_rate_store as store
from src.services.ai_rate_executor import ANALYSIS_MAX_OUTPUT_TOKENS, slim_product_payload
from src.services.ai_request_compat import is_json_output_unsupported_error
from src.services.ai_response_parser import parse_ai_response_json
from src.services.exclude_keywords_service import (
    evaluate_candidate_keywords,
    evaluate_include_whitelist,
    evaluate_pre_filter,
    get_task_exclude_rule,
    match_exclude_keyword,
    save_task_exclude_rule,
)
from src.services.task_queue_service import TaskQueueCoordinator


@pytest.fixture()
def db_path(tmp_path):
    path = str(tmp_path / "app.sqlite3")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE result_items (id INTEGER PRIMARY KEY, result_filename TEXT,"
        " task_name TEXT, title TEXT, is_recommended INTEGER DEFAULT 0, raw_json TEXT)"
    )
    conn.execute(
        "CREATE TABLE tasks (task_name TEXT, description TEXT, keyword TEXT,"
        " ai_prompt_base_file TEXT, ai_prompt_criteria_file TEXT)"
    )
    conn.commit()
    conn.close()
    store._SCHEMA_READY.discard(path)
    store.ensure_schema(path)
    return path


def test_task_queue_serializes_and_skips_same_account_on_risk_control(db_path, tmp_path):
    store.update_settings(
        {
            "task_queue_enabled": True,
            "max_concurrent_tasks": 1,
            "task_cooldown_min_seconds": 0,
            "task_cooldown_max_seconds": 0,
        },
        db_path,
    )
    running: set[int] = set()
    started: list[int] = []

    async def start_now(tid: int, _name: str) -> bool:
        running.add(tid)
        started.append(tid)
        return True

    coord = TaskQueueCoordinator(
        is_running_fn=lambda tid: tid in running,
        running_count_fn=lambda: len(running),
        start_now_fn=start_now,
        resolve_cookie_fn=lambda _name: str(tmp_path / "same_cookie.json"),
        db_path=db_path,
    )

    async def scenario():
        # 3 个任务同时到达，只有 1 个立刻启动，其余进入 FIFO 队列
        assert await coord.submit(0, "任务A") is True
        assert await coord.submit(1, "任务B") is True
        assert await coord.submit(2, "任务C") is True
        assert started == [0]
        assert coord.queue_position(1) == 1
        assert coord.queue_position(2) == 2

        # 取消排队中的任务 C
        assert coord.cancel_queued(2) is True
        assert coord.queue_position(2) is None

        # 任务 A 正常结束 -> 自动拉起任务 B
        running.discard(0)
        coord.on_task_finished("任务A", None)
        await asyncio.sleep(0.05)
        assert started == [0, 1]

        # 任务 B 触发风控日志 -> 同账号后续任务提交被自动避让
        risk_log = tmp_path / "risk.log"
        risk_log.write_text("检测到闲鱼反爬虫验证 (FAIL_SYS_USER_VALIDATE)\n", encoding="utf-8")
        running.discard(1)
        coord.on_task_finished("任务B", str(risk_log))
        assert await coord.submit(2, "任务C") is False

    asyncio.run(scenario())


def test_exclude_keywords_crud_matching_and_evaluation(db_path):
    rule = save_task_exclude_rule("萨洛蒙XT6", ["显卡", "36码", "re:gtx\\d+"], True, db_path)
    assert rule["enabled"] is True
    assert "显卡" in rule["keywords"]

    loaded = get_task_exclude_rule("萨洛蒙XT6", db_path)
    assert match_exclude_keyword("技嘉 1050 显卡 2G", loaded["keywords"]) == "显卡"
    assert match_exclude_keyword("GTX750TI 闲置显卡", loaded["keywords"]) in ("显卡", "re:gtx\\d+")
    assert match_exclude_keyword("全新萨洛蒙 XT6 黑色 43码", loaded["keywords"]) is None

    # 回测防误伤：命中已推荐好商品的词必须标记 safe_default=False 并排在后面
    records = [
        {"title": "技嘉1050显卡", "text": "技嘉1050显卡", "is_recommended": False},
        {"title": "路亚鱼竿全新个人出", "text": "路亚鱼竿全新个人出", "is_recommended": False},
        {"title": "鱼竿碳素台钓", "text": "鱼竿碳素台钓", "is_recommended": False},
        {"title": "萨洛蒙XT6黑色43码个人闲置", "text": "萨洛蒙XT6黑色43码个人闲置", "is_recommended": True},
    ]
    evaluated = evaluate_candidate_keywords(
        [
            {"keyword": "个人", "reason": "过于宽泛", "category": "其他"},
            {"keyword": "鱼竿", "reason": "钓鱼用品", "category": "品类无关"},
            {"keyword": "显卡", "reason": "已在排除词中", "category": "品类无关"},
        ],
        records,
        existing_keywords=["显卡"],
    )
    assert [e["keyword"] for e in evaluated] == ["鱼竿", "个人"]
    assert evaluated[0]["unrecommended_hits"] == 2
    assert evaluated[0]["recommended_hits"] == 0
    assert evaluated[0]["safe_default"] is True
    assert evaluated[1]["recommended_hits"] == 1
    assert evaluated[1]["safe_default"] is False

    # 白名单必含词：保存、读取、综合前置过滤与回测
    saved_inc = save_task_exclude_rule(
        "萨洛蒙XT6",
        ["显卡"],
        True,
        db_path,
        include_keywords=["萨洛蒙", "salomon", "跑鞋", "越野鞋", "徒步鞋", "鞋"],
        include_enabled=True,
    )
    assert saved_inc["include_enabled"] is True
    assert "萨洛蒙" in saved_inc["include_keywords"]

    # 命中黑名单 -> 拦截；未命中白名单（车顶行李架/锂电池/吸尘器）-> 一次拦截；命中白名单 -> 放行
    assert evaluate_pre_filter("技嘉1050显卡", saved_inc) == "命中排除词：显卡"
    assert evaluate_pre_filter("凯迪拉克XT6车顶行李架", saved_inc) == "未命中任一必含词"
    assert evaluate_pre_filter("XT60接口锂电池36V", saved_inc) == "未命中任一必含词"
    assert evaluate_pre_filter("萨洛蒙 XT6 黑色 43码", saved_inc) is None
    assert evaluate_pre_filter("全新越野鞋 XT6 42码", saved_inc) is None

    # 关闭白名单后仅按黑名单拦截
    saved_inc_off = save_task_exclude_rule("萨洛蒙XT6", ["显卡"], True, db_path, include_enabled=False)
    assert evaluate_pre_filter("凯迪拉克XT6车顶行李架", saved_inc_off) is None

    # 白名单回测：准确统计拦掉的跨品类杂物数和误伤数
    wl_records = [
        {"title": "凯迪拉克XT6车顶行李架", "text": "凯迪拉克XT6车顶行李架", "is_recommended": False},
        {"title": "XT60锂电池", "text": "XT60锂电池", "is_recommended": False},
        {"title": "萨洛蒙XT6黑色43码", "text": "萨洛蒙XT6黑色43码", "is_recommended": True},
    ]
    wl_eval = evaluate_include_whitelist(["萨洛蒙", "salomon", "鞋"], wl_records)
    assert wl_eval["blocked_unrecommended"] == 2
    assert wl_eval["missed_recommended"] == 0
    assert wl_eval["safe_default"] is True


def test_slim_product_payload_and_ai_stability_fixes():
    sample = {
        "任务名称": "萨洛蒙XT6",
        "商品信息": {
            "商品ID": "123",
            "商品标题": "萨洛蒙 XT6 黑色 43码",
            "商品描述": "穿了两次几乎全新",
            "当前售价": "¥280",
            "商品图片列表": ["https://img.alicdn.com/very-long-url-1.jpg"] * 8,
            "商品链接": "https://www.goofish.com/item?id=123",
        },
        "卖家信息": {
            "昵称": "普通个人",
            "头像": "https://img.alicdn.com/avatar.jpg",
            "在售商品": [{"标题": "旧书", "picUrl": "https://img.alicdn.com/p.jpg", "itemId": "999"}],
        },
        "卖家评价": [
            {"内容": "发货很快包装好", "commentId": "c1", "imageUrls": ["https://img.alicdn.com/r.jpg"]}
        ],
    }
    full_json = json.dumps(sample, ensure_ascii=False, indent=2)
    slim_json = slim_product_payload(sample)
    assert len(slim_json) < len(full_json) * 0.6
    # 全部有效文字必须完整保留
    assert "萨洛蒙 XT6 黑色 43码" in slim_json
    assert "穿了两次几乎全新" in slim_json
    assert "发货很快包装好" in slim_json
    assert "very-long-url-1.jpg" not in slim_json
    assert "avatar.jpg" not in slim_json

    # 输出上限已提升至 8192
    assert ANALYSIS_MAX_OUTPUT_TOKENS == 8192

    # 跳过正文前 [1] 标号直接提取 JSON 对象
    parsed = parse_ai_response_json('根据规则[1]，分析结论如下：{"is_recommended": true, "reason": "ok"}')
    assert parsed == {"is_recommended": True, "reason": "ok"}

    # 兼容更多网关拒绝 response_format / grammar-constrained decoding 的报错
    assert is_json_output_unsupported_error(Exception("400 grammar-constrained decoding failed for json"))
    assert is_json_output_unsupported_error(Exception("Error 400: response_format is invalid for this endpoint"))


def test_max_items_per_run_setting_and_risk_control_not_swallowed(db_path):
    # 默认单次最多抓取 20 条新商品详情，防止新关键词冷启动一波撞风控
    default_cfg = store.get_settings(db_path)
    assert default_cfg["max_items_per_run"] == 20

    updated = store.update_settings({"max_items_per_run": 15}, db_path)
    assert updated["max_items_per_run"] == 15
    assert store.update_settings({"max_items_per_run": 0}, db_path)["max_items_per_run"] == 0

    # 防回归：确认 src/scraper.py 详情页异常处理中 RiskControlError 必须在 except Exception 之前重新抛出
    from pathlib import Path
    scraper_src = Path("src/scraper.py").read_text(encoding="utf-8")
    reraised_idx = scraper_src.find("except (RiskControlError, LoginRequiredError):\n                            raise")
    detail_err_idx = scraper_src.find("错误: 处理商品详情时发生未知错误")
    assert reraised_idx != -1 and detail_err_idx != -1 and reraised_idx < detail_err_idx
