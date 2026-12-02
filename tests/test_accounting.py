"""S2 核算引擎验证：全部对照手工算例（独立于实现重算）。

手工算例（2024-03）：
  资产：2024-01-15 购入笔记本 6000 元，残值率 5%，36 个月直线法
        → 月折旧 5700/36=158.33，2024-03 末净值 6000-3×158.33=5525.01
  交易：工资 12000(经营收入)；餐饮 800、房租 2500(经营支出)；
        基金收益 50(投资收入)；赎回 2000(投资流入)；申购 1000(投资流出)；
        花呗还款 1500(筹资流出)；退款 100(冲减支出)；提现 500(内部搬家,不列示)
  快照：2024-03 现金1000/银行20000/基金5000/信用卡负债1500
        2024-02 现金1000/银行15000/基金4000/信用卡负债3000
  期望：总收入12050；支出净额3200；现金净利润8850；折旧158.33；含折旧净利润8691.67
        经营净现金流8800；投资净1050；筹资净-1500；现金净增加8350
        总资产31525.01；总负债1500；净资产30025.01
        净储蓄率8850/12050；实际利率1.015/1.02-1
"""
from __future__ import annotations

import importlib

import pytest

from selfcfo import config
from selfcfo.db import connect, init_db


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    importlib.reload(config)
    c = connect(tmp_path / "test.duckdb")
    init_db(c)
    yield c
    c.close()


def _txn(c, tid, time, direction, activity, amount, category,
         goods="", raw_type="", refund=0.0):
    c.execute(
        "INSERT INTO transactions(txn_id,dedup_key,trade_time,direction,flow_activity,"
        "gross_amount,refund_amount,amount,category,category_source,channel,goods,raw_type) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,'alipay',?,?)",
        [tid, f"k:{tid}", time, direction, activity, amount, refund,
         round(amount - refund, 2), category, "manual", goods, raw_type])


def seed(c):
    from selfcfo.accounting import add_asset, set_cpi
    for aid, name, kind in [("cash", "现金", "cash"), ("bank", "银行卡", "bank"),
                            ("fund", "基金账户", "investment"), ("cc", "信用卡", "credit")]:
        c.execute("INSERT INTO accounts(account_id,name,kind) VALUES (?,?,?)", [aid, name, kind])
    for month, vals in [("2024-02", [1000, 15000, 4000, 3000]),
                        ("2024-03", [1000, 20000, 5000, 1500])]:
        for (aid, _, _), v in zip([("cash", "", ""), ("bank", "", ""),
                                   ("fund", "", ""), ("cc", "", "")], vals):
            c.execute("INSERT INTO account_snapshots(account_id,month,balance) VALUES (?,?,?)",
                      [aid, month, v])
    add_asset(c, " MacBook", "laptop", "2024-01-15", 6000.0)
    set_cpi(c, "2024-03", 0.02)
    _txn(c, "t1", "2024-03-05 10:00:00", "INCOME", "operating", 12000, "工资薪酬")
    _txn(c, "t2", "2024-03-06 12:00:00", "EXPENSE", "operating", 800, "餐饮美食")
    _txn(c, "t3", "2024-03-01 09:00:00", "EXPENSE", "operating", 2500, "居住物业")
    _txn(c, "t4", "2024-03-31 08:00:00", "INCOME", "investing", 50, "投资收益",
         goods="基金收益发放")
    _txn(c, "t5", "2024-03-20 10:00:00", "TRANSFER", "investing", 2000, "内部划转",
         goods="基金赎回")
    _txn(c, "t6", "2024-03-10 10:00:00", "TRANSFER", "investing", 1000, "内部划转",
         goods="基金申购")
    _txn(c, "t7", "2024-03-09 10:00:00", "TRANSFER", "financing", 1500, "内部划转",
         goods="花呗主动还款")
    _txn(c, "t8", "2024-03-15 10:00:00", "INCOME", "operating", 100, "退款调整",
         raw_type="退款")
    _txn(c, "t9", "2024-03-18 10:00:00", "TRANSFER", "none", 500, "内部划转",
         goods="零钱提现")


def test_depreciation_hand_calc(conn):
    from selfcfo.accounting import build_depreciation, book_net_value
    seed(conn)
    assert book_net_value(6000, 0.05, 36, "2024-01", "2024-03") == 5525.01
    assert book_net_value(6000, 0.05, 36, "2024-01", "2023-12") == 0.0
    n = build_depreciation(conn, through_month="2026-12")
    assert n == 36
    rows = [(m, float(d), float(a), float(n)) for m, d, a, n in conn.execute(
        "SELECT month, dep_amount, accum_dep, net_value FROM depreciation_schedule "
        "ORDER BY month").fetchall()]
    assert rows[0] == ("2024-01", 158.33, 158.33, 5841.67)
    assert rows[2][3] == 5525.01                      # 2024-03 净值
    assert rows[-1][1] == 158.45                      # 末月补差 5700-35×158.33
    assert rows[-1][3] == 300.00                      # 期末净值=残值
    assert round(sum(r[1] for r in rows), 2) == 5700.00


def test_income_statement_hand_calc(conn):
    from selfcfo.accounting import generate_month
    seed(conn)
    r = generate_month(conn, "2024-03")["income"]["lines"]
    assert r["总收入"] == 12050.0
    assert r["退款冲减(冲减支出)"] == 100.0
    assert r["总支出(净额)"] == 3200.0
    assert r["折旧费用(非现金)"] == 158.33
    assert r["净利润(现金口径)"] == 8850.0
    assert r["净利润(含折旧)"] == 8691.67


def test_cashflow_hand_calc(conn):
    from selfcfo.accounting import generate_month
    seed(conn)
    r = generate_month(conn, "2024-03")["cashflow"]["lines"]
    assert r["经营活动现金流入"] == 12000.0
    assert r["经营活动现金流出"] == 3200.0
    assert r["经营活动净现金流"] == 8800.0
    assert r["投资活动净现金流"] == 1050.0            # 50+2000-1000
    assert r["筹资活动净现金流"] == -1500.0
    assert r["现金净增加额"] == 8350.0                # 提现500不列示


def test_balance_sheet_hand_calc(conn):
    from selfcfo.accounting import generate_month
    seed(conn)
    r = generate_month(conn, "2024-03")["balance"]["lines"]
    assert r["固定资产净值"] == 5525.01
    assert r["总资产"] == 31525.01                    # 1000+20000+5000+5525.01
    assert r["总负债"] == 1500.0
    assert r["净资产"] == 30025.01
    assert r["总资产"] == round(r["总负债"] + r["净资产"], 2)  # 勾稽


def test_metrics_hand_calc(conn):
    from selfcfo.accounting import generate_month, summary
    seed(conn)
    generate_month(conn, "2024-03")
    m = summary(conn, "2024-03")
    assert m["net_worth"] == 30025.01
    assert m["net_savings_rate"] == round(8850 / 12050, 6)
    prev_assets = 1000 + 15000 + 4000 + (6000 - 2 * 158.33)   # 2024-02 含折旧净值
    avg_assets = (prev_assets + 31525.01) / 2
    assert m["roa_monthly"] == round(8691.67 / avg_assets, 6)
    assert m["roa_annualized_simple"] == round(m["roa_monthly"] * 12, 6)
    assert m["cashflow_gap"] == 0.0                   # 经营净现金流为正
    assert m["emergency_fund_months"] == pytest.approx(26000 / 3200, abs=0.01)
    assert m["real_risk_free_annual"] == round(1.015 / 1.02 - 1, 6)


def test_generate_deterministic(conn):
    from selfcfo.accounting import generate_month
    seed(conn)
    generate_month(conn, "2024-03")
    snap1 = conn.execute("SELECT statement_type,month,line_item,amount,detail_json "
                         "FROM statement_lines ORDER BY 1,2,3").fetchall()
    flags1 = conn.execute("SELECT COUNT(*) FROM behavior_flags").fetchone()[0]
    generate_month(conn, "2024-03")
    snap2 = conn.execute("SELECT statement_type,month,line_item,amount,detail_json "
                         "FROM statement_lines ORDER BY 1,2,3").fetchall()
    flags2 = conn.execute("SELECT COUNT(*) FROM behavior_flags").fetchone()[0]
    assert snap1 == snap2                             # 相同输入→逐字节相同输出
    assert flags1 == flags2                           # 行为提示不重复


def test_impulse_flags(conn):
    from selfcfo.accounting import generate_month
    seed(conn)
    # 3 笔深夜支出（不同日）+ 3 笔同日同类白天支出
    for i, day in enumerate(["11", "12", "13"]):
        _txn(conn, f"n{i}", f"2024-03-{day} 02:30:00", "EXPENSE", "operating",
             20 + i, "餐饮美食")
    for i in range(3):
        _txn(conn, f"d{i}", f"2024-03-20 14:0{i}:00", "EXPENSE", "operating",
             15, "文化娱乐")
    flags = generate_month(conn, "2024-03")["behavior_flags"]
    kinds = {f["kind"] for f in flags}
    assert "impulse_late_night" in kinds
    assert "impulse_same_day" in kinds


def test_cpi_source_and_fallback(conn):
    from selfcfo.accounting import real_rate_for, set_cpi
    seed(conn)
    r, a = real_rate_for(conn, "2024-03")
    assert a["cpi"]["source"].startswith("cpi表")
    assert r == pytest.approx(1.015 / 1.02 - 1)
    r2, a2 = real_rate_for(conn, "2030-01")           # 无该月CPI→回退最近一期(2024-03)
    assert r2 == pytest.approx(r)
    conn.execute("DELETE FROM cpi")
    r3, a3 = real_rate_for(conn, "2024-03")           # 无数据→默认2%
    assert a3["cpi"]["source"].startswith("默认假设")
    assert r3 == pytest.approx(1.015 / 1.02 - 1)
    set_cpi(conn, "2024-03", 0.03)
    r4, _ = real_rate_for(conn, "2024-03")
    assert r4 == pytest.approx(1.015 / 1.03 - 1)
