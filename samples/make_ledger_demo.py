"""向真实库注入「台账演示数据」（账户/月末快照/固定资产/CPI），幂等可重跑。

用途：S1 样例账单只有流水，没有账户余额与实物资产；本脚本补齐资产负债表所需数据，
让 S2 三表与后续看板有完整演示口径。真实使用时请手工录入自己的账户快照。
    python -m samples.make_ledger_demo
"""
from __future__ import annotations

from selfcfo.accounting import add_asset, set_cpi
from selfcfo.db import connect, init_db

ACCOUNTS = [
    ("cash", "现金/零钱", "cash"),
    ("bank", "工资卡(银行)", "bank"),
    ("fund", "基金/理财账户", "investment"),
    ("cc", "信用卡(待还)", "credit"),
]
# 月末余额快照（演示值，与样例账单同期间 2024-01 ~ 2024-03）
SNAPSHOTS = {
    "2024-01": {"cash": 800, "bank": 12000, "fund": 3000, "cc": 2800},
    "2024-02": {"cash": 900, "bank": 16000, "fund": 4000, "cc": 2000},
    "2024-03": {"cash": 1000, "bank": 21000, "fund": 5000, "cc": 1500},
}
CPI = {"2024-01": 0.005, "2024-02": 0.007, "2024-03": 0.001}  # 合成演示值，非官方数据


def seed(conn) -> None:
    for aid, name, kind in ACCOUNTS:
        conn.execute("DELETE FROM accounts WHERE account_id=?", [aid])
        conn.execute("INSERT INTO accounts(account_id,name,kind) VALUES (?,?,?)",
                     [aid, name, kind])
    for month, vals in SNAPSHOTS.items():
        for aid, bal in vals.items():
            conn.execute("DELETE FROM account_snapshots WHERE account_id=? AND month=?",
                         [aid, month])
            conn.execute("INSERT INTO account_snapshots(account_id,month,balance,source) "
                         "VALUES (?,?,?,'demo')", [aid, month, bal])
    add_asset(conn, "MacBook Pro 14", "laptop", "2024-01-15", 14999.0,
              note="演示资产：36个月直线法，残值率5%")
    add_asset(conn, "iPhone 15", "phone", "2024-02-10", 5999.0,
              note="演示资产：24个月直线法，残值率5%")
    for month, yoy in CPI.items():
        set_cpi(conn, month, yoy, source="demo", note="合成演示CPI，真实使用请录入官方数据")


def main() -> None:
    conn = connect()
    init_db(conn)
    try:
        seed(conn)
        print("OK: 台账演示数据已注入（账户4/快照3个月/固定资产2/CPI3期）")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
