"""决策用「市场残值曲线」字典（双轨制的决策轨）。

与账面直线法折旧（accounting/assets.py::BOOK_DEPRECIATION）分离：
- 账面轨：直线法，用于三表与资产净值，保守、可审计；
- 决策轨：按品类的二手市场残值经验曲线，用于持有成本模型，贴近真实贬值节奏
  （数码产品前期贬值快）。

曲线形式：年度锚点 (持有年数, 残值率)，月度按分段线性插值；
超过最后一个锚点按最后残值率托底（不再继续下降，避免外推失真）。
所有数值是「经验假设」而非市场数据，可在调用时传 custom_curve 覆盖，
或修改本字典（修改即改变决策口径，decision_log 会记录所用曲线）。
"""
from __future__ import annotations

# 年度残值率锚点（保守中位估计；t=0 恒为 1.0）
MARKET_CURVES: dict[str, tuple[tuple[float, float], ...]] = {
    "laptop":        ((1, 0.70), (2, 0.50), (3, 0.35), (4, 0.25), (5, 0.18), (6, 0.12)),
    "phone":         ((1, 0.60), (2, 0.42), (3, 0.30), (4, 0.22), (5, 0.15)),
    "tablet":        ((1, 0.65), (2, 0.48), (3, 0.35), (4, 0.25), (5, 0.18)),
    "monitor":       ((1, 0.75), (2, 0.60), (3, 0.48), (4, 0.38), (5, 0.30), (6, 0.24)),
    "camera":        ((1, 0.80), (2, 0.68), (3, 0.58), (4, 0.50), (5, 0.42), (6, 0.36)),
    "appliance":     ((1, 0.70), (2, 0.55), (3, 0.42), (4, 0.32), (5, 0.24), (6, 0.18), (7, 0.13), (8, 0.10)),
    "furniture":     ((1, 0.60), (2, 0.45), (3, 0.33), (4, 0.24), (5, 0.17), (6, 0.12)),
    "digital_other": ((1, 0.70), (2, 0.50), (3, 0.35), (4, 0.25), (5, 0.18), (6, 0.12)),
    "other":         ((1, 0.60), (2, 0.40), (3, 0.25), (4, 0.15), (5, 0.10)),
}

# 默认持有期（月）：与账面寿命一致，可按实际换机周期覆盖
DEFAULT_HOLD_MONTHS: dict[str, int] = {
    "laptop": 36, "phone": 24, "tablet": 36, "monitor": 48, "camera": 48,
    "appliance": 60, "furniture": 60, "digital_other": 36, "other": 36,
}


def market_retention(category: str, months: float,
                     custom_curve: tuple | None = None) -> float:
    """持有 months 个月后的残值率（0~1]。分段线性插值，末锚点托底。"""
    if months < 0:
        raise ValueError("持有月数不能为负")
    curve = custom_curve if custom_curve is not None else MARKET_CURVES.get(
        category, MARKET_CURVES["other"])
    pts = [(0.0, 1.0)] + [(float(y), float(r)) for y, r in curve]
    years = months / 12.0
    if years >= pts[-1][0]:
        return pts[-1][1]
    for (y0, r0), (y1, r1) in zip(pts, pts[1:]):
        if y0 <= years <= y1:
            w = (years - y0) / (y1 - y0)
            return r0 + w * (r1 - r0)
    return pts[-1][1]  # 理论上不可达


def market_value(price: float, category: str, months: float,
                 custom_curve: tuple | None = None) -> float:
    """持有 months 个月后的预期二手残值（元，保留2位）。"""
    return round(price * market_retention(category, months, custom_curve), 2)
