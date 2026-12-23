"""
老商品降价自动重评判定与价格查询服务（fork 独立模块）。

完全搭便车复用搜索页已有价格，不额外增加闲鱼请求：
当已入库的在售商品再次出现在搜索页且降价同时达到金额与比例双阈值时，
触发重新抓取详情、AI 重评与降价提醒通知。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.infrastructure.persistence.storage_names import build_result_filename
from src.services.price_history_service import parse_price_value


@dataclass(frozen=True)
class PriceDropInfo:
    old_price: float
    new_price: float
    drop_amount: float
    drop_percent: float
    detected_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_price": self.old_price,
            "new_price": self.new_price,
            "drop_amount": self.drop_amount,
            "drop_percent": self.drop_percent,
            "detected_at": self.detected_at,
        }


def load_active_item_prices(
    keyword: str,
    db_path: str | None = None,
) -> dict[str, float]:
    """加载结果集中所有在售（status='active'）历史商品的 {link_unique_key: price}。"""
    filename = build_result_filename(keyword)
    with sqlite_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT link_unique_key, price FROM result_items
            WHERE result_filename = ? AND status = 'active' AND price IS NOT NULL
            """,
            (filename,),
        ).fetchall()
    prices: dict[str, float] = {}
    for row in rows:
        key = row["link_unique_key"]
        price = row["price"]
        if key and price is not None and float(price) > 0:
            prices[str(key)] = float(price)
    return prices


def evaluate_price_drop(
    old_price: float | None,
    new_price_raw: Any,
    *,
    min_amount: float = 10.0,
    min_percent: float = 2.0,
) -> PriceDropInfo | None:
    """判断是否同时满足最小降价金额与最小降价比例阈值。"""
    if old_price is None or old_price <= 0:
        return None
    new_price = (
        float(new_price_raw)
        if isinstance(new_price_raw, (int, float))
        else parse_price_value(new_price_raw)
    )
    if new_price is None or new_price <= 0 or new_price >= old_price:
        return None

    drop_amount = round(old_price - new_price, 2)
    drop_percent = round((drop_amount / old_price) * 100.0, 2)
    if drop_amount < max(0.0, float(min_amount)):
        return None
    if drop_percent < max(0.0, float(min_percent)):
        return None

    return PriceDropInfo(
        old_price=round(old_price, 2),
        new_price=round(new_price, 2),
        drop_amount=drop_amount,
        drop_percent=drop_percent,
        detected_at=datetime.now().isoformat(),
    )
