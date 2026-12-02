"""标准化：方向判定、内部转账/理财申赎过滤、退款净额、现金流活动标记。

口径约定（利润表）：
- INCOME / EXPENSE 计入收支；EXPENSE 用退款后净额；
- 微信「退款」类收入行 → category=退款调整，核算时冲减支出而非计入收入；
- TRANSFER（内部划转/理财申赎/信用还款）不计收支，仅影响现金流与资产负债；
- FILTERED（未成功交易/全额退款）完全忽略。
"""
from __future__ import annotations

import re

from .classify import classify_row
from .common import dedup_key, txn_id_from_dedup

# 未成功交易状态（注意：支付宝「等待确认收货」是已付款，保留）
_DEAD_STATUS = re.compile(r"交易关闭|交易失败|支付失败|未支付|等待付款|已关闭|创建成功|等待买家付款|已撤销")

# 内部流水模式：(正则, 现金流活动, 过滤原因)。顺序即优先级。
_INTERNAL_PATTERNS: tuple[tuple[re.Pattern, str, str], ...] = (
    (re.compile(r"零钱通|理财通"), "investing", "理财申赎/内部划转(零钱通/理财通)"),
    (re.compile(r"余额宝|余利宝|蚂蚁财富|基金申购|基金赎回|理财赎回|理财申购|定期理财|黄金票"),
     "investing", "理财申赎/内部划转(余额宝/基金等)"),
    (re.compile(r"信用卡还款|花呗还款|借呗|白条还款|还贷|贷款还款|花呗主动还款"),
     "financing", "信用还款(负债清偿,非消费)"),
    (re.compile(r"零钱提现|余额提现|提现到|提现"), "none", "自有账户提现"),
    (re.compile(r"转入零钱|零钱充值|余额充值"), "none", "自有账户充值"),
)

_WECHAT_INTERNAL_TYPES: dict[str, tuple[str, str]] = {
    "零钱通存取": ("investing", "理财申赎/内部划转(零钱通)"),
    "零钱提现": ("none", "自有账户提现"),
    "提现": ("none", "自有账户提现"),
    "信用卡还款": ("financing", "信用还款(负债清偿,非消费)"),
    "零钱充值": ("none", "自有账户充值"),
    "转入零钱": ("none", "自有账户充值"),
}


def _match_internal(text: str, raw_type: str, platform: str):
    if platform == "wechat" and raw_type in _WECHAT_INTERNAL_TYPES:
        act, reason = _WECHAT_INTERNAL_TYPES[raw_type]
        return act, reason
    for pat, act, reason in _INTERNAL_PATTERNS:
        if pat.search(text):
            return act, reason
    return None


def normalize_row(raw: dict) -> dict:
    """RawTxn → 标准账单行（含方向/分类/过滤原因/去重键）。纯确定性。"""
    platform = raw["platform"]
    gross = float(raw["gross_amount"])
    refund = float(raw.get("refund_amount") or 0.0)
    status = raw.get("raw_status", "")
    raw_type = raw.get("raw_type", "")
    direction_raw = raw.get("direction_raw", "")
    # 注意：不含 payment_method —— 「用余额宝/零钱通付款」是真实消费，
    # 只有交易本身是申赎/还款/提现（对方/商品/类型/备注体现）才算内部流水。
    text = " ".join(str(raw.get(k, "")) for k in
                    ("counterparty", "goods", "note", "raw_type"))

    # 支付宝新版：状态「退款成功」表示该笔已退（无独立退款列）
    if platform == "alipay" and "退款成功" in status and refund == 0.0:
        refund = gross

    direction, activity, reason = "EXPENSE", "operating", ""

    # 1) 未成功交易
    if _DEAD_STATUS.search(status):
        direction, activity, reason = "FILTERED", "none", f"交易未成功({status})"
    # 2) 收益类收入（理财收益是真实收入，不是内部划转）
    elif direction_raw == "收入" and re.search(r"收益发放|收益|利息|分红", text):
        direction, activity = "INCOME", "investing"
    # 3) 内部流水
    elif (hit := _match_internal(text, raw_type, platform)) is not None:
        direction, (activity, reason) = "TRANSFER", hit
    elif direction_raw == "不计收支":
        direction, activity, reason = "TRANSFER", "none", "平台标记不计收支"
    elif direction_raw in ("/", "") and platform == "wechat":
        direction, activity, reason = "TRANSFER", "none", "中性流水(不计收支)"
    # 4) 正常收支
    elif direction_raw == "收入":
        direction, activity = "INCOME", "operating"
    elif direction_raw == "支出":
        direction, activity = "EXPENSE", "operating"
    else:
        direction, activity, reason = "TRANSFER", "none", f"未知收支标记({direction_raw})"

    # 5) 退款净额化
    if direction in ("INCOME", "EXPENSE") and refund > 0:
        if refund >= gross:
            direction, activity, reason = "FILTERED", "none", "已全额退款"
        # 部分退款：保留方向，amount 取净额

    amount = round(gross - refund, 2) if direction in ("INCOME", "EXPENSE") else round(gross, 2)

    # 6) 分类（仅对计入收支的行；TRANSFER/FILTERED 给固定标签便于审计）
    if direction in ("INCOME", "EXPENSE"):
        if raw_type == "退款" or "退款" in raw.get("platform_category", ""):
            category, source, conf = "退款调整", "rule", 0.95
        else:
            category, source, conf = classify_row(
                raw.get("counterparty", ""), raw.get("goods", ""), raw.get("note", ""),
                raw_type, direction, raw.get("platform_category", ""))
    elif direction == "TRANSFER":
        category, source, conf = "内部划转", "rule", 1.0
    else:
        category, source, conf = "已过滤", "rule", 1.0

    key = dedup_key(platform, raw.get("platform_order_no", ""), raw["trade_time"],
                    gross, raw.get("counterparty", ""), raw.get("note", ""))
    return {
        "txn_id": txn_id_from_dedup(key),
        "dedup_key": key,
        "trade_time": raw["trade_time"].to_pydatetime(),
        "direction": direction,
        "flow_activity": activity,
        "gross_amount": round(gross, 2),
        "refund_amount": round(refund, 2),
        "amount": amount,
        "category": category,
        "category_source": source,
        "counterparty": raw.get("counterparty", ""),
        "goods": raw.get("goods", ""),
        "note": raw.get("note", ""),
        "channel": platform,
        "payment_method": raw.get("payment_method", ""),
        "platform_order_no": raw.get("platform_order_no", ""),
        "merchant_order_no": raw.get("merchant_order_no", ""),
        "raw_type": raw_type,
        "raw_status": status,
        "filter_reason": reason,
    }


def normalize(raw_rows: list[dict]) -> list[dict]:
    return [normalize_row(r) for r in raw_rows]
