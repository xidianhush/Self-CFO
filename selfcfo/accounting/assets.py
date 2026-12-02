"""固定资产台账 + 账面折旧（双轨制之一：直线法）。

约定（假设前提，全部可追溯）：
- 折旧自购入当月起计提（简化约定，不按天折算）；
- 月折旧额 = round(原值×(1-残值率)/使用月数, 2)，最后一个月补差，
  保证寿命期末净值恰好等于残值；
- 账面方法固定 straight_line（用户确认）；决策用市场残值曲线见 S3 decision/depreciation_dict.py。
字典可自定义：add_asset 显式传 salvage_rate/life_months 即覆盖默认。
"""
from __future__ import annotations

import hashlib
import json
from datetime import date

from ..db import query_df

# 账面折旧字典：category -> (使用月数, 残值率)。保守偏快折旧。
BOOK_DEPRECIATION: dict[str, tuple[int, float]] = {
    "laptop":       (36, 0.05),   # 笔记本
    "phone":        (24, 0.05),   # 手机
    "tablet":       (36, 0.05),   # 平板
    "monitor":      (48, 0.05),   # 显示器
    "camera":       (48, 0.05),   # 相机
    "appliance":    (60, 0.05),   # 家电
    "furniture":    (60, 0.00),   # 家具
    "digital_other": (36, 0.05),  # 其他数码
    "other":        (36, 0.00),   # 未分类实物
}


def _month_of(d: date | str) -> str:
    s = str(d)
    return s[:7]


def add_months(month: str, n: int) -> str:
    y, m = int(month[:4]), int(month[5:7])
    t = y * 12 + (m - 1) + n
    return f"{t // 12:04d}-{t % 12 + 1:02d}"


def month_diff(a: str, b: str) -> int:
    """b - a 的月数差。"""
    return (int(b[:4]) * 12 + int(b[5:7])) - (int(a[:4]) * 12 + int(a[5:7]))


def add_asset(conn, name: str, category: str, purchase_date: str, cost: float,
              salvage_rate: float | None = None, life_months: int | None = None,
              market_curve: str | None = None, note: str | None = None,
              asset_id: str | None = None) -> str:
    """录入固定资产（幂等：相同 名称+购入日+原值 → 相同 asset_id）。"""
    life_d, salv_d = BOOK_DEPRECIATION.get(category, BOOK_DEPRECIATION["other"])
    life = int(life_months if life_months is not None else life_d)
    salv = float(salvage_rate if salvage_rate is not None else salv_d)
    if life <= 0 or not (0.0 <= salv < 1.0) or cost <= 0:
        raise ValueError("life_months>0, 0<=salvage_rate<1, cost>0")
    if asset_id is None:
        key = f"{name}|{purchase_date}|{cost:.2f}"
        asset_id = "a_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    conn.execute("DELETE FROM fixed_assets WHERE asset_id = ?", [asset_id])
    conn.execute(
        "INSERT INTO fixed_assets(asset_id,name,category,purchase_date,cost,"
        "salvage_rate,life_months,method,market_curve,status,note) "
        "VALUES (?,?,?,?,?,?,?,'straight_line',?,'active',?)",
        [asset_id, name, category, str(purchase_date), float(cost), salv, life,
         market_curve or category, note])
    return asset_id


def monthly_dep(cost: float, salvage_rate: float, life_months: int) -> float:
    return round(cost * (1.0 - salvage_rate) / life_months, 2)


def book_net_value(cost: float, salvage_rate: float, life_months: int,
                   purchase_month: str, month: str) -> float:
    """纯函数：某月末账面净值（与折旧表同一公式，可独立手算核对）。"""
    k = month_diff(purchase_month, month)  # 已计提月数-1
    if k < 0:
        return 0.0  # 尚未购入
    dep = monthly_dep(cost, salvage_rate, life_months)
    n = min(k + 1, life_months)
    accum = dep * (n - 1) + (round(cost * (1 - salvage_rate), 2) - dep * (life_months - 1)
                             if n == life_months else dep)
    return round(cost - accum, 2)


def build_depreciation(conn, through_month: str | None = None,
                       asset_id: str | None = None) -> int:
    """为全部 active 资产生成/重算月度折旧表（幂等、确定性）。

    through_month 缺省 = 库内最新交易月（无交易则当前月）。返回写入行数。
    """
    if through_month is None:
        row = conn.execute(
            "SELECT max(strftime(trade_time,'%Y-%m')) FROM transactions").fetchone()
        through_month = row[0] or date.today().strftime("%Y-%m")
    sql = "SELECT asset_id,purchase_date,cost,salvage_rate,life_months FROM fixed_assets WHERE status='active'"
    params: list = []
    if asset_id:
        sql += " AND asset_id = ?"
        params = [asset_id]
    assets = conn.execute(sql, params).fetchall()
    written = 0
    for aid, pdate, cost, salv, life in assets:
        cost, salv, life = float(cost), float(salv), int(life)
        start = _month_of(pdate)
        dep = monthly_dep(cost, salv, life)
        total_dep = round(cost * (1 - salv), 2)
        last_dep = round(total_dep - dep * (life - 1), 2)  # 末月补差
        conn.execute("DELETE FROM depreciation_schedule WHERE asset_id = ?", [aid])
        accum = 0.0
        for i in range(life):
            m = add_months(start, i)
            if m > through_month:
                break
            d = last_dep if i == life - 1 else dep
            accum = round(accum + d, 2)
            conn.execute(
                "INSERT INTO depreciation_schedule(asset_id,month,dep_amount,accum_dep,net_value) "
                "VALUES (?,?,?,?,?)", [aid, m, d, accum, round(cost - accum, 2)])
            written += 1
    return written


def assets_net_value(conn, month: str) -> tuple[float, list[dict]]:
    """某月末全部 active 固定资产账面净值合计 + 明细（纯函数口径）。"""
    df = query_df("SELECT asset_id,name,category,purchase_date,cost,salvage_rate,life_months "
                  "FROM fixed_assets WHERE status='active'", conn=conn)
    total, detail = 0.0, []
    for _, r in df.iterrows():
        nv = book_net_value(float(r.cost), float(r.salvage_rate), int(r.life_months),
                            _month_of(r.purchase_date), month)
        if month < _month_of(r.purchase_date):
            continue
        total = round(total + nv, 2)
        detail.append({"asset_id": r.asset_id, "name": r["name"], "net_value": nv})
    return total, detail


def dispose_asset(conn, asset_id: str) -> None:
    """标记处置（停止后续折旧；历史折旧表保留）。"""
    conn.execute("UPDATE fixed_assets SET status='disposed' WHERE asset_id=?", [asset_id])
