"""S4 · 再平衡偏离监控。

当前权重（最新 holdings）vs 目标权重（显式传入 > settings.target_weights > 最大夏普组合），
偏离达到阈值（默认5个百分点）触发建议；只输出建议金额，绝不自动执行交易。
"""
from __future__ import annotations

import json

from .. import behavior
from ..config import SETTINGS
from ..db import get_setting
from .mpt import optimize_from_db, seed_defaults


def check_rebalance(conn, target_weights: dict | None = None,
                    threshold_pp: float | None = None) -> dict:
    rows = conn.execute(
        "SELECT asset_class, SUM(market_value) FROM holdings "
        "WHERE as_of_date=(SELECT MAX(as_of_date) FROM holdings) "
        "GROUP BY asset_class ORDER BY asset_class").fetchall()
    if not rows:
        raise ValueError("holdings 为空，无法计算当前仓位（可先运行演示数据脚本）")
    current = {r[0]: float(r[1]) for r in rows}
    total = sum(current.values())
    cur_w = {c: v / total for c, v in current.items()}

    target_source = "显式传入"
    if target_weights is None:
        stored = get_setting(conn, "target_weights", None)
        if stored:
            target_weights = json.loads(stored)
            target_source = "settings.target_weights"
        else:
            seed_defaults(conn)
            target_weights = optimize_from_db(conn)["max_sharpe"]["weights_by_class"]
            target_source = "最大夏普组合（asset_pool 默认/用户参数）"
    s = sum(target_weights.values())
    if abs(s - 1.0) > 1e-6:
        target_weights = {k: v / s for k, v in target_weights.items()}

    threshold = SETTINGS.rebalance_threshold_pp if threshold_pp is None else float(threshold_pp)
    classes = sorted(set(cur_w) | set(target_weights))
    deviations, trades = {}, []
    for c in classes:
        dev = target_weights.get(c, 0.0) - cur_w.get(c, 0.0)
        deviations[c] = round(dev, 6)
        amt = round(dev * total, 2)
        if abs(amt) >= 0.01:
            trades.append({"asset_class": c, "action": "买入" if amt > 0 else "卖出",
                           "amount": abs(amt)})
    max_dev = max(abs(d) for d in deviations.values())
    triggered = max_dev >= threshold - 1e-12

    flag = None
    if max_dev >= 2 * threshold:
        flag = behavior.detect_drift(conn, max_dev, threshold)

    return {
        "portfolio_value": round(total, 2),
        "current_weights": {c: round(w, 6) for c, w in cur_w.items()},
        "target_weights": {c: round(w, 6) for c, w in target_weights.items()},
        "target_source": target_source,
        "deviations": deviations,
        "max_abs_deviation": round(max_dev, 6),
        "threshold_pp": threshold,
        "triggered": triggered,
        "suggested_trades": trades if triggered else [],
        "behavior_flag": flag,
        "formula": "偏离_i = 目标权重_i - 当前权重_i；触发条件 max|偏离| ≥ 阈值；建议金额_i = 偏离_i × 组合总市值",
        "assumptions": [
            f"目标来源：{target_source}",
            "当前仓位取最新 as_of_date 的 holdings；未计交易成本/税费/冲击成本",
            "建议为再平衡参考，不构成交易指令，系统不执行任何交易",
        ],
        "advice": (f"最大偏离 {max_dev:.1%} ≥ 阈值 {threshold:.1%}，建议评估按建议金额再平衡（仅提示）"
                   if triggered else
                   f"最大偏离 {max_dev:.1%} < 阈值 {threshold:.1%}，无需再平衡"),
    }
