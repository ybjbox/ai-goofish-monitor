"""
前置排除词管理与 AI 复盘推荐服务（fork 独立模块）。

- 独立表 task_exclude_keywords 存储，不改动上游 tasks 表结构。
- 支持抓取前双关拦截：列表页标题命中直接跳过详情页；详情页正文命中跳过卖家采集/图片下载/AI。
- 支持 AI 复盘历史抓取结果：仅消耗 1 次纯文本模型调用分析未推荐商品，
  并在本地用全部历史记录精确回测“可拦截条数”与“是否误伤已推荐商品”。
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
    updated_at TEXT NOT NULL
)
"""


def ensure_exclude_schema(db_path: str | None = None) -> None:
    with sqlite_connection(db_path) as conn:
        conn.execute(_SCHEMA_SQL)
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
            "SELECT task_name, keywords_json, enabled, updated_at FROM task_exclude_keywords WHERE task_name = ?",
            (task_name,),
        ).fetchone()
    if row is None:
        return {
            "task_name": task_name,
            "enabled": True,
            "keywords": [],
            "updated_at": None,
        }
    try:
        raw_keywords = json.loads(row["keywords_json"] or "[]")
    except json.JSONDecodeError:
        raw_keywords = []
    return {
        "task_name": row["task_name"],
        "enabled": bool(row["enabled"]),
        "keywords": normalize_blacklist_keywords(raw_keywords),
        "updated_at": row["updated_at"],
    }


def save_task_exclude_rule(
    task_name: str,
    keywords: list[str] | str,
    enabled: bool = True,
    db_path: str | None = None,
) -> dict[str, Any]:
    ensure_exclude_schema(db_path)
    normalized = normalize_blacklist_keywords(keywords)
    now_iso = datetime.now().isoformat()
    with sqlite_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO task_exclude_keywords (task_name, keywords_json, enabled, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(task_name) DO UPDATE SET
                keywords_json = excluded.keywords_json,
                enabled = excluded.enabled,
                updated_at = excluded.updated_at
            """,
            (task_name, json.dumps(normalized, ensure_ascii=False), 1 if enabled else 0, now_iso),
        )
        conn.commit()
    return get_task_exclude_rule(task_name, db_path)


def match_exclude_keyword(text: str, keywords: list[str] | None) -> str | None:
    """检查文本是否命中任一排除词；命中返回对应排除词，未命中返回 None。"""
    if not text or not keywords:
        return None
    normalized_text = normalize_text(text)
    if not normalized_text:
        return None
    for kw in normalize_blacklist_keywords(keywords):
        if _keyword_matches(kw, normalized_text):
            return kw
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


def _load_history_for_suggestion(filename: str, max_items: int = 150, db_path: str | None = None):
    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT title, is_recommended, raw_json, task_name
            FROM result_items
            WHERE result_filename = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (filename, max(10, min(max_items, 500))),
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
    max_items: int = 150,
    db_path: str | None = None,
) -> dict[str, Any]:
    """调用 1 次纯文本 AI 复盘历史结果，生成带本地精确回测数据的排除词建议。"""
    from src.config import MODEL_NAME, client as default_client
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
    from src.services.ai_model_router import mark_cooldown, should_switch_model

    task_name, task_desc, records = _load_history_for_suggestion(filename, max_items, db_path)
    rule = get_task_exclude_rule(task_name, db_path)
    unrec = [r for r in records if not r["is_recommended"]]
    rec = [r for r in records if r["is_recommended"]]

    if len(unrec) < 3:
        return {
            "filename": filename,
            "task_name": task_name,
            "analyzed_count": len(records),
            "unrecommended_count": len(unrec),
            "recommended_count": len(rec),
            "existing_keywords": rule["keywords"],
            "suggestions": [],
            "message": "当前未推荐历史记录少于 3 条，建议先正常抓取一段时间后再分析。",
        }

    # 精简喂给 AI 的样本列表，控制单次纯文本 token
    unrec_lines = [
        f"- {r['title'][:70]}" + (f" （未推荐原因：{r['reason'][:50]}）" if r["reason"] else "")
        for r in unrec[:100]
    ]
    rec_lines = [f"- {r['title'][:70]}" for r in rec[:30]]

    prompt = (
        "你是闲鱼商品筛选优化助手。请分析以下「未推荐商品」的标题和原因，提炼出一批高价值的【前置排除关键词】，"
        "用于在爬虫抓到标题时直接跳过明显不相关的商品（例如品类完全无关的杂物、明确不符合要求的尺码/颜色/配件/求购/租借等）。\n\n"
        f"任务名称：{task_name}\n"
        f"用户真实需求：{task_desc or '参考以下已推荐与未推荐样本对比'}\n"
        f"当前已配置排除词（请勿重复推荐）：{', '.join(rule['keywords']) or '无'}\n\n"
        "【严禁误伤的已推荐好商品示例（推荐的排除词绝对不能命中这些商品）】：\n"
        + ("\n".join(rec_lines) if rec_lines else "（暂无已推荐样本）")
        + "\n\n【历史未推荐商品样本】：\n"
        + "\n".join(unrec_lines)
        + "\n\n要求：\n"
        "1. 提取 5~18 个简短、高频、精准的中文或英文排除词（如 '显卡'、'鱼竿'、'36码'、'樱花粉'、'求购'），不要写整句。\n"
        "2. 避免过于宽泛导致误伤正常商品的词（不要排除目标品牌名、目标型号名）。\n"
        "3. 严格只输出一个 JSON 对象，格式如下：\n"
        '{"suggestions":[{"keyword":"词","category":"品类无关/尺码不符/颜色不符/其他","reason":"简短理由"}]}'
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
                    max_output_tokens=4096,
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

    suggestions = evaluate_candidate_keywords(
        [s for s in parsed.get("suggestions", []) if isinstance(s, dict)],
        records,
        rule["keywords"],
    )
    return {
        "filename": filename,
        "task_name": task_name,
        "model_used": used_model_name,
        "analyzed_count": len(records),
        "unrecommended_count": len(unrec),
        "recommended_count": len(rec),
        "existing_keywords": rule["keywords"],
        "suggestions": suggestions,
    }
