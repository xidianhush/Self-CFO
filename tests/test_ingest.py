"""S1 验证：账单导入全流程（解析→清洗→去重→入库），离线模式。

运行：.venv\\Scripts\\python.exe -m pytest tests/test_ingest.py -v
期望值来自 samples/make_samples.py 中手工核算的 EXPECTED。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from samples.make_samples import EXPECTED, make_all  # noqa: E402
from selfcfo.db import connect, init_db  # noqa: E402
from selfcfo.ingest.cli import import_file, import_files  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """临时库 + 样例文件 + 强制离线（无 LLM 密钥）。"""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    # 归档目录也指向临时区，避免污染真实 data/
    monkeypatch.setenv("SELFCFO_RAW_DIR", str(tmp_path / "raw"))
    import importlib
    import selfcfo.config as cfg
    importlib.reload(cfg)
    import selfcfo.ingest.cli as cli
    importlib.reload(cli)

    conn = connect(tmp_path / "test.duckdb")
    init_db(conn)
    samples = make_all(tmp_path / "samples")
    yield conn, samples, cli
    conn.close()


def _sum(conn, direction):
    return float(conn.execute(
        "SELECT COALESCE(SUM(amount),0) FROM transactions WHERE direction=?",
        [direction]).fetchone()[0])


def test_import_counts_match_hand_calc(env):
    conn, samples, cli = env
    for key in ("alipay_new", "alipay_old", "wechat"):
        stats = cli.import_file(samples[key], conn, use_llm=False)
        exp = EXPECTED[key]
        for field in ("rows_total", "rows_inserted", "rows_dup",
                      "rows_filtered", "internal_transfer"):
            assert stats[field] == exp[field], f"{key}.{field}: {stats} vs {exp}"
    assert _sum(conn, "INCOME") == pytest.approx(EXPECTED["income_total"], abs=0.01)
    assert _sum(conn, "EXPENSE") == pytest.approx(EXPECTED["expense_total"], abs=0.01)


def test_reimport_same_file_skipped(env):
    conn, samples, cli = env
    cli.import_file(samples["wechat"], conn, use_llm=False)
    again = cli.import_file(samples["wechat"], conn, use_llm=False)
    assert again["status"] == "skipped_duplicate_file"


def test_cross_file_and_format_dedup(env):
    conn, samples, cli = env
    cli.import_file(samples["wechat"], conn, use_llm=False)
    # xlsx 与 csv 内容相同但文件 sha 不同 → 行级去重应全部拦截
    # rows_dup=13：文件内重复 1 行 + 与库内重复 12 行
    stats = cli.import_file(samples["wechat_xlsx"], conn, use_llm=False)
    assert stats["rows_inserted"] == 0
    assert stats["rows_dup"] == 13
    # 改名复制 csv（字节相同→sha 相同）→ 一级整文件去重直接跳过
    copy = samples["wechat"].with_name("wechat_copy.csv")
    copy.write_bytes(samples["wechat"].read_bytes())
    stats2 = cli.import_file(copy, conn, use_llm=False)
    assert stats2["status"] == "skipped_duplicate_file"
    # 字节不同（尾部加空行）但交易行相同 → 二级行级去重全部拦截
    copy2 = samples["wechat"].with_name("wechat_copy2.csv")
    copy2.write_bytes(samples["wechat"].read_bytes() + b"\r\n")
    stats3 = cli.import_file(copy2, conn, use_llm=False)
    assert stats3["rows_inserted"] == 0


def test_internal_transfers_not_counted(env):
    conn, samples, cli = env
    cli.import_files([samples["alipay_new"], samples["wechat"]], conn, use_llm=False)
    rows = conn.execute(
        "SELECT counterparty, goods, raw_type, direction, flow_activity FROM transactions "
        "WHERE goods LIKE '%余额宝%' OR raw_type LIKE '%零钱通%' OR goods LIKE '%花呗%' "
        "OR raw_type='信用卡还款' OR raw_type='零钱提现'").fetchall()
    assert rows, "应存在内部流水行"
    for cp, goods, raw_type, direction, act in rows:
        if "收益" in (goods or "") or "收益" in (raw_type or ""):
            assert direction == "INCOME" and act == "investing"
        else:
            assert direction == "TRANSFER", f"{cp}/{goods} 不应计入收支"


def test_refund_netting(env):
    conn, samples, cli = env
    cli.import_files([samples["alipay_old"], samples["wechat"]], conn, use_llm=False)
    # 支付宝旧版部分退款：399 - 100 = 299
    row = conn.execute(
        "SELECT gross_amount, refund_amount, amount, direction FROM transactions "
        "WHERE platform_order_no='old002'").fetchone()
    assert (float(row[0]), float(row[1]), float(row[2]), row[3]) == (399.0, 100.0, 299.0, "EXPENSE")
    # 微信部分退款：80 - 20 = 60
    row = conn.execute(
        "SELECT amount, refund_amount FROM transactions WHERE platform_order_no='wx010'").fetchone()
    assert (float(row[0]), float(row[1])) == (60.0, 20.0)
    # 全额退款 → FILTERED
    row = conn.execute(
        "SELECT direction, filter_reason FROM transactions WHERE platform_order_no='wx009'").fetchone()
    assert row[0] == "FILTERED" and "退款" in row[1]


def test_categories(env):
    conn, samples, cli = env
    cli.import_files([samples["alipay_new"], samples["alipay_old"], samples["wechat"]],
                     conn, use_llm=False)
    cases = {
        "2024030100001": "工资薪酬",   # 工资
        "2024030100002": "餐饮美食",   # 平台分类
        "2024030300004": "投资收益",   # 余额宝收益
        "2024031000011": "居住物业",   # 房租（关键词优先于平台「转账红包」）
        "old002": "数码家电",          # 机械键盘
        "wx001": "餐饮美食",
        "wx003": "人情往来",           # 转账
        "wx006": "投资收益",
        "wx011": "经营收入",
    }
    for order_no, expected_cat in cases.items():
        cat = conn.execute(
            "SELECT category FROM transactions WHERE platform_order_no=?",
            [order_no]).fetchone()[0]
        assert cat == expected_cat, f"{order_no}: {cat} != {expected_cat}"


def test_deterministic_txn_id(env, tmp_path):
    conn, samples, cli = env
    cli.import_file(samples["wechat"], conn, use_llm=False)
    id1 = conn.execute(
        "SELECT txn_id FROM transactions WHERE platform_order_no='wx001'").fetchone()[0]
    conn2 = connect(tmp_path / "second.duckdb")
    init_db(conn2)
    cli.import_file(samples["wechat"], conn2, use_llm=False)
    id2 = conn2.execute(
        "SELECT txn_id FROM transactions WHERE platform_order_no='wx001'").fetchone()[0]
    conn2.close()
    assert id1 == id2, "相同输入必须产生相同 txn_id（可复现性）"


def test_schema_idempotent(tmp_path):
    conn = connect(tmp_path / "idem.duckdb")
    init_db(conn)
    init_db(conn)  # 重复初始化不应报错
    tables = {r[0] for r in conn.execute("SHOW TABLES").fetchall()}
    assert {"transactions", "import_batch", "fixed_assets", "decision_log",
            "asset_pool", "behavior_flags", "settings"} <= tables
    conn.close()


def test_real_bill_calibration_rules():
    """2026-12 真实支付宝账单校准回归：平台泛类目不得覆盖关键词规则。"""
    from selfcfo.ingest.classify import classify_row
    cases = [
        # (对方, 商品, 备注, raw_type, 方向, 平台分类, 期望类别)
        ("西安电子科技大学", "1650-丁香一层-94D3", "", "教育培训", "EXPENSE", "教育培训", "餐饮美食"),
        ("西安电子科技大学", "西电点餐", "", "教育培训", "EXPENSE", "教育培训", "餐饮美食"),
        ("慧生活798", "陕西西安电子科技大学水控消费", "", "生活服务", "EXPENSE", "生活服务", "餐饮美食"),
        ("Yuansfer", "Apple Gift Card US", "", "其他", "EXPENSE", "其他", "文化娱乐"),
        ("恒通香港通訊有限公司", "", "", "其他", "EXPENSE", "其他", "通讯网络"),
        ("阿里云", "充值:阿里云服务购买", "", "商业服务", "EXPENSE", "商业服务", "其他支出"),
        ("书航", "电动车转让（陕A1261096）", "", "教育培训", "EXPENSE", "教育培训", "交通出行"),
        ("教育部学生服务与素质发展中心", "推免报名费", "", "教育培训", "EXPENSE", "教育培训", "教育学习"),
        ("抖音生活服务商家", "今日特惠", "", "文化休闲", "EXPENSE", "文化休闲", "文化娱乐"),
        ("高德地图", "高德地图景区门票订单", "", "生活服务", "EXPENSE", "生活服务", "文化娱乐"),
    ]
    for cp, goods, note, rt, direction, pc, want in cases:
        cat, _src, _conf = classify_row(cp, goods, note, rt, direction, pc)
        assert cat == want, f"{cp}/{goods}: 期望 {want}, 实际 {cat}"
