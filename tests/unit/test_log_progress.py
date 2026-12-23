import asyncio
from datetime import datetime

from src.services.item_analysis_dispatcher import ItemAnalysisDispatcher, ItemAnalysisJob
from src.services.log_progress_parser import parse_log_progress_text


def test_dispatcher_tracks_ai_progress_and_prints_verdict(monkeypatch):
    captured: list[str] = []
    monkeypatch.setattr("src.services.item_analysis_dispatcher.log_time", captured.append)
    results = [
        {"is_recommended": True, "reason": "成色很好"},
        {"is_recommended": False, "reason": "码数不符"},
        None,
    ]
    idx = {"i": 0}

    async def fake_seller(_uid):
        return {}

    async def fake_imgs(_id, _urls, _task):
        return []

    async def fake_ai(_record, _imgs, _prompt):
        cur = results[idx["i"]]
        idx["i"] += 1
        return cur

    async def fake_notify(_item, _reason):
        return None

    async def fake_save(_record, _kw):
        return True

    dispatcher = ItemAnalysisDispatcher(
        concurrency=1,
        skip_ai_analysis=False,
        seller_loader=fake_seller,
        image_downloader=fake_imgs,
        ai_analyzer=fake_ai,
        notifier=fake_notify,
        saver=fake_save,
    )

    async def run():
        for n in range(3):
            dispatcher.submit(
                ItemAnalysisJob(
                    keyword="萨洛蒙xt6",
                    task_name="萨洛蒙XT6",
                    decision_mode="ai",
                    analyze_images=False,
                    prompt_text="prompt",
                    keyword_rules=(),
                    final_record={
                        "商品信息": {
                            "商品ID": f"id-{n}",
                            "商品标题": f"萨洛蒙XT6商品{n}",
                            "当前售价": "¥260",
                        }
                    },
                    seller_id=None,
                    zhima_credit_text=None,
                    registration_duration_text="",
                )
            )
        await dispatcher.join()

    asyncio.run(run())
    snap = dispatcher.stats_snapshot()
    assert snap["submitted"] == 3
    assert snap["completed"] == 3
    assert snap["recommended"] == 1
    assert snap["rejected"] == 1
    assert snap["failed"] == 1
    assert snap["pending"] == 0

    out = "\n".join(captured)
    assert "[AI进度 1/3] ✅ 推荐" in out
    assert "[AI进度 2/3] ➖ 不推荐" in out
    assert "[AI进度 3/3] ⚠ 分析失败" in out


def test_parse_structured_log_stages_and_battle_report():
    in_progress_log = """
--- 开始执行监控任务 ---
[ 2026-12-23 23:00:00] 开始处理第 1/5 页 ...
[ 2026-12-23 23:00:10] [抓取进度] 第 1/5 页完成：累计扫描 30 条（新详情 8/20 · 已存在跳过 18 · 前置过滤 4 · 降价重评 1）
[ 2026-12-23 23:00:15] [AI进度 5/8] ✅ 推荐 | ¥260 | 萨洛蒙XT6黑色43码（累计：推荐 2 / 不推荐 2 / 失败 1）
[ 2026-12-23 23:00:20] 等待后台 AI 分析完成（当前已完成 5/8，剩余 3 条）...
"""
    res_analyzing = parse_log_progress_text(
        in_progress_log,
        is_running=True,
        configured_max_pages=5,
        configured_item_limit=20,
        now=datetime(2026, 12, 23, 23, 1, 0),
    )
    assert res_analyzing["stage"] == "analyzing"
    assert res_analyzing["current_page"] == 1
    assert res_analyzing["scanned"] == 30
    assert res_analyzing["new_items"] == 8
    assert res_analyzing["skipped_existing"] == 18
    assert res_analyzing["skipped_prefilter"] == 4
    assert res_analyzing["price_drops"] == 1
    assert res_analyzing["ai_completed"] == 5
    assert res_analyzing["ai_submitted"] == 8
    assert res_analyzing["ai_recommended"] == 2
    assert res_analyzing["ai_rejected"] == 2
    assert res_analyzing["ai_failed"] == 1
    assert res_analyzing["ai_pending"] == 3
    assert res_analyzing["elapsed_seconds"] == 60

    completed_log = in_progress_log + """
[ 2026-12-23 23:02:30] [防风控] 已达到单次运行最多抓取新商品上限 (20 条)，本轮安全收手，剩余商品留待下一轮定时继续抓。
[ 2026-12-23 23:03:15] [本轮战报] 耗时 03:15 | 处理 3/5 页 | 扫描 90 条（新详情 20 / 已存在 55 / 前置拦截 15 / 降价重评 1）| AI 分析 20/20（推荐 3 / 不推荐 16 / 失败 1）
[ 2026-12-23 23:03:15] 任务执行完毕，浏览器将在5秒后自动关闭...
"""
    res_done = parse_log_progress_text(completed_log, is_running=False)
    assert res_done["stage"] == "completed"
    assert res_done["hit_item_limit"] is True
    assert res_done["elapsed_seconds"] == 195
    assert res_done["ai_completed"] == 20
    assert res_done["ai_recommended"] == 3
    assert res_done["ai_pending"] == 0


def test_parse_legacy_log_and_risk_block():
    legacy_log = """
--- 开始执行监控任务 ---
[ 2026-12-23 22:07:00] 开始处理第 1/5 页 ...
[ 2026-12-23 22:07:05] [页内进度 1/30] 商品 'A' 已存在，跳过。
[ 2026-12-23 22:07:06] [页内进度 2/30] [前置过滤-标题] 跳过 '显卡' (命中排除词：显卡)
[ 2026-12-23 22:07:12] 商品已提交后台分析。累计处理 2 个新商品。
   [AI分析] 模型 Agnes AI 第1次尝试成功，响应格式验证通过
   [AI分析] 模型 Agnes AI 第1次尝试成功，响应格式验证通过
[ 2026-12-23 22:08:00] 任务执行完毕，浏览器将在5秒后自动关闭...
"""
    res = parse_log_progress_text(legacy_log, is_running=False)
    assert res["stage"] == "completed"
    assert res["has_structured_ai"] is False
    assert res["skipped_existing"] == 1
    assert res["skipped_prefilter"] == 1
    assert res["new_items"] == 2
    assert res["ai_completed"] == 2
    assert res["ai_pending"] == 0
    assert res["elapsed_seconds"] == 60

    risk_log = """
--- 开始执行监控任务 ---
[ 2026-12-23 18:16:05] 开始处理第 2/5 页 ...
==================== CRITICAL BLOCK DETECTED ====================
检测到闲鱼反爬虫验证 (FAIL_SYS_USER_VALIDATE)，程序将终止。
"""
    res_risk = parse_log_progress_text(risk_log, is_running=False)
    assert res_risk["stage"] == "risk_blocked"
    assert res_risk["risk_blocked"] is True
