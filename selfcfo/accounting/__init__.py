"""S2 核算底座：CPI/实际利率、固定资产折旧、三表、核心指标。"""
from .inflation import real_rate, real_rate_for, get_cpi, set_cpi, purchasing_power
from .assets import (BOOK_DEPRECIATION, add_asset, build_depreciation,
                     book_net_value, assets_net_value)
from .statements import (income_statement, cashflow_statement, balance_sheet,
                         generate_month, generate_range, get_statement, latest_month)
from .metrics import summary

__all__ = [
    "real_rate", "real_rate_for", "get_cpi", "set_cpi", "purchasing_power",
    "BOOK_DEPRECIATION", "add_asset", "build_depreciation",
    "book_net_value", "assets_net_value",
    "income_statement", "cashflow_statement", "balance_sheet",
    "generate_month", "generate_range", "get_statement", "latest_month",
    "summary",
]
