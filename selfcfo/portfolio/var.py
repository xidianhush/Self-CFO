"""S4 · 历史模拟法 VaR / ES。

组合期间收益 r_p = R·w；VaR(c) = -quantile(r_p, 1-c)（线性插值分位数），
ES(c) = 超过 VaR 阈值的尾部损失均值。输出比率与金额两口径。
"""
from __future__ import annotations

import numpy as np

from ..config import SETTINGS


def historical_var(returns, weights, portfolio_value: float = 1.0,
                   confidences=None) -> dict:
    """returns: T×N 期间收益矩阵；weights: N 维权重（自动归一化）。"""
    R = np.asarray(returns, dtype=float)
    w = np.asarray(weights, dtype=float)
    if R.ndim == 1:
        R = R.reshape(-1, 1)
    if R.shape[1] != len(w):
        raise ValueError("收益矩阵列数与权重维度不一致")
    if R.shape[0] < 10:
        raise ValueError("历史样本不足 10 期，历史模拟法不可靠")
    if np.any(w < -1e-9):
        raise ValueError("仅做多组合：权重不能为负")
    s = w.sum()
    if abs(s - 1.0) > 1e-9:
        w = w / s  # 归一化并记录
    confidences = SETTINGS.var_confidences if confidences is None else tuple(confidences)
    rp = R @ w
    out = {}
    for c in confidences:
        if not 0 < c < 1:
            raise ValueError("置信度须在 (0,1)")
        q = float(np.quantile(rp, 1.0 - c, method="linear"))
        var_rate = -q
        tail = rp[rp <= q]
        es_rate = float(-tail.mean()) if len(tail) else var_rate
        out[f"{int(round(c * 100))}%"] = {
            "var_rate": round(var_rate, 6),
            "var_amount": round(var_rate * portfolio_value, 2),
            "es_rate": round(es_rate, 6),
            "es_amount": round(es_rate * portfolio_value, 2),
            "tail_obs": int(len(tail)),
        }
    return {
        "n_obs": int(R.shape[0]),
        "portfolio_value": float(portfolio_value),
        "results": out,
        "formula": "r_p=R·w；VaR(c)=-quantile(r_p,1-c)（线性插值）；ES(c)=-mean(r_p | r_p≤quantile)",
        "assumptions": [
            "历史样本代表未来分布（历史模拟法核心假设），不含波动率聚集/肥尾修正",
            "持有期=1个样本期间；多期换算需另行假设（如√t法则），本工具不自动外推",
            "权重归一化、仅做多；未计交易成本与流动性折价",
            "VaR 不是最大可能损失，极端情形可超出（ES 给出尾部均值）",
        ],
    }


def load_returns(conn, classes) -> tuple[list[str], np.ndarray]:
    """从 asset_returns 读取指定资产类别的日频收益面板（按期间排序）。"""
    ph = ",".join(["?"] * len(classes))
    rows = conn.execute(
        f"SELECT period, asset_class, return_rate FROM asset_returns "
        f"WHERE asset_class IN ({ph}) ORDER BY period, asset_class", list(classes)).fetchall()
    if not rows:
        raise ValueError("asset_returns 无数据（可先运行 samples/make_portfolio_demo.py）")
    periods = sorted({r[0] for r in rows})
    idx = {p: i for i, p in enumerate(periods)}
    cidx = {c: j for j, c in enumerate(classes)}
    R = np.full((len(periods), len(classes)), np.nan)
    for p, c, r in rows:
        R[idx[p], cidx[c]] = float(r)
    if np.isnan(R).any():
        miss = [(periods[i], classes[j]) for i, j in zip(*np.where(np.isnan(R)))]
        raise ValueError(f"收益面板存在缺口（前5个）：{miss[:5]}")
    return periods, R


def var_from_db(conn, classes=None, portfolio_value: float = 1.0,
                confidences=None) -> dict:
    """默认用最新 holdings 的类别与市值作为权重与组合价值。"""
    if classes is None:
        rows = conn.execute(
            "SELECT asset_class, SUM(market_value) FROM holdings "
            "WHERE as_of_date=(SELECT MAX(as_of_date) FROM holdings) "
            "GROUP BY asset_class ORDER BY asset_class").fetchall()
        if not rows:
            raise ValueError("holdings 为空，无法确定组合（可先运行演示数据脚本）")
        classes = [r[0] for r in rows]
        values = np.array([float(r[1]) for r in rows])
        portfolio_value = float(values.sum())
        weights = values / values.sum()
    else:
        weights = np.full(len(classes), 1.0 / len(classes))
    periods, R = load_returns(conn, classes)
    out = historical_var(R, weights, portfolio_value, confidences)
    out["assets"] = list(classes)
    out["weights"] = [round(float(x), 6) for x in weights]
    out["sample_range"] = [periods[0], periods[-1]]
    return out
