"""S4 · 均值-方差投资组合（MPT）。

仅做多（0≤w≤1，Σw=1），scipy SLSQP 约束优化，固定多起点 → 完全可复现。
输出：最小方差组合、最大夏普组合、有效前沿点列，全部附公式与假设。
红线：只输出大类资产配置比例，不涉及任何具体投资标的。
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import minimize

from ..config import SETTINGS
from ..db import get_setting

# 保守默认参数（经验假设，非预测；可在 asset_pool/corr_matrix 表中覆盖）
DEFAULT_ASSET_POOL = [
    {"asset_class": "现金", "exp_return_annual": 0.015, "vol_annual": 0.01,
     "note": "货币基金类；收益≈名义无风险利率，波动极小（假设）"},
    {"asset_class": "债券", "exp_return_annual": 0.030, "vol_annual": 0.04,
     "note": "综合债类；保守假设"},
    {"asset_class": "A股", "exp_return_annual": 0.060, "vol_annual": 0.20,
     "note": "宽基权益类；长期保守假设，非预测"},
    {"asset_class": "海外股票", "exp_return_annual": 0.060, "vol_annual": 0.18,
     "note": "宽基权益类；长期保守假设，非预测"},
    {"asset_class": "黄金", "exp_return_annual": 0.030, "vol_annual": 0.15,
     "note": "商品类；保守假设"},
]
DEFAULT_CORR_PAIRS = {
    ("现金", "债券"): 0.0, ("现金", "A股"): 0.0, ("现金", "海外股票"): 0.0, ("现金", "黄金"): 0.0,
    ("债券", "A股"): 0.10, ("债券", "海外股票"): 0.05, ("债券", "黄金"): 0.10,
    ("A股", "海外股票"): 0.55, ("A股", "黄金"): 0.05,
    ("海外股票", "黄金"): 0.10,
}


def seed_defaults(conn) -> int:
    """资产池/相关系数为空时注入保守默认值（不覆盖用户已有数据）。返回注入行数。"""
    n = 0
    if conn.execute("SELECT COUNT(*) FROM asset_pool").fetchone()[0] == 0:
        for a in DEFAULT_ASSET_POOL:
            conn.execute("INSERT INTO asset_pool(asset_class,exp_return_annual,vol_annual,note) "
                         "VALUES (?,?,?,?)",
                         [a["asset_class"], a["exp_return_annual"], a["vol_annual"], a["note"]])
            n += 1
    if conn.execute("SELECT COUNT(*) FROM corr_matrix").fetchone()[0] == 0:
        classes = [r[0] for r in conn.execute(
            "SELECT asset_class FROM asset_pool ORDER BY asset_class").fetchall()]
        for a in classes:
            for b in classes:
                if a == b:
                    c = 1.0
                else:
                    c = DEFAULT_CORR_PAIRS.get((a, b), DEFAULT_CORR_PAIRS.get((b, a), 0.0))
                conn.execute("INSERT INTO corr_matrix VALUES (?,?,?)", [a, b, c])
                n += 1
    return n


def _validate(mu, vol, corr):
    mu, vol, corr = np.asarray(mu, float), np.asarray(vol, float), np.asarray(corr, float)
    n = len(mu)
    if not (len(vol) == n and corr.shape == (n, n)):
        raise ValueError("收益/波动/相关矩阵维度不一致")
    if n < 2:
        raise ValueError("至少需要 2 类资产")
    if np.any(vol <= 0):
        raise ValueError("波动率必须为正")
    if not np.allclose(corr, corr.T, atol=1e-9) or not np.allclose(np.diag(corr), 1.0):
        raise ValueError("相关矩阵必须对称且对角线为 1")
    if np.any(np.abs(corr) > 1 + 1e-9):
        raise ValueError("相关系数必须在 [-1,1]")
    cov = np.outer(vol, vol) * corr
    if np.min(np.linalg.eigvalsh(cov)) < -1e-10:
        raise ValueError("协方差矩阵非半正定，请检查相关系数假设")
    return mu, vol, cov


def _solve(fun, n, extra_constraints=(), starts=None):
    """固定多起点 SLSQP（等权 + 各单资产），取最优 → 确定性。"""
    cons = [{"type": "eq", "fun": lambda w: np.sum(w) - 1.0}] + list(extra_constraints)
    bounds = [(0.0, 1.0)] * n
    if starts is None:
        starts = [np.full(n, 1.0 / n)] + [np.eye(n)[i] for i in range(n)]
    best, best_f = None, np.inf
    for x0 in starts:
        res = minimize(fun, x0, method="SLSQP", bounds=bounds, constraints=cons,
                       options={"maxiter": 500, "ftol": 1e-12})
        if res.success and np.all(res.x >= -1e-9) and abs(np.sum(res.x) - 1) < 1e-6:
            if res.fun < best_f - 1e-12:
                best, best_f = np.clip(res.x, 0, 1), float(res.fun)
    if best is None:
        raise RuntimeError("SLSQP 未找到可行解，请检查参数")
    return best / best.sum()


def _stats(w, mu, cov, rf):
    ret = float(w @ mu)
    vol = float(np.sqrt(max(w @ cov @ w, 0.0)))
    sharpe = (ret - rf) / vol if vol > 1e-12 else 0.0
    return {"expected_return_annual": round(ret, 6), "vol_annual": round(vol, 6),
            "sharpe": round(sharpe, 4)}


def optimize(mu, vol, corr, rf=None, n_frontier: int = 25) -> dict:
    """核心纯函数：输入参数 → 最小方差/最大夏普/有效前沿。"""
    rf = SETTINGS.nominal_risk_free_annual if rf is None else float(rf)
    mu, vol, cov = _validate(mu, vol, corr)
    n = len(mu)

    w_mv = _solve(lambda w: float(w @ cov @ w), n)
    w_ms = _solve(lambda w: -(float(w @ mu) - rf) / max(np.sqrt(w @ cov @ w), 1e-12), n)

    mv_ret = float(w_mv @ mu)
    targets = np.linspace(mv_ret, float(np.max(mu)), n_frontier)
    frontier = []
    for t in targets:
        try:
            w = _solve(lambda w: float(w @ cov @ w), n,
                       extra_constraints=[{"type": "eq", "fun": lambda w, t=t: float(w @ mu) - t}])
        except RuntimeError:
            continue  # 不可行目标收益，跳过
        frontier.append({"target_return": round(float(t), 6),
                         **_stats(w, mu, cov, rf),
                         "weights": [round(float(x), 6) for x in w]})

    return {
        "min_variance": {"weights": [round(float(x), 6) for x in w_mv],
                         **_stats(w_mv, mu, cov, rf)},
        "max_sharpe": {"weights": [round(float(x), 6) for x in w_ms],
                       **_stats(w_ms, mu, cov, rf)},
        "frontier": frontier,
        "risk_free_rate": rf,
        "formula": "组合收益 μ_p=w'μ；组合方差 σ_p²=w'Σw，Σ=diag(σ)·ρ·diag(σ)；"
                   "夏普=(μ_p-rf)/σ_p；最小方差/最大夏普/前沿均为 SLSQP 约束优化(Σw=1, 0≤w≤1)",
        "assumptions": [
            "收益/波动/相关系数为输入假设（默认保守经验值），非对未来的预测",
            f"无风险利率 rf={rf:.4f}（名义口径，夏普比率惯例）",
            "仅做多、不加杠杆、无卖空；未计交易成本/税费/流动性约束",
            "单期模型：参数视为年化常数；有效前沿目标收益自最小方差收益至最高单资产收益",
            "优化固定多起点（等权+单资产），相同输入必得相同输出",
        ],
    }


def optimize_from_db(conn, rf=None, n_frontier: int = 25) -> dict:
    """从 asset_pool/corr_matrix 读取参数并优化（资产按名称排序，确定性顺序）。"""
    rows = conn.execute("SELECT asset_class, exp_return_annual, vol_annual "
                        "FROM asset_pool ORDER BY asset_class").fetchall()
    if len(rows) < 2:
        raise ValueError("asset_pool 至少需要 2 类资产（可先运行 seed_defaults）")
    classes = [r[0] for r in rows]
    mu = [float(r[1]) for r in rows]
    vol = [float(r[2]) for r in rows]
    cmap = {(a, b): float(c) for a, b, c in
            conn.execute("SELECT asset_a, asset_b, corr FROM corr_matrix").fetchall()}
    missing = []
    corr = []
    for a in classes:
        row = []
        for b in classes:
            if a == b:
                row.append(1.0)
            elif (a, b) in cmap:
                row.append(cmap[(a, b)])
            elif (b, a) in cmap:
                row.append(cmap[(b, a)])
            else:
                row.append(0.0)
                missing.append(f"{a}-{b}")
        corr.append(row)
    if rf is None:
        rf = float(get_setting(conn, "nominal_risk_free_annual",
                               SETTINGS.nominal_risk_free_annual))
    out = optimize(mu, vol, corr, rf=rf, n_frontier=n_frontier)
    out["assets"] = classes
    out["inputs"] = {"exp_return_annual": mu, "vol_annual": vol, "corr": corr}
    if missing:
        out["assumptions"].append(f"相关系数缺失按 0 处理：{', '.join(missing)}")
    # 带资产名的权重视图
    for key in ("min_variance", "max_sharpe"):
        out[key]["weights_by_class"] = dict(zip(classes, out[key]["weights"]))
    return out
