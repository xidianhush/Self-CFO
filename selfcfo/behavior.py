"""行为纠偏（规则版，确定性可复现）。

S2 先落地「冲动消费」检测；追涨杀跌需仓位历史(S4)、锚定效应需决策输入(S3)，后续挂接。
规则（阈值见 config.SETTINGS）：
- 深夜消费：凌晨 0-5 点（含0不含5）的支出，当月累计 >=3 笔 → 提示；
- 同日同类高频：同一天同一支出分类 >=3 笔 → 提示。
flag_id 由 规则+月份+证据键 确定性派生，重复检测不产生重复记录。
"""
from __future__ import annotations

import hashlib
import json

from .config import SETTINGS
from .db import query_df


def _flag_id(kind: str, month: str, key: str) -> str:
    return "bf_" + hashlib.sha1(f"{kind}|{month}|{key}".encode("utf-8")).hexdigest()[:16]


def _insert_flag(conn, kind: str, month: str, key: str, severity: str,
                 evidence: dict, advice: str) -> dict | None:
    fid = _flag_id(kind, month, key)
    exists = conn.execute("SELECT 1 FROM behavior_flags WHERE flag_id=?", [fid]).fetchone()
    if exists:
        return None
    conn.execute(
        "INSERT INTO behavior_flags(flag_id,kind,severity,evidence_json,advice,resolved) "
        "VALUES (?,?,?,?,?,FALSE)",
        [fid, kind, severity, json.dumps(evidence, ensure_ascii=False), advice])
    return {"flag_id": fid, "kind": kind, "severity": severity,
            "evidence": evidence, "advice": advice}


def detect_impulse(conn, month: str) -> list[dict]:
    lo, hi = SETTINGS.impulse_late_hour_range
    thr = SETTINGS.impulse_same_day_count
    flags: list[dict] = []

    late = query_df(
        "SELECT txn_id, trade_time, amount, category, counterparty FROM transactions "
        "WHERE direction='EXPENSE' AND strftime(trade_time,'%Y-%m')=? "
        "AND hour(trade_time) >= ? AND hour(trade_time) < ? ORDER BY trade_time",
        [month, lo, hi], conn=conn)
    if len(late) >= thr:
        f = _insert_flag(
            conn, "impulse_late_night", month, "late", "warn",
            {"month": month, "count": len(late),
             "txns": [{"id": r.txn_id, "time": str(r.trade_time),
                       "amount": float(r.amount), "category": r.category}
                      for _, r in late.iterrows()]},
            f"本月凌晨{lo}-{hi}点有{len(late)}笔支出。深夜决策易受疲劳/情绪影响，"
            f"建议大件消费放到白天冷静期后再决定（提示仅基于时间规律，不构成对具体消费的否定）。")
        if f:
            flags.append(f)

    freq = query_df(
        "SELECT strftime(trade_time,'%Y-%m-%d') AS d, category, COUNT(*) AS n, "
        "SUM(amount) AS total FROM transactions "
        "WHERE direction='EXPENSE' AND strftime(trade_time,'%Y-%m')=? "
        "GROUP BY d, category HAVING COUNT(*) >= ? ORDER BY d, category",
        [month, thr], conn=conn)
    for _, r in freq.iterrows():
        f = _insert_flag(
            conn, "impulse_same_day", month, f"{r.d}|{r.category}", "info",
            {"date": r.d, "category": r.category, "count": int(r.n),
             "total": float(r.total)},
            f"{r.d} 当天「{r.category}」支出{int(r.n)}笔合计{float(r.total):.2f}元。"
            f"高频同类小额支出可能存在冲动/无意识消费，建议回看是否必要。")
        if f:
            flags.append(f)
    return flags


def detect_anchor(conn, decision_id: str, inputs: dict) -> dict | None:
    """锚定效应检测（S3 挂接）：决策输入若带「原价/锚定价」且折扣深度>=30%，
    提示警惕锚定偏差——判断应基于绝对持有成本/NPV，而非折扣幅度。
    仅提示，不改变决策结论本身（保持可复现）。"""
    anchor = inputs.get("anchor_price")
    price = inputs.get("price")
    if anchor is None or price is None:
        return None
    try:
        anchor, price = float(anchor), float(price)
    except (TypeError, ValueError):
        return None
    if anchor <= 0 or price <= 0 or anchor <= price:
        return None
    depth = (anchor - price) / anchor
    if depth < 0.30:
        return None
    month = str(inputs.get("month") or "n/a")
    return _insert_flag(
        conn, "anchoring_discount", month, decision_id, "warn",
        {"decision_id": decision_id, "anchor_price": anchor, "price": price,
         "discount_depth": round(depth, 4)},
        f"该决策输入了锚定价{anchor:.2f}元、折扣深度{depth:.0%}。"
        f"「省了多少」是相对锚点的心理账户，容易诱发冲动购买；"
        f"请以绝对持有成本/NPV 结论为准，并确认没有它生活是否受影响。")


def detect_drift(conn, max_dev: float, threshold: float) -> dict | None:
    """配置纪律偏离（S4 挂接，追涨杀跌的简化代理指标）。

    MVP 无逐日行情与仓位成交流水，用「当前仓位对目标的最大偏离 ≥ 2×再平衡阈值」
    作为隐性追涨杀跌/纪律松弛的代理信号：涨多的资产权重被动抬升而不调回，
    等价于「让市场情绪替你做配置」。仅提示，不构成交易指令。
    """
    row = conn.execute("SELECT strftime(MAX(as_of_date),'%Y-%m') FROM holdings").fetchone()
    month = row[0] if row and row[0] else "n/a"
    return _insert_flag(
        conn, "allocation_drift", month, "drift", "warn",
        {"max_abs_deviation": round(float(max_dev), 6),
         "threshold_pp": float(threshold), "proxy_note": "偏离度为追涨杀跌的简化代理指标"},
        f"当前仓位对目标配置最大偏离 {max_dev:.1%}（≥2×阈值 {threshold:.1%}）。"
        f"长期不调回偏离等于让市场涨跌替你决定配置（隐性追涨杀跌）。"
        f"建议按再平衡建议评估调回目标权重；本提示不构成交易指令。")
