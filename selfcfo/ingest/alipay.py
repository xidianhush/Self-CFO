"""支付宝官方导出账单解析（CSV，GBK/GB18030 编码，表头偏移自动定位）。

兼容两代官方格式：
- 新版列：交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,
          交易状态,交易订单号,商家订单号,备注
- 旧版列：交易号,商家订单号,交易创建时间,付款时间,最近修改时间,交易来源地,类型,
          交易对方,商品名称,金额（元）,收/支,交易状态,服务费（元）,成功退款（元）,备注,资金状态

输出统一的 RawTxn dict 列表（未清洗），交给 normalize.py 标准化。
"""
from __future__ import annotations

from pathlib import Path

from .common import (cell, col_index, find_header_row, parse_amount,
                     parse_time, read_rows)

# 新版必需列 / 旧版必需列（用于表头定位与格式判定）
_NEW_TOKENS = ("交易时间", "收/支", "金额")
_OLD_TOKENS = ("交易号", "收/支", "金额")


def parse(path: str | Path) -> list[dict]:
    rows = read_rows(path)
    try:
        h = find_header_row(rows, _NEW_TOKENS)
        layout = "new"
    except ValueError:
        h = find_header_row(rows, _OLD_TOKENS)
        layout = "old"
    idx = col_index(rows[h])

    out: list[dict] = []
    for row in rows[h + 1:]:
        if not row or all(not c for c in row):
            continue
        joined = "".join(row)
        # 导出文件尾部说明行 / 分隔线
        if joined.startswith("---") or "导出时间" in joined or "交易记录明细列表" in joined:
            continue
        if layout == "new":
            time_s = cell(row, idx, "交易时间")
            order_no = cell(row, idx, "交易订单号")
            merchant_no = cell(row, idx, "商家订单号")
            raw_type = cell(row, idx, "交易分类")
            goods = cell(row, idx, "商品说明")
            pay_method = cell(row, idx, "收/付款方式")
            refund = 0.0
        else:
            time_s = cell(row, idx, "付款时间") or cell(row, idx, "交易创建时间")
            order_no = cell(row, idx, "交易号")
            merchant_no = cell(row, idx, "商家订单号")
            raw_type = cell(row, idx, "类型")
            goods = cell(row, idx, "商品名称")
            pay_method = cell(row, idx, "资金状态")
            refund = parse_amount(cell(row, idx, "成功退款(元)", "成功退款（元）"))
        if not time_s:
            continue
        amount = parse_amount(cell(row, idx, "金额(元)", "金额"))
        out.append({
            "platform": "alipay",
            "layout": layout,
            "trade_time": parse_time(time_s),
            "direction_raw": cell(row, idx, "收/支"),
            "gross_amount": amount,
            "refund_amount": refund,
            "counterparty": cell(row, idx, "交易对方"),
            "goods": goods,
            "note": cell(row, idx, "备注"),
            "payment_method": pay_method,
            "platform_order_no": order_no,
            "merchant_order_no": merchant_no,
            "raw_type": raw_type,
            "raw_status": cell(row, idx, "交易状态"),
            "platform_category": raw_type if layout == "new" else "",
        })
    return out
