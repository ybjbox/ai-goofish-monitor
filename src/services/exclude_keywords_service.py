"""
前置过滤规则（黑名单排除词 + 白名单必含词）管理与 AI 全库复盘推荐服务（fork 独立模块）。

- 独立表 task_exclude_keywords 存储，不改动上游 tasks 表结构。
- 黑名单排除词（enabled + keywords）：命中任一即跳过。
- 白名单必含词（include_enabled + include_keywords）：开启且非空时，必须至少命中其中一个才保留，
  可一次性拦截所有跨品类杂物（如搜 xt6 混入的显卡/车顶箱/锂电池/手机壳等）。
- AI 复盘一次扫描最多 500 条历史记录，自动跳过已被当前规则拦掉的记录，
  同时提炼最简短通杀排除词根（最多 30 个）与推荐必含词白名单，并做全库精确回测防误伤。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.keyword_rule_engine import normalize_text
from src.services.result_blacklist_service import (
    _keyword_matches,
    normalize_blacklist_keywords,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS task_exclude_keywords (
    task_name TEXT PRIMARY KEY,
    keywords_json TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    include_keywords_json TEXT NOT NULL DEFAULT '[]',
    include_enabled INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
)
"""


def ensure_exclude_schema(db_path: str | None = None) -> None:
    with sqlite_connection(db_path) as conn:
        conn.execute(_SCHEMA_SQL)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(task_exclude_keywords)").fetchall()]
        if "include_keywords_json" not in cols:
            conn.execute(
                "ALTER TABLE task_exclude_keywords ADD COLUMN include_keywords_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "include_enabled" not in cols:
            conn.execute(
                "ALTER TABLE task_exclude_keywords ADD COLUMN include_enabled INTEGER NOT NULL DEFAULT 0"
            )
        conn.commit()


def resolve_task_name_for_result_file(filename: str, db_path: str | None = None) -> str:
    """按结果文件名反查最新关联的 task_name；找不到则回退用文件名本身。"""
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT task_name FROM result_items
            WHERE result_filename = ? AND task_name IS NOT NULL AND task_name != ''
            ORDER BY id DESC LIMIT 1
            """,
            (filename,),
        ).fetchone()
    if row and row["task_name"]:
        return str(row["task_name"])
    return filename


def get_task_exclude_rule(task_name: str, db_path: str | None = None) -> dict[str, Any]:
    ensure_exclude_schema(db_path)
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT task_name, keywords_json, enabled,
                   include_keywords_json, include_enabled, updated_at
            FROM task_exclude_keywords WHERE task_name = ?
            """,
            (task_name,),
        ).fetchone()
    if row is None:
        return {
            "task_name": task_name,
            "enabled": True,
            "keywords": [],
            "include_enabled": False,
            "include_keywords": [],
            "updated_at": None,
        }
    try:
        raw_keywords = json.loads(row["keywords_json"] or "[]")
    except json.JSONDecodeError:
        raw_keywords = []
    try:
        raw_include = json.loads(row["include_keywords_json"] or "[]")
    except json.JSONDecodeError:
        raw_include = []
    return {
        "task_name": row["task_name"],
        "enabled": bool(row["enabled"]),
        "keywords": normalize_blacklist_keywords(raw_keywords),
        "include_enabled": bool(row["include_enabled"]),
        "include_keywords": normalize_blacklist_keywords(raw_include),
        "updated_at": row["updated_at"],
    }


def save_task_exclude_rule(
    task_name: str,
    keywords: list[str] | str,
    enabled: bool = True,
    db_path: str | None = None,
    *,
    include_keywords: list[str] | str | None = None,
    include_enabled: bool | None = None,
) -> dict[str, Any]:
    ensure_exclude_schema(db_path)
    existing = get_task_exclude_rule(task_name, db_path)
    normalized = normalize_blacklist_keywords(keywords)
    norm_include = (
        existing["include_keywords"]
        if include_keywords is None
        else normalize_blacklist_keywords(include_keywords)
    )
    eff_include_enabled = (
        existing["include_enabled"] if include_enabled is None else bool(include_enabled)
    )
    now_iso = datetime.now().isoformat()
    with sqlite_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO task_exclude_keywords
                (task_name, keywords_json, enabled, include_keywords_json, include_enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_name) DO UPDATE SET
                keywords_json = excluded.keywords_json,
                enabled = excluded.enabled,
                include_keywords_json = excluded.include_keywords_json,
                include_enabled = excluded.include_enabled,
                updated_at = excluded.updated_at
            """,
            (
                task_name,
                json.dumps(normalized, ensure_ascii=False),
                1 if enabled else 0,
                json.dumps(norm_include, ensure_ascii=False),
                1 if eff_include_enabled else 0,
                now_iso,
            ),
        )
        conn.commit()
    return get_task_exclude_rule(task_name, db_path)


def match_exclude_keyword(text: str, keywords: list[str] | None) -> str | None:
    """检查文本是否命中任一关键词；命中返回对应词，未命中返回 None。"""
    if not text or not keywords:
        return None
    normalized_text = normalize_text(text)
    if not normalized_text:
        return None
    for kw in normalize_blacklist_keywords(keywords):
        if _keyword_matches(kw, normalized_text):
            return kw
    return None


def evaluate_pre_filter(text: str, rule: dict[str, Any]) -> str | None:
    """
    综合前置过滤检查：返回拦截原因字符串，放行返回 None。
    1) 命中黑名单排除词 -> 拦截
    2) 开启白名单必含词且未命中任一必含词 -> 拦截
    """
    if rule.get("enabled") and rule.get("keywords"):
        hit = match_exclude_keyword(text, rule["keywords"])
        if hit:
            return f"命中排除词：{hit}"
    if rule.get("include_enabled") and rule.get("include_keywords"):
        hit_inc = match_exclude_keyword(text, rule["include_keywords"])
        if hit_inc is None:
            return "未命中任一必含词"
    return None


def evaluate_candidate_keywords(
    candidates: list[dict[str, Any]],
    records: list[dict[str, Any]],
    existing_keywords: list[str] | None = None,
) -> list[dict[str, Any]]:
    """用全部历史记录精确回测 AI 推荐的每个排除词，算出拦截数、误伤数和示例标题。"""
    existing_set = set(normalize_blacklist_keywords(existing_keywords or []))
    seen: set[str] = set()
    evaluated: list[dict[str, Any]] = []

    for item in candidates:
        raw_kw = str(item.get("keyword") or "").strip()
        norm_list = normalize_blacklist_keywords([raw_kw])
        if not norm_list:
            continue
        kw = norm_list[0]
        if kw in seen or kw in existing_set:
            continue
        seen.add(kw)

        unrec_hits = 0
        rec_hits = 0
        samples: list[str] = []
        for rec in records:
            text = rec.get("text") or ""
            if match_exclude_keyword(text, [kw]) is None:
                continue
            if rec.get("is_recommended"):
                rec_hits += 1
            else:
                unrec_hits += 1
                if len(samples) < 2 and rec.get("title"):
                    samples.append(str(rec["title"])[:60])

        if unrec_hits <= 0:
            continue

        evaluated.append(
            {
                "keyword": kw,
                "reason": str(item.get("reason") or "历史结果中频繁出现的不相关特征")[:120],
                "category": str(item.get("category") or "不相关特征")[:24],
                "unrecommended_hits": unrec_hits,
                "recommended_hits": rec_hits,
                "safe_default": rec_hits == 0,
                "sample_titles": samples,
            }
        )

    evaluated.sort(key=lambda x: (x["recommended_hits"] > 0, -x["unrecommended_hits"], x["keyword"]))
    return evaluated


def evaluate_include_whitelist(
    include_keywords: list[str],
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    """回测一组必含词白名单：计算能一次性拦掉多少未推荐杂物、是否会误伤已推荐商品。"""
    normalized = normalize_blacklist_keywords(include_keywords)
    if not normalized:
        return {
            "keywords": [],
            "blocked_unrecommended": 0,
            "missed_recommended": 0,
            "safe_default": True,
            "sample_blocked_titles": [],
        }

    blocked_unrec = 0
    missed_rec = 0
    samples: list[str] = []
    for rec in records:
        hit = match_exclude_keyword(rec.get("text") or "", normalized)
        if hit is not None:
            continue
        if rec.get("is_recommended"):
            missed_rec += 1
        else:
            blocked_unrec += 1
            if len(samples) < 3 and rec.get("title"):
                samples.append(str(rec["title"])[:60])

    return {
        "keywords": normalized,
        "blocked_unrecommended": blocked_unrec,
        "missed_recommended": missed_rec,
        "safe_default": missed_rec == 0,
        "sample_blocked_titles": samples,
    }


def _load_history_for_suggestion(filename: str, max_items: int = 500, db_path: str | None = None):
    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT title, is_recommended, raw_json, task_name
            FROM result_items
            WHERE result_filename = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (filename, max(10, min(max_items, 800))),
        ).fetchall()

        task_name = rows[0]["task_name"] if rows and rows[0]["task_name"] else filename
        task_desc = ""
        task_row = conn.execute(
            "SELECT description, keyword FROM tasks WHERE task_name = ? LIMIT 1",
            (task_name,),
        ).fetchone()
        if task_row:
            task_desc = str(task_row["description"] or "")

    records: list[dict[str, Any]] = []
    for r in rows:
        title = str(r["title"] or "").strip()
        reason = ""
        desc_text = ""
        try:
            raw = json.loads(r["raw_json"] or "{}")
            ai = raw.get("ai_analysis") or {}
            reason = str(ai.get("reason") or "").strip()[:100]
            item_info = raw.get("商品信息") or {}
            if not title:
                title = str(item_info.get("商品标题") or "").strip()
            desc_text = str(item_info.get("商品描述") or "").strip()[:120]
        except json.JSONDecodeError:
            pass
        if not title:
            continue
        records.append(
            {
                "title": title,
                "text": f"{title} {desc_text}".strip(),
                "is_recommended": bool(r["is_recommended"]),
                "reason": reason,
            }
        )
    return task_name, task_desc, records


async def suggest_exclude_keywords(
    filename: str,
    max_items: int = 500,
    db_path: str | None = None,
) -> dict[str, Any]:
    """调用 1 次纯文本 AI 全库复盘（最多 500 条），同时推荐通杀排除词根与必含词白名单。"""
    from src.config import MODEL_NAME, client as default_client
    from src.services.ai_model_router import mark_cooldown, should_switch_model
    from src.services.ai_rate_executor import (
        build_execution_candidates,
        get_client_for_candidate,
    )
    from src.services.ai_rate_limiter import estimate_input_tokens, get_rate_limiter
    from src.services.ai_request_compat import (
        CHAT_COMPLETIONS_API_MODE,
        RESPONSES_API_MODE,
        build_ai_request_params,
        create_ai_response_async,
        is_chat_completions_api_unsupported_error,
        is_json_output_unsupported_error,
    )
    from src.services.ai_response_parser import (
        extract_ai_response_content,
        parse_ai_response_json,
    )

    task_name, task_desc, records = _load_history_for_suggestion(filename, max_items, db_path)
    rule = get_task_exclude_rule(task_name, db_path)
    unrec_all = [r for r in records if not r["is_recommended"]]
    rec_all = [r for r in records if r["is_recommended"]]

    if len(unrec_all) < 3:
        return {
            "filename": filename,
            "task_name": task_name,
            "analyzed_count": len(records),
            "unrecommended_count": len(unrec_all),
            "recommended_count": len(rec_all),
            "existing_keywords": rule["keywords"],
            "suggestions": [],
            "include_recommendation": None,
            "message": "当前未推荐历史记录少于 3 条，建议先正常抓取一段时间后再分析。",
        }

    # 先在本地过滤掉已被现有规则拦住的记录，让 AI 100% 聚焦在“漏网杂物”上！
    remaining_unrec = [r for r in unrec_all if evaluate_pre_filter(r["text"], rule) is None]
    sample_unrec = remaining_unrec if len(remaining_unrec) >= 3 else unrec_all

    # 紧凑去重标题喂给 AI（最多 400 条纯标题，约 5~6k token，1 次免费调用全覆盖）
    unrec_lines = [f"- {r['title'][:45]}" for r in sample_unrec[:400]]
    rec_lines = [f"- {r['title'][:55]}" for r in rec_all[:30]]

    prompt = (
        "你是闲鱼商品前置过滤优化专家。请一次性全面扫描下面所有「漏网未推荐商品」标题，"
        "产出两部分高价值过滤规则：\n"
        "A) 【排除词黑名单 suggestions】：提炼 8~30 个**最简短通杀词根**来拦截杂物与不符商品。\n"
        "   - 关键要求：同类杂物尽量合并为最短通杀词根！例如看到“车顶行李箱”和“车顶行李架”，直接输出“车顶”；"
        "看到“技嘉1050显卡”“GTX750TI”，输出“显卡”“gtx”；看到“锂电池”“电池”，输出“电池”；看到“吸尘器”“水滴轮”“路亚竿”，逐个覆盖！\n"
        "   - 绝不能排除目标商品的品牌名或正常型号词。\n"
        "B) 【必含词白名单 include_keywords】：提炼 4~10 个目标商品几乎必含的品类/品牌词（满足任一即保留，用于一网打尽所有跨品类无关商品），"
        "例如找萨洛蒙鞋时给 [\"萨洛蒙\",\"salomon\",\"越野\",\"跑鞋\",\"运动鞋\",\"鞋\",\"码\"]。\n\n"
        f"任务名称：{task_name}\n"
        f"用户真实需求：{task_desc or '参考任务名称与已推荐样本'}\n"
        f"当前已配置排除词（请勿重复）：{', '.join(rule['keywords']) or '无'}\n\n"
        "【严禁误伤的已推荐好商品示例】：\n"
        + ("\n".join(rec_lines) if rec_lines else "（暂无已推荐样本）")
        + f"\n\n【尚未被拦截的未推荐商品标题（共 {len(unrec_lines)} 条）】：\n"
        + "\n".join(unrec_lines)
        + "\n\n严格只输出一个 JSON 对象：\n"
        '{"include_keywords":["词1","词2"],'
        '"suggestions":[{"keyword":"最短通杀词根","category":"品类无关/尺码不符/颜色不符/高仿风险/其他","reason":"简短理由"}]}'
    )

    candidates = build_execution_candidates(default_client, MODEL_NAME, db_path)
    if not candidates:
        raise RuntimeError("未配置可用的 AI 模型，请先在「设置 → AI 模型」中配置。")

    limiter = get_rate_limiter()
    messages = [{"role": "user", "content": prompt}]
    est_tokens = estimate_input_tokens(prompt, 0)
    last_exc: Exception | None = None
    parsed: dict[str, Any] | None = None
    used_model_name = ""

    for idx, candidate in enumerate(candidates):
        candidate_client = get_client_for_candidate(candidate, default_client)
        api_mode = CHAT_COMPLETIONS_API_MODE
        use_json = True
        for _attempt in range(2):
            try:
                params = build_ai_request_params(
                    api_mode,
                    model=candidate.model,
                    messages=messages,
                    temperature=0.2,
                    max_output_tokens=6000,
                    enable_json_output=use_json,
                )
                async with limiter.slot(
                    candidate.model_key,
                    preset_id=candidate.preset_id,
                    estimated_tokens=est_tokens,
                ):
                    resp = await create_ai_response_async(candidate_client, api_mode, params)
                text = extract_ai_response_content(resp)
                data = parse_ai_response_json(text)
                if isinstance(data, dict) and isinstance(data.get("suggestions"), list):
                    parsed = data
                    used_model_name = candidate.name
                    break
                raise ValueError("AI 未返回包含 suggestions 数组的 JSON。")
            except Exception as exc:
                last_exc = exc
                if api_mode == CHAT_COMPLETIONS_API_MODE and is_chat_completions_api_unsupported_error(exc):
                    api_mode = RESPONSES_API_MODE
                    continue
                if use_json and is_json_output_unsupported_error(exc):
                    use_json = False
                    continue
                if should_switch_model(exc) and idx < len(candidates) - 1:
                    mark_cooldown(candidate, exc, db_path)
                    break
                break
        if parsed is not None:
            break

    if parsed is None:
        raise RuntimeError(f"AI 分析排除词失败: {last_exc}")

    # 用全部历史记录做精确回测（既看新增覆盖，也确保绝不误伤任何已推荐商品）
    suggestions = evaluate_candidate_keywords(
        [s for s in parsed.get("suggestions", []) if isinstance(s, dict)],
        records,
        rule["keywords"],
    )
    raw_include_kws = parsed.get("include_keywords")
    include_rec = (
        evaluate_include_whitelist(raw_include_kws, records)
        if isinstance(raw_include_kws, list) and raw_include_kws
        else None
    )
    return {
        "filename": filename,
        "task_name": task_name,
        "model_used": used_model_name,
        "analyzed_count": len(records),
        "unrecommended_count": len(unrec_all),
        "remaining_unblocked_count": len(remaining_unrec),
        "recommended_count": len(rec_all),
        "existing_keywords": rule["keywords"],
        "suggestions": suggestions,
        "include_recommendation": include_rec,
    }
