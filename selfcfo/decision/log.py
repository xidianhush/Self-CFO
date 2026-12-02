"""S3 决策留痕：所有决策写入 decision_log，可追溯、可复现。

decision_id 由 kind + 规范化输入 确定性派生：相同输入重复决策 → 覆盖同一条记录，
不产生重复留痕（与「相同输入相同输出」原则一致）。
"""
from __future__ import annotations

import hashlib
import json

RULE_VERSION = "s3-v1"


def _canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def log_decision(conn, kind: str, inputs: dict, result: dict,
                 conclusion: str, rule_version: str = RULE_VERSION) -> str:
    did = "d_" + hashlib.sha1(f"{kind}|{_canonical(inputs)}".encode("utf-8")).hexdigest()[:16]
    conn.execute("DELETE FROM decision_log WHERE decision_id=?", [did])
    conn.execute(
        "INSERT INTO decision_log(decision_id,kind,inputs_json,assumptions_json,"
        "result_json,conclusion,rule_version) VALUES (?,?,?,?,?,?,?)",
        [did, kind, _canonical(inputs),
         _canonical(result.get("assumptions", [])),
         _canonical(result), conclusion, rule_version])
    return did
