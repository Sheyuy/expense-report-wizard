#!/usr/bin/env python3
"""amounts.py 金额计算引擎单元测试。

聚焦"算钱必须准"：货币精度、四舍五入、边界值、配对逻辑。
运行：cd scripts && python -m pytest test_amounts.py -v
"""
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(__file__))

from amounts import (
    to_money, per_diem, separate_tax, sum_deductible_tax,
    is_redletter, offset_redletter, split_by_payment_method,
)


# ── 货币精度 ──────────────────────────────────────────────────
def test_to_money_avoids_float_error():
    # 0.1 + 0.2 在 float 下是 0.30000000000000004
    assert to_money(0.1) + to_money(0.2) == Decimal("0.30")

def test_to_money_rounds_half_up():
    assert to_money("1.005") == Decimal("1.01")   # 进位
    assert to_money("1.004") == Decimal("1.00")

def test_to_money_handles_none_and_empty():
    assert to_money(None) == Decimal("0.00")
    assert to_money("") == Decimal("0.00")


# ── 差旅补贴 ──────────────────────────────────────────────────
def test_per_diem_full():
    r = per_diem(5, 100, "full")
    assert r["total"] == "500.00"

def test_per_diem_half_end():
    # 出发返程各半天 → 5 天算 4 天
    r = per_diem(5, 100, "half-end")
    assert r["days_counted"] == "4"
    assert r["total"] == "400.00"

def test_per_diem_half_end_single_day():
    # 仅 1 天不再减半
    r = per_diem(1, 100, "half-end")
    assert r["total"] == "100.00"

def test_per_diem_deduct_meals():
    # 含餐扣减：5天×100 - 已实报餐费150
    r = per_diem(5, 100, "full", deduct_meals=150)
    assert r["total"] == "350.00"

def test_per_diem_deduct_cannot_go_negative():
    r = per_diem(1, 100, "full", deduct_meals=500)
    assert r["total"] == "0.00"

def test_per_diem_workday_mode():
    # workday 模式直接采用传入的工作日天数
    r = per_diem(3, 120, "workday")
    assert r["total"] == "360.00"


# ── 税额分离 ──────────────────────────────────────────────────
def test_separate_tax_with_ocr_amount():
    inv = {"amount": 1060, "invoice_type": "增值税专用发票", "tax_amount": 60}
    r = separate_tax(inv)
    assert r["net"] == "1000.00"
    assert r["tax"] == "60.00"
    assert r["deductible"] is True

def test_separate_tax_by_rate():
    # 价税合计 106，税率 6% → 不含税 100，税额 6
    inv = {"amount": 106, "invoice_type": "增值税电子发票", "tax_rate": 0.06}
    r = separate_tax(inv)
    assert r["net"] == "100.00"
    assert r["tax"] == "6.00"

def test_separate_tax_13_percent_rounding():
    # 113 / 1.13 = 100.00, 税额 13.00
    inv = {"amount": 113, "invoice_type": "增值税专用发票", "tax_rate": 0.13}
    r = separate_tax(inv)
    assert r["net"] == "100.00"
    assert r["tax"] == "13.00"

def test_separate_tax_non_deductible_type():
    inv = {"amount": 200, "invoice_type": "火车票"}
    r = separate_tax(inv)
    assert r["tax"] == "0.00"
    assert r["deductible"] is False

def test_separate_tax_no_rate_no_amount_does_not_fabricate():
    # 没税额也没税率：不杜撰，税额记 0
    inv = {"amount": 500, "invoice_type": "增值税专用发票"}
    r = separate_tax(inv)
    assert r["tax"] == "0.00"
    assert "未分离" in r["method"]

def test_sum_deductible_tax():
    invs = [
        {"amount": 1060, "invoice_type": "增值税专用发票", "tax_amount": 60},
        {"amount": 106, "invoice_type": "增值税电子发票", "tax_rate": 0.06},
        {"amount": 200, "invoice_type": "火车票"},  # 不计
    ]
    assert sum_deductible_tax(invs) == "66.00"


# ── 红字冲销 ──────────────────────────────────────────────────
def test_is_redletter_by_negative_amount():
    assert is_redletter({"amount": -100}) is True

def test_is_redletter_by_keyword():
    assert is_redletter({"amount": 50, "description": "高铁改签退票费"}) is True

def test_is_redletter_normal_invoice():
    assert is_redletter({"amount": 100, "description": "酒店住宿"}) is False

def test_offset_redletter_basic():
    invs = [
        {"id": 1, "amount": 1000, "vendor": "携程", "invoice_type": "增值税电子发票"},
        {"id": 2, "amount": -300, "vendor": "携程", "invoice_type": "红字发票"},
    ]
    r = offset_redletter(invs)
    assert r["positive_total"] == "1000.00"
    assert r["redletter_total"] == "300.00"
    assert r["net_total"] == "700.00"

def test_offset_redletter_pairs_match():
    # 原票 500 + 红字 500 同 vendor → 配对成功，净额 0
    invs = [
        {"id": 1, "amount": 500, "vendor": "东航", "invoice_type": "机票行程单"},
        {"id": 2, "amount": -500, "vendor": "东航", "invoice_type": "红字发票"},
    ]
    r = offset_redletter(invs)
    assert r["net_total"] == "0.00"
    assert r["pairs"][0]["matched_original_id"] == 1

def test_offset_excludes_non_invoice():
    invs = [
        {"id": 1, "amount": 1000, "vendor": "A", "invoice_type": "增值税专用发票"},
        {"id": 2, "amount": 999, "vendor": "B", "invoice_type": "收据"},  # 非发票，不计
    ]
    r = offset_redletter(invs)
    assert r["positive_total"] == "1000.00"


# ── 支付方式拆分 ──────────────────────────────────────────────
def test_split_by_payment_method():
    invs = [
        {"id": 1, "amount": 1000, "payment_method": "个人垫付", "invoice_type": "增值税专用发票"},
        {"id": 2, "amount": 800, "payment_method": "公司账户", "invoice_type": "增值税专用发票"},
        {"id": 3, "amount": 200, "invoice_type": "火车票"},  # 未标注
    ]
    r = split_by_payment_method(invs)
    assert r["personal_total"] == "1000.00"
    assert r["company_total"] == "800.00"
    assert r["unknown_total"] == "200.00"

def test_split_personal_with_redletter():
    # 个人垫付组内含红字冲减
    invs = [
        {"id": 1, "amount": 1000, "payment_method": "个人垫付", "vendor": "X", "invoice_type": "增值税专用发票"},
        {"id": 2, "amount": -100, "payment_method": "个人垫付", "vendor": "X", "invoice_type": "红字发票"},
    ]
    r = split_by_payment_method(invs)
    assert r["personal_total"] == "900.00"
