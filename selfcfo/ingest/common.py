"""解析公共工具：编码探测、表头定位、金额/时间清洗、去重指纹。

设计原则：所有函数纯确定性（相同输入→相同输出），不依赖网络。
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from pathlib import Path

import pandas as pd


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha1_text(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def decode_bill_bytes(raw: bytes) -> str:
    """支付宝官方导出为 GBK；微信为 UTF-8(BOM)。按序严格尝试，避免乱码入库。"""
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    # 兜底：gb18030 替换非法字节（极端损坏文件，仍保证可解析）
    return raw.decode("gb18030", errors="replace")


def read_rows(path: str | Path) -> list[list[str]]:
    """把 CSV / XLSX 统一读成二维字符串表（不做表头假设）。"""
    path = Path(path)
    if path.suffix.lower() in (".xlsx", ".xls"):
        df = pd.read_excel(path, header=None, dtype=str)
        return [["" if pd.isna(v) else str(v).strip() for v in row]
                for row in df.itertuples(index=False, name=None)]
    text = decode_bill_bytes(path.read_bytes())
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text))]


def find_header_row(rows: list[list[str]], required: tuple[str, ...]) -> int:
    """自动定位表头行：首个同时包含全部关键列名的行（处理表头偏移/说明行）。"""
    for i, row in enumerate(rows):
        joined = "|".join(row)
        if all(tok in joined for tok in required):
            return i
    raise ValueError(f"未找到表头行（需包含 {required}）；请确认是官方导出账单文件")


def norm_col(name: str) -> str:
    """列名归一：去空白/全角括号差异，便于跨版本映射。"""
    s = re.sub(r"\s+", "", name)
    s = s.replace("（", "(").replace("）", ")").replace("￥", "").replace("¥", "")
    return s


def col_index(header: list[str]) -> dict[str, int]:
    return {norm_col(c): i for i, c in enumerate(header) if c}


def cell(row: list[str], idx: dict[str, int], *names: str) -> str:
    """按候选列名取值（兼容不同版本字段命名）。"""
    for n in names:
        i = idx.get(norm_col(n))
        if i is not None and i < len(row):
            v = row[i].strip()
            if v and v not in ("/", "-", "--"):
                return v
    return ""


def parse_amount(text: str) -> float:
    """'¥1,234.50' / '1234.50元' / '' → float。无法解析返回 0.0。"""
    if not text:
        return 0.0
    s = re.sub(r"[¥￥元,\s]", "", text)
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group()) if m else 0.0


def parse_time(text: str) -> pd.Timestamp:
    """兼容 2024-01-05 12:30:00 / 2024/1/5 12:30 等官方格式。"""
    ts = pd.to_datetime(text.strip(), errors="coerce", format="mixed")
    if pd.isna(ts):
        raise ValueError(f"无法解析交易时间: {text!r}")
    return ts


def clean_slash(text: str) -> str:
    """微信账单用 '/' 占位空字段。"""
    return "" if text.strip() in ("/", "-", "--") else text.strip()


def dedup_key(platform: str, order_no: str, trade_time, amount: float,
              counterparty: str, note: str) -> str:
    """三级去重的行级指纹：优先平台单号；无单号时用 时间+金额+对方+备注。"""
    if order_no:
        return f"{platform}:no:{order_no}"
    basis = f"{platform}|{pd.Timestamp(trade_time).isoformat()}|{amount:.2f}|{counterparty}|{note}"
    return f"{platform}:fp:{sha1_text(basis)}"


def txn_id_from_dedup(key: str) -> str:
    """txn_id 由 dedup_key 确定性派生 → 重导/重算可复现。"""
    return "t_" + sha1_text(key)[:24]
