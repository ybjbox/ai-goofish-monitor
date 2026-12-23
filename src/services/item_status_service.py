"""
单条商品按需实时检查在售/已售状态与手动标记服务（fork 独立模块）。

仅在用户手动点击「查是否已售」时对单条商品发起 1 次轻量请求，
绝不在列表加载时自动批量刷闲鱼接口，最大程度避免风控。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import httpx

from src.infrastructure.persistence.sqlite_connection import sqlite_connection

SOLD_MARKERS = (
    "已卖出",
    "已售出",
    "已经被拍下",
    "宝贝已卖掉",
    '"itemStatus":1',
    '"itemStatus":"1"',
    '"soldOut":true',
)
EXPIRED_MARKERS = (
    "宝贝已下架",
    "商品已下架",
    "已删除",
    "商品不存在",
    "该宝贝已失效",
    '"itemStatus":2',
    '"itemStatus":-1',
)
ACTIVE_MARKERS = (
    "我想要",
    "立即购买",
    '"itemStatus":0',
    '"itemStatus":"0"',
)
RISK_MARKERS = (
    "FAIL_SYS_USER_VALIDATE",
    "baxia-dialog",
    "punish",
    "验证码",
    "滑块",
)


def classify_item_page_status(body_text: str) -> str:
    """从闲鱼商品页 HTML/JSON 文本研判状态：sold / expired / active / risk / unknown。"""
    text = body_text or ""
    if any(m in text for m in RISK_MARKERS):
        return "risk"
    if any(m in text for m in SOLD_MARKERS):
        return "sold"
    if any(m in text for m in EXPIRED_MARKERS):
        return "expired"
    if any(m in text for m in ACTIVE_MARKERS):
        return "active"
    return "unknown"


def update_single_item_status(
    filename: str,
    item_id: str,
    new_status: str,
    *,
    note: str = "",
    db_path: str | None = None,
) -> dict[str, Any]:
    if new_status not in ("active", "sold", "expired", "hidden"):
        raise ValueError(f"不支持的状态: {new_status}")

    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, raw_json FROM result_items
            WHERE result_filename = ? AND item_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (filename, str(item_id)),
        ).fetchone()
        if row is None:
            raise LookupError("未找到该商品记录")

        raw = json.loads(row["raw_json"] or "{}")
        now_iso = datetime.now().isoformat()
        raw["live_status_check"] = {
            "status": new_status,
            "checked_at": now_iso,
            "note": note,
        }
        conn.execute(
            "UPDATE result_items SET status = ?, raw_json = ? WHERE id = ?",
            (new_status, json.dumps(raw, ensure_ascii=False), int(row["id"])),
        )
        conn.commit()
    return {
        "filename": filename,
        "item_id": str(item_id),
        "status": new_status,
        "checked_at": now_iso,
        "note": note,
    }


async def check_item_live_status(
    filename: str,
    item_id: str,
    db_path: str | None = None,
) -> dict[str, Any]:
    """按需向闲鱼商品页发起 1 次轻量请求，检测在售/已售/下架状态并落库。"""
    with sqlite_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, link, status, raw_json FROM result_items
            WHERE result_filename = ? AND item_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (filename, str(item_id)),
        ).fetchone()
    if row is None:
        raise LookupError("未找到该商品记录")

    link = str(row["link"] or "").strip()
    if not link:
        raw = json.loads(row["raw_json"] or "{}")
        link = str((raw.get("商品信息") or {}).get("商品链接") or "").strip()
    if not link:
        raise ValueError("该商品缺少链接，无法检查状态")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": "https://www.goofish.com/",
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.get(link, headers=headers)
            body = resp.text
    except httpx.HTTPError as exc:
        return {
            "filename": filename,
            "item_id": str(item_id),
            "detected": "unknown",
            "status": str(row["status"] or "active"),
            "updated": False,
            "message": f"请求闲鱼页面失败（{exc}），可点击外链人工确认或手动标记已售。",
        }

    detected = classify_item_page_status(body)
    if detected in ("sold", "expired", "active"):
        labels = {"sold": "已售出", "expired": "已下架", "active": "在售中"}
        updated = update_single_item_status(
            filename,
            item_id,
            detected,
            note=f"实时检测：{labels[detected]}",
            db_path=db_path,
        )
        return {
            **updated,
            "detected": detected,
            "updated": True,
            "message": f"检测结果：{labels[detected]}",
        }

    if detected == "risk":
        return {
            "filename": filename,
            "item_id": str(item_id),
            "detected": "risk",
            "status": str(row["status"] or "active"),
            "updated": False,
            "message": "闲鱼页面需要验证，未修改状态（可点「去闲鱼查看」或手动标记已售）。",
        }

    return {
        "filename": filename,
        "item_id": str(item_id),
        "detected": "unknown",
        "status": str(row["status"] or "active"),
        "updated": False,
        "message": "页面由前端动态渲染，未能直接识别售出状态（可点「去闲鱼查看」后手动标为已售）。",
    }
