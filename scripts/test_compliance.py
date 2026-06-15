#!/usr/bin/env python3
"""compliance_check.py 新增/修复检查的单元测试。

覆盖本轮新增：住宿单价超标、税号核对、连号白名单豁免、交通同城豁免、
以及 check_large_amounts 不再污染输入。
运行：cd scripts && python -m pytest test_compliance.py -v
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import compliance_check as cc


POLICY = {
    "source": "差旅管理办法",
    "company_name": "测试科技有限公司",
    "company_tax_id": "91110108MA01CORRECT",
    "rules": {
        "accommodation_limits": {"一线城市": 500, "其他城市": 350},
        "large_amount_threshold": 2000,
        "serial_invoice_threshold": 3,
    },
}


# ── 住宿单价超标 ──────────────────────────────────────────────
def test_accommodation_price_over_limit():
    invs = [{"id": 1, "category": "住宿", "amount": 680, "city": "上海",
             "city_tier": "一线城市", "is_valid_invoice": True}]
    r = cc.check_accommodation_price(invs, policy=POLICY)
    assert len(r) == 1 and r[0]["level"] == "error"

def test_accommodation_price_within_limit():
    invs = [{"id": 1, "category": "住宿", "amount": 480, "city": "上海",
             "city_tier": "一线城市", "is_valid_invoice": True}]
    r = cc.check_accommodation_price(invs, policy=POLICY)
    assert r == []

def test_accommodation_price_multi_night_unit():
    # 2 晚共 800，单价 400，一线上限 500 → 不超标
    invs = [{"id": 1, "category": "住宿", "amount": 800, "nights": 2,
             "city": "上海", "city_tier": "一线城市", "is_valid_invoice": True}]
    r = cc.check_accommodation_price(invs, policy=POLICY)
    assert r == []

def test_accommodation_price_no_policy_skips():
    invs = [{"id": 1, "category": "住宿", "amount": 9999, "is_valid_invoice": True}]
    r = cc.check_accommodation_price(invs, policy=None)
    assert r[0]["level"] == "skip"


# ── 税号核对 ──────────────────────────────────────────────────
def test_tax_id_mismatch_flagged():
    invs = [{"id": 1, "invoice_type": "增值税专用发票", "invoice_header": "测试科技有限公司",
             "invoice_tax_id": "91110108WRONG0000X", "amount": 100}]
    r = cc.check_invoice_validity(invs, company_name="测试科技有限公司",
                                  company_tax_id="91110108MA01CORRECT")
    tax_errs = [x for x in r if x.get("check") == "tax_id" and x["level"] == "error"]
    assert len(tax_errs) == 1

def test_tax_id_match_passes():
    invs = [{"id": 1, "invoice_type": "增值税专用发票", "invoice_header": "测试科技有限公司",
             "invoice_tax_id": "91110108MA01CORRECT", "amount": 100}]
    r = cc.check_invoice_validity(invs, company_name="测试科技有限公司",
                                  company_tax_id="91110108MA01CORRECT")
    tax_errs = [x for x in r if x.get("check") == "tax_id" and x["level"] == "error"]
    assert tax_errs == []

def test_tax_id_special_invoice_missing_warns():
    invs = [{"id": 1, "invoice_type": "增值税专用发票", "invoice_header": "测试科技有限公司",
             "amount": 100}]
    r = cc.check_invoice_validity(invs, company_name="测试科技有限公司",
                                  company_tax_id="91110108MA01CORRECT")
    tax_warns = [x for x in r if x.get("check") == "tax_id" and x["level"] == "warn"]
    assert len(tax_warns) == 1


# ── 连号白名单豁免 ────────────────────────────────────────────
def test_serial_whitelist_exempts_12306():
    invs = [{"id": i, "vendor": "12306", "invoice_id": f"10000{i}",
             "invoice_type": "增值税电子发票"} for i in range(1, 4)]
    assert cc.check_serial_invoices(invs) == []

def test_serial_flags_normal_vendor():
    invs = [{"id": i, "vendor": "某餐厅", "invoice_id": f"20000{i}",
             "invoice_type": "增值税普通发票"} for i in range(1, 4)]
    r = cc.check_serial_invoices(invs)
    assert len(r) == 1 and r[0]["vendor"] == "某餐厅"

def test_serial_custom_whitelist():
    invs = [{"id": i, "vendor": "自营票务", "invoice_id": f"30000{i}",
             "invoice_type": "增值税普通发票"} for i in range(1, 4)]
    assert cc.check_serial_invoices(invs, whitelist=["自营票务"]) == []


# ── 交通同城豁免 ──────────────────────────────────────────────
def test_transport_same_cluster_exempt():
    invs = [
        {"id": 1, "category": "交通", "amount": 50, "description": "广州→佛山",
         "city": "广州", "date": "2026-05-10", "is_valid_invoice": True},
        {"id": 2, "category": "餐饮", "amount": 50, "city": "佛山",
         "date": "2026-05-11", "is_valid_invoice": True},
    ]
    assert cc.check_transportation_gaps(invs) == []

def test_transport_custom_exempt_pair():
    invs = [
        {"id": 1, "category": "交通", "amount": 50, "description": "甲市→乙市",
         "city": "甲市", "date": "2026-05-10", "is_valid_invoice": True},
        {"id": 2, "category": "餐饮", "amount": 50, "city": "乙市",
         "date": "2026-05-11", "is_valid_invoice": True},
    ]
    assert cc.check_transportation_gaps(invs, exempt_pairs=[["甲市", "乙市"]]) == []


# ── check_large_amounts 不污染输入 ────────────────────────────
def test_large_amounts_does_not_mutate_input():
    invs = [{"id": 1, "amount": 5000, "is_valid_invoice": True, "description": "设备"}]
    cc.check_large_amounts(invs, policy=POLICY)
    assert "_source" not in invs[0]  # 原始数据未被污染
