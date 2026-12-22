import asyncio
import json
import sqlite3

import pytest

from src.services import ai_rate_store as store
from src.services.ai_model_router import (
    list_candidates,
    mark_cooldown,
    should_switch_model,
)
from src.services.ai_rate_limiter import (
    DailyLimitExceeded,
    GlobalRateLimiter,
    compute_backoff_delay,
    estimate_input_tokens,
    extract_retry_after,
)
from src.services.model_list_fetcher import (
    ModelListFetchError,
    parse_model_list,
    validate_base_url,
)


@pytest.fixture()
def db_path(tmp_path):
    path = str(tmp_path / "app.sqlite3")
    # 上游 bootstrap 先建 result_items/tasks，再跑 fork 迁移
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE result_items (id INTEGER PRIMARY KEY, result_filename TEXT,"
        " task_name TEXT, raw_json TEXT)"
    )
    conn.execute(
        "CREATE TABLE tasks (task_name TEXT, ai_prompt_base_file TEXT,"
        " ai_prompt_criteria_file TEXT)"
    )
    conn.commit()
    conn.close()
    store._SCHEMA_READY.discard(path)
    store.ensure_schema(path)
    return path


def test_builtin_presets_seeded_with_daily_limits(db_path):
    presets = {p["name"]: p for p in store.list_presets(db_path)}
    assert presets["智谱免费"]["daily_limit"] == 0
    assert presets["智谱免费"]["concurrency"] == 1
    assert presets["Agnes AI"]["rpm"] == 9
    assert presets["Agnes AI"]["concurrency"] == 2
    assert presets["Agnes AI"]["max_images"] == 10
    assert presets["Agnes AI"]["daily_limit"] == 0
    assert presets["Groq免费"]["daily_limit"] == 100
    assert presets["Groq免费"]["tpm"] == 7000
    assert presets["Groq免费"]["max_images"] == 3
    assert presets["Gemini免费"]["daily_limit"] == 500
    assert presets["OpenRouter免费"]["daily_limit"] == 50


def test_preset_crud_and_apply(db_path):
    created = store.create_preset(
        {"name": "自定义", "rpm": 5, "tpm": 1000, "concurrency": 1,
         "max_images": 4, "retry_base_delay": 2, "daily_limit": 30}, db_path)
    assert created["is_builtin"] is False
    updated = store.update_preset(created["id"], {"name": "自定义", "rpm": 6}, db_path)
    assert updated["rpm"] == 6
    settings = store.apply_preset(created["id"], db_path)
    assert settings["rpm"] == 6
    assert settings["daily_limit"] == 30
    assert store.delete_preset(created["id"], db_path) is True
    # 内置预设也允许删除，重启重新 ensure_schema 不会复活，同时清理悬空引用
    builtin = store.list_presets(db_path)[0]
    builtin_name = builtin["name"]
    store.apply_preset(builtin["id"], db_path)
    model = store.create_model(
        {"name": "M", "model": "m", "base_url": "https://x/v1", "preset_id": builtin["id"]},
        db_path,
    )
    assert store.delete_preset(builtin["id"], db_path) is True
    assert store.get_settings(db_path)["active_preset_id"] is None
    assert store.get_model(model["id"], db_path)["preset_id"] is None
    store._SCHEMA_READY.discard(db_path)
    store.ensure_schema(db_path)
    assert builtin_name not in {p["name"] for p in store.list_presets(db_path)}
    # 点击恢复内置默认可重新找回被删除的内置预设
    restored = {p["name"] for p in store.reset_builtin_presets(db_path)}
    assert builtin_name in restored


def test_daily_limit_blocks_without_queue(db_path):
    assert store.try_increment_daily("model:1", 2, db_path) is True
    assert store.try_increment_daily("model:1", 2, db_path) is True
    assert store.try_increment_daily("model:1", 2, db_path) is False
    assert store.daily_count("model:1", db_path) == 2
    # 不同模型独立计数；0=不限
    assert store.try_increment_daily("model:2", 0, db_path) is True


def test_token_bucket_rpm_and_tpm(db_path):
    now = 1000.0
    assert store.try_consume_bucket(
        "m", rpm=2, tpm=100, token_cost=60, now=now, db_path=db_path) == 0
    assert store.try_consume_bucket(
        "m", rpm=2, tpm=100, token_cost=60, now=now, db_path=db_path) > 0
    # 30 秒后 refill 一半
    assert store.try_consume_bucket(
        "m", rpm=2, tpm=100, token_cost=10, now=now + 30, db_path=db_path) == 0


def test_global_concurrency_slot(db_path):
    slot = store.try_acquire_slot("model:1", 1, db_path=db_path)
    assert slot is not None
    # 全局闸门：另一个模型也不能进
    assert store.try_acquire_slot("model:2", 1, db_path=db_path) is None
    store.release_slot(slot, db_path)
    assert store.try_acquire_slot("model:2", 1, db_path=db_path) is not None


def test_limiter_daily_limit_raises(db_path):
    store.update_settings({"daily_limit": 1, "rpm": 0, "tpm": 0}, db_path)
    limiter = GlobalRateLimiter(db_path)

    async def run_once():
        async with limiter.slot("env-default", estimated_tokens=10):
            return True

    assert asyncio.run(run_once()) is True
    with pytest.raises(DailyLimitExceeded, match="daily limit"):
        asyncio.run(run_once())


def test_backoff_and_retry_after():
    assert compute_backoff_delay(0, 5.0, jitter_ratio=0) == 5.0
    assert compute_backoff_delay(2, 5.0, jitter_ratio=0) == 20.0
    assert compute_backoff_delay(0, 5.0, retry_after=30.0, jitter_ratio=0) == 30.0

    class FakeResponse:
        headers = {"retry-after": "12"}

    class FakeError(Exception):
        response = FakeResponse()
        status_code = 429

    assert extract_retry_after(FakeError()) == 12.0
    assert should_switch_model(FakeError()) is True
    assert should_switch_model(ValueError("bad json")) is False
    assert estimate_input_tokens("x" * 100, 2) == 50 + 2600


def test_model_priority_cooldown_and_reorder(db_path):
    a = store.create_model({"name": "A", "model": "m-a", "base_url": "https://a/v1"}, db_path)
    b = store.create_model({"name": "B", "model": "m-b", "base_url": "https://b/v1"}, db_path)
    assert [c.name for c in list_candidates(db_path)] == ["A", "B"]

    store.reorder_models([b["id"], a["id"]], db_path)
    assert [c.name for c in list_candidates(db_path)] == ["B", "A"]

    candidate_b = list_candidates(db_path)[0]
    mark_cooldown(candidate_b, Exception("429"), db_path, now=1000.0)
    remaining = list_candidates(db_path, now=1001.0)
    assert [c.name for c in remaining] == ["A"]


def test_parse_model_list_formats():
    assert parse_model_list({"data": [{"id": "a"}, {"id": "b"}, {"id": "a"}]}) == ["a", "b"]
    assert parse_model_list({"models": [{"name": "x"}]}) == ["x"]
    assert parse_model_list([{"id": "y"}, "z"]) == ["y", "z"]
    assert parse_model_list({"data": [{"name": "glm-4.6v-flash"}]}) == ["glm-4.6v-flash"]
    with pytest.raises(ModelListFetchError):
        parse_model_list({"unexpected": True})


def test_validate_base_url_ssrf():
    assert validate_base_url("http://192.168.1.10:20128/v1/") == "http://192.168.1.10:20128/v1"
    assert validate_base_url("https://open.bigmodel.cn/api/paas/v4")
    with pytest.raises(ModelListFetchError):
        validate_base_url("http://169.254.169.254/latest/meta-data")
    with pytest.raises(ModelListFetchError):
        validate_base_url("file:///etc/passwd")
    with pytest.raises(ModelListFetchError):
        validate_base_url("http://metadata.google.internal/computeMetadata/v1")


def test_analysis_status_backfill_and_failed_selection(db_path):
    from src.services.reanalyze_service import failed_count, select_failed_records

    conn = sqlite3.connect(db_path)
    ok = {"ai_analysis": {"is_recommended": True, "reason": "ok"}}
    bad = {"ai_analysis": {"is_recommended": False, "reason": "AI分析异常: 503",
                           "error": "503"}}
    daily = {"ai_analysis": {"is_recommended": False,
                             "reason": "AI分析异常: daily limit reached",
                             "error": "daily limit reached"}}
    for record in (ok, bad, daily):
        conn.execute(
            "INSERT INTO result_items (result_filename, task_name, raw_json)"
            " VALUES (?, ?, ?)",
            ("kw_full_data.jsonl", "任务1", json.dumps(record, ensure_ascii=False)),
        )
    conn.commit()
    conn.close()
    # 模拟老库：清掉状态后重跑迁移回填
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE result_items SET analysis_status = NULL")
    conn.commit()
    conn.close()
    store._SCHEMA_READY.discard(db_path)
    store.ensure_schema(db_path)

    assert failed_count("kw_full_data.jsonl", db_path) == 2
    selected = select_failed_records("kw_full_data.jsonl", db_path=db_path)
    assert len(selected) == 2
    assert all(s["task_name"] == "任务1" for s in selected)


def test_multi_model_switch_on_429(monkeypatch, tmp_path):
    """最高优先级模型 429 时自动切换到下一个模型。"""
    import src.ai_handler as ai_handler
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    db_file = str(tmp_path / "app.sqlite3")
    monkeypatch.setenv("APP_DATABASE_FILE", db_file)
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE result_items (id INTEGER PRIMARY KEY, result_filename TEXT,"
        " task_name TEXT, raw_json TEXT)")
    conn.execute(
        "CREATE TABLE tasks (task_name TEXT, ai_prompt_base_file TEXT,"
        " ai_prompt_criteria_file TEXT)")
    conn.commit()
    conn.close()
    store._SCHEMA_READY.discard(db_file)
    store.create_model({"name": "first", "model": "m1",
                        "base_url": "https://a.example/v1"}, db_file)
    store.create_model({"name": "second", "model": "m2",
                        "base_url": "https://b.example/v1"}, db_file)

    calls = []

    class RateLimitError(Exception):
        status_code = 429

    async def failing_create(**_kwargs):
        calls.append("first")
        raise RateLimitError("429 rate limit")

    async def ok_create(**_kwargs):
        calls.append("second")
        return SimpleNamespace(output_text=(
            '{"prompt_version":"v1","is_recommended":true,"reason":"ok",'
            '"risk_tags":[],"criteria_analysis":{"seller_type":"个人"}}'))

    def fake_client(candidate):
        impl = failing_create if candidate.name == "first" else ok_create
        return SimpleNamespace(
            responses=SimpleNamespace(create=impl),
            chat=SimpleNamespace(completions=SimpleNamespace(create=impl)),
        )

    monkeypatch.setattr(ai_handler, "_client_for_candidate", fake_client)
    result = asyncio.run(ai_handler.get_ai_analysis(
        {"商品信息": {"商品ID": "9", "商品标题": "测试"}},
        image_paths=[], prompt_text="请输出 JSON",
    ))
    assert result["is_recommended"] is True
    assert calls == ["first", "second"]
    # 第一个模型进入冷却
    models = {m["name"]: m for m in store.list_models(db_file)}
    assert models["first"]["cooldown_until"] > 0


def test_fallback_to_env_switch_and_proxy_routing(monkeypatch, tmp_path):
    """验证多模型失败后按开关决定是否回退 .env，以及代理仅用于公网地址。"""
    import src.ai_handler as ai_handler
    from types import SimpleNamespace
    from src.services.ai_rate_executor import (
        build_execution_candidates,
        resolve_proxy_for_url,
    )

    monkeypatch.chdir(tmp_path)
    db_file = str(tmp_path / "app.sqlite3")
    monkeypatch.setenv("APP_DATABASE_FILE", db_file)
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE result_items (id INTEGER PRIMARY KEY, result_filename TEXT,"
        " task_name TEXT, raw_json TEXT)")
    conn.execute(
        "CREATE TABLE tasks (task_name TEXT, ai_prompt_base_file TEXT,"
        " ai_prompt_criteria_file TEXT)")
    conn.commit()
    conn.close()
    store._SCHEMA_READY.discard(db_file)
    store.create_model({"name": "primary", "model": "m1",
                        "base_url": "https://a.example/v1"}, db_file)

    dummy_env_client = SimpleNamespace()
    # 默认关闭：不会追加 env 模型
    assert [c.name for c in build_execution_candidates(dummy_env_client, "env-m", db_file)] == ["primary"]

    # 开启开关后：队尾追加 env 模型
    updated = store.update_settings({"fallback_to_env": True}, db_file)
    assert updated["fallback_to_env"] is True
    assert [c.name for c in build_execution_candidates(dummy_env_client, "env-m", db_file)] == ["primary", "env"]

    # 端到端验证：primary 429 时自动回退到 env 默认模型
    calls = []

    class RateLimitError(Exception):
        status_code = 429

    async def failing_create(**_kwargs):
        calls.append("primary")
        raise RateLimitError("429 rate limit")

    async def env_ok_create(**_kwargs):
        calls.append("env")
        return SimpleNamespace(output_text=(
            '{"prompt_version":"v1","is_recommended":true,"reason":"env-ok",'
            '"risk_tags":[],"criteria_analysis":{"seller_type":"个人"}}'))

    env_client = SimpleNamespace(
        responses=SimpleNamespace(create=env_ok_create),
        chat=SimpleNamespace(completions=SimpleNamespace(create=env_ok_create)),
    )
    primary_client = SimpleNamespace(
        responses=SimpleNamespace(create=failing_create),
        chat=SimpleNamespace(completions=SimpleNamespace(create=failing_create)),
    )

    monkeypatch.setattr(ai_handler, "client", env_client)
    monkeypatch.setattr(ai_handler, "MODEL_NAME", "env-m")
    monkeypatch.setattr(
        ai_handler,
        "_client_for_candidate",
        lambda c: env_client if c.is_env_default else primary_client,
    )
    result = asyncio.run(ai_handler.get_ai_analysis(
        {"商品信息": {"商品ID": "10", "商品标题": "回退测试"}},
        image_paths=[], prompt_text="请输出 JSON",
    ))
    assert result["reason"] == "env-ok"
    assert calls == ["primary", "env"]

    # 代理路由：公网走代理，内网/localhost 直连
    monkeypatch.setenv("PROXY_URL", "http://127.0.0.1:7890")
    assert resolve_proxy_for_url("https://open.bigmodel.cn/api/paas/v4") == "http://127.0.0.1:7890"
    assert resolve_proxy_for_url("http://192.168.1.10:20128/v1") is None
    assert resolve_proxy_for_url("http://10.0.0.2:8888/v1") is None
    assert resolve_proxy_for_url("http://localhost:8888/v1") is None
