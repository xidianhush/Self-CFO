"""S3 消费与采购量化决策引擎：NPV/IRR + 分期分析 + 持有成本模型。"""
from .depreciation_dict import (MARKET_CURVES, DEFAULT_HOLD_MONTHS,
                                market_retention, market_value)
from .npv import npv, irr, decide_npv, installment_analysis
from .holding_cost import decide_holding
from .log import log_decision, RULE_VERSION

__all__ = [
    "MARKET_CURVES", "DEFAULT_HOLD_MONTHS", "market_retention", "market_value",
    "npv", "irr", "decide_npv", "installment_analysis", "decide_holding",
    "log_decision", "RULE_VERSION",
]
