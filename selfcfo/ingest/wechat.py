"""微信支付官方导出账单解析（CSV UTF-8-BOM / XLSX，前 ~16 行说明自动跳过）。

官方列：交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,
        交易单号,商户单号,备注
金额形如 '¥100.00'；收/支为 '/' 表示中性流水（零钱通存取/提现/还款等）。
退款信息在「当前状态」中：已全额退款 / 已退款(¥5.00) / 对方已退还。
"""
from __future__ import annotations

import re
from pathlib import Path

from .common import (cell, clean_slash, col_index, find_header_row,
                     parse_amount, parse_time, read_rows)

_TOKENS = ("交易时间", "收/支", "金额")


def _refund_from_status(status: str, gross: float) -> float:
    """从状态文本提取退款额：全额退款→gross；部分退款→括号内金额。"""
    if not status:
        return 0.0
    if "已全额退款" in status or "对方已退还" in status or "已退还" in status:
        return gross
    m = re.search(r"已退款[（(][¥￥]?([\d.]+)[)）]", status)
    if m:
        return min(float(m.group(1)), gross)
    return 0.0


def parse(path: str | Path) -> list[dict]:
    rows = read_rows(path)
    h = find_header_row(rows, _TOKENS)
    idx = col_index(rows[h])

    out: list[dict] = []
    for row in rows[h + 1:]:
        if not row or all(not c for c in row):
            continue
        time_s = cell(row, idx, "交易时间")
        if not time_s:
            continue
        gross = parse_amount(cell(row, idx, "金额(元)", "金额"))
        status = clean_slash(cell(row, idx, "当前状态"))
        out.append({
            "platform": "wechat",
            "layout": "std",
            "trade_time": parse_time(time_s),
            "direction_raw": clean_slash(cell(row, idx, "收/支")),
            "gross_amount": gross,
            "refund_amount": _refund_from_status(status, gross),
            "counterparty": clean_slash(cell(row, idx, "交易对方")),
            "goods": clean_slash(cell(row, idx, "商品")),
            "note": clean_slash(cell(row, idx, "备注")),
            "payment_method": clean_slash(cell(row, idx, "支付方式")),
            "platform_order_no": clean_slash(cell(row, idx, "交易单号")),
            "merchant_order_no": clean_slash(cell(row, idx, "商户单号")),
            "raw_type": clean_slash(cell(row, idx, "交易类型")),
            "raw_status": status,
            "platform_category": "",
        })
    return out
