"""个人版三大财务报表：利润表 / 现金流量表 / 资产负债表（月度，直接法）。

口径与假设（写入每条 detail_json，可追溯）：
- 利润表：收入=INCOME(不含退款调整)；支出=EXPENSE净额-退款调整冲减；
  净利润(现金口径)=收入-支出；净利润(含折旧)=现金口径-当月账面折旧（非现金费用）。
- 现金流量表（直接法）：
  经营 = 工资等经营收入 - 消费支出(退款冲减流出)；
  投资 = 理财收益 + 赎回流入 - 申购/转入流出（TRANSFER-investing 按关键词定符号）；
  筹资 = 借款流入 - 还款流出（TRANSFER-financing）；
  提现/余额充值等纯内部现金搬家(TRANSFER-none)净影响为 0，不列示。
- 资产负债表：流动性资产=account_snapshots 月末手工快照(cash/bank/investment/receivable)；
  固定资产=账面净值(直线法)；负债=payable/credit 快照；净资产=资产-负债。
- 退款调整行（微信退款收入）冲减支出/经营流出，不虚增收入。
"""
from __future__ import annotations

import json
import re

from .assets import add_months, assets_net_value, build_depreciation
from ..db import query_df

_INVEST_INFLOW = re.compile(r"赎回|退还|收益|利息|分红")
_FIN_OUTflow = re.compile(r"还款|还贷")

ASSET_KINDS = ("cash", "bank", "investment", "receivable")
LIABILITY_KINDS = ("payable", "credit")


def latest_month(conn) -> str | None:
    row = conn.execute("SELECT max(strftime(trade_time,'%Y-%m')) FROM transactions").fetchone()
    return row[0]


def _month_txns(conn, month: str):
    return query_df(
        "SELECT direction, flow_activity, category, amount, goods, raw_type, note "
        "FROM transactions WHERE strftime(trade_time,'%Y-%m') = ? "
        "AND direction IN ('INCOME','EXPENSE','TRANSFER')", [month], conn=conn)


def _f(x) -> float:
    return round(float(x), 2)


def income_statement(conn, month: str) -> dict:
    df = _month_txns(conn, month)
    inc = df[(df.direction == "INCOME") & (df.category != "退款调整")]
    refund = df[(df.direction == "INCOME") & (df.category == "退款调整")]
    exp = df[df.direction == "EXPENSE"]
    total_income = _f(inc.amount.sum())
    refund_offset = _f(refund.amount.sum())
    expense_gross = _f(exp.amount.sum())
    total_expense = _f(expense_gross - refund_offset)
    cash_net = _f(total_income - total_expense)
    dep_row = conn.execute(
        "SELECT COALESCE(SUM(dep_amount),0) FROM depreciation_schedule WHERE month=?",
        [month]).fetchone()
    dep = _f(dep_row[0])
    net_profit = _f(cash_net - dep)

    lines: dict[str, float] = {"总收入": total_income}
    for cat, amt in inc.groupby("category").amount.sum().sort_index().items():
        lines[f"收入·{cat}"] = _f(amt)
    lines["退款冲减(冲减支出)"] = refund_offset
    lines["总支出(净额)"] = total_expense
    for cat, amt in exp.groupby("category").amount.sum().sort_index().items():
        lines[f"支出·{cat}"] = _f(amt)
    lines["折旧费用(非现金)"] = dep
    lines["净利润(现金口径)"] = cash_net
    lines["净利润(含折旧)"] = net_profit
    detail = {
        "formula": "净利润(现金)=总收入-(支出净额-退款冲减); 净利润(含折旧)=现金口径-当月折旧",
        "assumptions": ["退款调整冲减支出不计收入", "折旧为账面直线法非现金费用",
                        "收支按交易发生月归属(权责发生制简化)"],
        "components": {"income_rows": len(inc), "expense_rows": len(exp),
                       "refund_rows": len(refund), "expense_gross": expense_gross},
    }
    return {"month": month, "lines": lines, "detail": detail}


def cashflow_statement(conn, month: str) -> dict:
    df = _month_txns(conn, month)
    refund_offset = _f(df[(df.direction == "INCOME") & (df.category == "退款调整")].amount.sum())
    op_in = _f(df[(df.direction == "INCOME") & (df.flow_activity == "operating")
                  & (df.category != "退款调整")].amount.sum())
    op_out = _f(df[(df.direction == "EXPENSE") & (df.flow_activity == "operating")].amount.sum()
                - refund_offset)
    inv_in = _f(df[(df.direction == "INCOME") & (df.flow_activity == "investing")].amount.sum())
    inv_transfer = df[(df.direction == "TRANSFER") & (df.flow_activity == "investing")]
    inv_in_extra, inv_out = 0.0, 0.0
    for _, r in inv_transfer.iterrows():
        text = f"{r.goods or ''} {r.raw_type or ''} {r.note or ''}"
        if _INVEST_INFLOW.search(text):
            inv_in_extra += float(r.amount)
        else:
            inv_out += float(r.amount)
    inv_in = _f(inv_in + inv_in_extra)
    inv_out = _f(inv_out)
    fin_transfer = df[(df.direction == "TRANSFER") & (df.flow_activity == "financing")]
    fin_in, fin_out = 0.0, 0.0
    for _, r in fin_transfer.iterrows():
        text = f"{r.goods or ''} {r.raw_type or ''} {r.note or ''}"
        if _FIN_OUTflow.search(text):
            fin_out += float(r.amount)
        else:
            fin_in += float(r.amount)
    fin_in, fin_out = _f(fin_in), _f(fin_out)
    op_net, inv_net, fin_net = _f(op_in - op_out), _f(inv_in - inv_out), _f(fin_in - fin_out)
    lines = {
        "经营活动现金流入": op_in, "经营活动现金流出": op_out, "经营活动净现金流": op_net,
        "投资活动现金流入": inv_in, "投资活动现金流出": inv_out, "投资活动净现金流": inv_net,
        "筹资活动现金流入": fin_in, "筹资活动现金流出": fin_out, "筹资活动净现金流": fin_net,
        "现金净增加额": _f(op_net + inv_net + fin_net),
    }
    detail = {
        "formula": "现金净增加额 = 经营净额 + 投资净额 + 筹资净额（直接法）",
        "assumptions": ["投资申赎符号按关键词(赎回/收益→流入,转入/申购→流出)",
                        "还款→筹资流出,借款→筹资流入",
                        "提现/余额充值为内部现金搬家,净影响0不列示",
                        "退款冲减经营流出"],
        "components": {"invest_transfer_rows": len(inv_transfer),
                       "fin_transfer_rows": len(fin_transfer)},
    }
    return {"month": month, "lines": lines, "detail": detail}


def balance_sheet(conn, month: str) -> dict:
    snaps = query_df(
        "SELECT s.account_id, a.name, a.kind, s.balance FROM account_snapshots s "
        "JOIN accounts a ON a.account_id = s.account_id WHERE s.month = ?", [month], conn=conn)
    fixed_total, fixed_detail = assets_net_value(conn, month)
    lines: dict[str, float] = {}
    asset_total, liab_total = 0.0, 0.0
    for _, r in snaps.sort_values("account_id").iterrows():
        bal = _f(r.balance)
        if r.kind in ASSET_KINDS:
            lines[f"资产·{r['name']}"] = bal
            asset_total += bal
        elif r.kind in LIABILITY_KINDS:
            lines[f"负债·{r['name']}"] = bal
            liab_total += bal
    lines["固定资产净值"] = fixed_total
    asset_total = _f(asset_total + fixed_total)
    liab_total = _f(liab_total)
    lines["总资产"] = asset_total
    lines["总负债"] = liab_total
    lines["净资产"] = _f(asset_total - liab_total)
    detail = {
        "formula": "净资产 = 总资产 - 总负债; 总资产 = 流动性账户快照 + 固定资产账面净值",
        "assumptions": ["流动性余额取月末手工快照(account_snapshots)",
                        "固定资产按直线法账面净值(非市价)",
                        "无快照的账户按0计" if snaps.empty else "快照覆盖全部已录账户"],
        "components": {"snapshot_accounts": len(snaps), "fixed_assets": fixed_detail},
    }
    return {"month": month, "lines": lines, "detail": detail}


def _save(conn, statement_type: str, stmt: dict) -> None:
    month = stmt["month"]
    conn.execute("DELETE FROM statement_lines WHERE statement_type=? AND month=?",
                 [statement_type, month])
    for item, amount in stmt["lines"].items():
        conn.execute(
            "INSERT INTO statement_lines(statement_type,month,line_item,amount,detail_json) "
            "VALUES (?,?,?,?,?)",
            [statement_type, month, item, amount,
             json.dumps(stmt["detail"], ensure_ascii=False)])


def generate_month(conn, month: str, with_behavior: bool = True) -> dict:
    """生成某月三表（先重算折旧），写入 statement_lines，幂等可复现。"""
    build_depreciation(conn, through_month=month)
    result = {
        "income": income_statement(conn, month),
        "cashflow": cashflow_statement(conn, month),
        "balance": balance_sheet(conn, month),
    }
    for kind, stmt in result.items():
        _save(conn, kind, stmt)
    if with_behavior:
        from ..behavior import detect_impulse
        result["behavior_flags"] = detect_impulse(conn, month)
    return result


def generate_range(conn, start_month: str, end_month: str) -> list[str]:
    months, m = [], start_month
    while m <= end_month:
        generate_month(conn, m)
        months.append(m)
        m = add_months(m, 1)
    return months


def get_statement(conn, statement_type: str, month: str) -> dict:
    df = query_df("SELECT line_item, amount, detail_json FROM statement_lines "
                  "WHERE statement_type=? AND month=? ORDER BY line_item",
                  [statement_type, month], conn=conn)
    lines = {r.line_item: _f(r.amount) for _, r in df.iterrows()}
    detail = json.loads(df.iloc[0].detail_json) if len(df) else {}
    return {"month": month, "lines": lines, "detail": detail}
