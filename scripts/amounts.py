#!/usr/bin/env python3
"""
金额计算引擎 - 出差报销整理向导

把报销中所有"算钱"的逻辑集中到这里，做成纯函数，确保可测试、可复算。
财务工具算错一分钱都是事故，因此：
  - 一律用 Decimal 做货币运算，避免浮点误差
  - 统一四舍五入到分（0.01），ROUND_HALF_UP
  - 所有函数无副作用，输入不可变，输出新对象

三大计算能力：
  1. per_diem        差旅补贴：实际天数 × 每日标准（支持自然日/工作日/出发返程半天）
  2. separate_tax    税额分离：从价税合计中分离可抵扣税额（专票/电票）
  3. offset_redletter 红字冲销：退改签/红字发票与原票配对，金额作负数冲减

用法（命令行，便于排查）：
  python amounts.py per-diem --days 5 --rate 100 --mode half-end
  python amounts.py tax --input invoices.json
  python amounts.py offset --input invoices.json
  python amounts.py all --input invoices.json --policy policy.json
"""

from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
import json
import argparse
import sys


CENT = Decimal("0.01")


def to_money(value) -> Decimal:
    """把任意数值安全转成 Decimal 货币值（两位小数）。"""
    if value is None or value == "":
        return Decimal("0.00")
    # 经由 str 转换，避免 float 的二进制误差（如 0.1+0.2）
    d = Decimal(str(value))
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


def money_str(value) -> str:
    """货币值转字符串，固定两位小数。"""
    return f"{to_money(value):.2f}"


# ── 1. 差旅补贴计算 ───────────────────────────────────────────
def per_diem(days, daily_rate, mode="full", deduct_meals=0):
    """
    计算差旅补贴。

    days        出差实际天数（自然日，整数）
    daily_rate  每日补贴标准
    mode        计算模式：
                  "full"      每天按整天算（默认）
                  "half-end"  出发日和返程日各按半天（即总天数 - 1）
                  "workday"   仅工作日计补贴（需配合 workdays 传入实际工作日数）
    deduct_meals 含餐扣减：若餐费已实报，按张数从补贴中扣除的金额合计

    返回 dict：{days_counted, daily_rate, gross, deduct_meals, total}
    """
    rate = to_money(daily_rate)
    d = Decimal(str(days))

    if mode == "half-end":
        # 出发、返程各半天：等价于 (days - 1) 个整天
        counted = d - Decimal("1") if d > 1 else d
    elif mode == "workday":
        # workday 模式下 days 即应传入工作日天数，直接采用
        counted = d
    else:  # full
        counted = d

    if counted < 0:
        counted = Decimal("0")

    gross = (counted * rate).quantize(CENT, rounding=ROUND_HALF_UP)
    deduct = to_money(deduct_meals)
    total = (gross - deduct).quantize(CENT, rounding=ROUND_HALF_UP)
    if total < 0:
        total = Decimal("0.00")

    return {
        "days_counted": str(counted),
        "daily_rate": money_str(rate),
        "gross": money_str(gross),
        "deduct_meals": money_str(deduct),
        "total": money_str(total),
    }


# ── 2. 税额分离 ───────────────────────────────────────────────
# 可抵扣的发票类型（专票、可抵扣电票）
DEDUCTIBLE_TYPES = {"增值税专用发票", "增值税电子发票"}


def separate_tax(invoice):
    """
    从单张发票分离价税。

    优先级：
      1. 若发票已带 tax_amount（OCR 提取的税额），直接采用，反算不含税额
      2. 否则若带 tax_rate（税率，如 0.06/0.09/0.13），用价税合计反算
      3. 否则无法分离，税额记 0，整额计入不含税（仅作汇总，不杜撰税率）

    只对 DEDUCTIBLE_TYPES 做分离；其他类型税额一律 0。

    返回 dict：{amount(价税合计), net(不含税), tax(税额), deductible(bool), method}
    """
    amount = to_money(invoice.get("amount", 0))
    inv_type = invoice.get("invoice_type", "")
    deductible = inv_type in DEDUCTIBLE_TYPES

    if not deductible:
        return {
            "amount": money_str(amount), "net": money_str(amount),
            "tax": "0.00", "deductible": False, "method": "非抵扣类型",
        }

    tax_amount = invoice.get("tax_amount")
    tax_rate = invoice.get("tax_rate")

    if tax_amount is not None and tax_amount != "":
        tax = to_money(tax_amount)
        net = (amount - tax).quantize(CENT, rounding=ROUND_HALF_UP)
        method = "采用OCR税额"
    elif tax_rate is not None and tax_rate != "":
        rate = Decimal(str(tax_rate))
        # 价税合计 = 不含税 × (1 + 税率) → 不含税 = 合计 / (1+税率)
        net = (amount / (Decimal("1") + rate)).quantize(CENT, rounding=ROUND_HALF_UP)
        tax = (amount - net).quantize(CENT, rounding=ROUND_HALF_UP)
        method = f"按税率{rate}反算"
    else:
        # 没有税额也没有税率：不杜撰，税额记 0
        return {
            "amount": money_str(amount), "net": money_str(amount),
            "tax": "0.00", "deductible": True, "method": "缺税额/税率，未分离",
        }

    if tax < 0:
        tax = Decimal("0.00")
        net = amount
    return {
        "amount": money_str(amount), "net": money_str(net),
        "tax": money_str(tax), "deductible": True, "method": method,
    }


def sum_deductible_tax(invoices):
    """汇总所有发票的可抵扣税额合计。返回 money 字符串。"""
    total = Decimal("0.00")
    for inv in invoices:
        r = separate_tax(inv)
        total += to_money(r["tax"])
    return money_str(total)


# ── 3. 红字/退改签冲销 ────────────────────────────────────────
# 红字/退款类发票类型或标记
REDLETTER_TYPES = {"红字发票", "退款单"}


def is_redletter(invoice):
    """判断一张凭证是否为红字/退款/冲销类。
    判定依据（任一成立）：
      - invoice_type 属于 REDLETTER_TYPES
      - 显式标记 is_redletter=True
      - amount 为负数（已是冲减额）
      - description 含退款/退票/改签退/红字/冲销等关键词
    """
    if invoice.get("invoice_type") in REDLETTER_TYPES:
        return True
    if invoice.get("is_redletter") is True:
        return True
    if to_money(invoice.get("amount", 0)) < 0:
        return True
    desc = invoice.get("description", "")
    for kw in ("退款", "退票", "改签退", "红字", "冲销", "冲红"):
        if kw in desc:
            return True
    return False


def offset_redletter(invoices):
    """
    红字/退改签冲销：把红字票金额作为负数，从报销总额中冲减。

    返回 dict：
      {
        "positive_total": 正常发票金额合计,
        "redletter_total": 红字冲减额合计（正数表示被冲减的金额）,
        "net_total": 冲销后净额,
        "redletters": [冲减明细],
        "pairs": [原票↔红字票配对（按 vendor+绝对金额匹配上的）],
      }
    配对策略：红字票按 (vendor, abs(amount)) 尝试匹配一张未被匹配的正常票，
    匹配上则记入 pairs（便于审计来源），匹配不上仍照常冲减（不漏冲）。
    """
    positives = []
    redletters = []
    for inv in invoices:
        if inv.get("invoice_type") in NON_INVOICE_TYPES_LOCAL:
            continue
        if is_redletter(inv):
            redletters.append(inv)
        else:
            positives.append(inv)

    positive_total = Decimal("0.00")
    for inv in positives:
        positive_total += to_money(inv.get("amount", 0))

    redletter_total = Decimal("0.00")
    pairs = []
    matched_pos_ids = set()
    detail = []
    for r in redletters:
        amt = abs(to_money(r.get("amount", 0)))
        redletter_total += amt
        # 尝试配对：同 vendor 且金额相等的未匹配正常票
        match = None
        for p in positives:
            if id(p) in matched_pos_ids:
                continue
            if p.get("vendor") == r.get("vendor") and to_money(p.get("amount", 0)) == amt:
                match = p
                matched_pos_ids.add(id(p))
                break
        pairs.append({
            "redletter_id": r.get("id", "?"),
            "amount": money_str(amt),
            "matched_original_id": match.get("id") if match else None,
            "vendor": r.get("vendor", ""),
        })
        detail.append({
            "id": r.get("id", "?"), "date": r.get("date", ""),
            "description": r.get("description", ""), "offset_amount": money_str(amt),
        })

    net_total = (positive_total - redletter_total).quantize(CENT, rounding=ROUND_HALF_UP)
    return {
        "positive_total": money_str(positive_total),
        "redletter_total": money_str(redletter_total),
        "net_total": money_str(net_total),
        "redletters": detail,
        "pairs": pairs,
    }


# ── 4. 按支付方式拆分（个人垫付 vs 公司账户） ──────────────────
PAYMENT_PERSONAL = "个人垫付"
PAYMENT_COMPANY = "公司账户"


def split_by_payment_method(invoices):
    """
    按 payment_method 字段把报销拆成"个人垫付（需还款）"与"公司账户支付（已付，不再报）"。
    缺字段的归入 unknown（默认按个人垫付处理，但单列提示，避免误判）。
    红字票按其原属性参与各自分组的净额计算。

    返回 dict：{personal_total, company_total, unknown_total, groups{...}}
    """
    groups = {PAYMENT_PERSONAL: [], PAYMENT_COMPANY: [], "未标注": []}
    for inv in invoices:
        if inv.get("invoice_type") in NON_INVOICE_TYPES_LOCAL:
            continue
        pm = inv.get("payment_method")
        if pm == PAYMENT_PERSONAL:
            groups[PAYMENT_PERSONAL].append(inv)
        elif pm == PAYMENT_COMPANY:
            groups[PAYMENT_COMPANY].append(inv)
        else:
            groups["未标注"].append(inv)

    def group_net(items):
        return offset_redletter(items)["net_total"]

    return {
        "personal_total": group_net(groups[PAYMENT_PERSONAL]),
        "company_total": group_net(groups[PAYMENT_COMPANY]),
        "unknown_total": group_net(groups["未标注"]),
        "counts": {k: len(v) for k, v in groups.items()},
    }


# 本模块内独立维护非发票类型集合，避免依赖 compliance_check 的导入
NON_INVOICE_TYPES_LOCAL = {"费用清单", "收据", "支付记录", "预订单", "购物小票"}


# ── CLI ───────────────────────────────────────────────────────
def _load_invoices(path):
    if not path:
        data = json.load(sys.stdin)
    else:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    if isinstance(data, dict) and "invoices" in data:
        return data["invoices"]
    return data


def main():
    parser = argparse.ArgumentParser(description="报销金额计算引擎")
    sub = parser.add_subparsers(dest="cmd")

    p1 = sub.add_parser("per-diem", help="差旅补贴")
    p1.add_argument("--days", type=int, required=True)
    p1.add_argument("--rate", required=True)
    p1.add_argument("--mode", default="full", choices=["full", "half-end", "workday"])
    p1.add_argument("--deduct-meals", default=0)

    p2 = sub.add_parser("tax", help="税额分离汇总")
    p2.add_argument("--input", "-i", default="")

    p3 = sub.add_parser("offset", help="红字冲销")
    p3.add_argument("--input", "-i", default="")

    p4 = sub.add_parser("payment", help="按支付方式拆分")
    p4.add_argument("--input", "-i", default="")

    args = parser.parse_args()

    if args.cmd == "per-diem":
        print(json.dumps(per_diem(args.days, args.rate, args.mode, args.deduct_meals), ensure_ascii=False, indent=2))
    elif args.cmd == "tax":
        invs = _load_invoices(args.input)
        out = {"per_invoice": [separate_tax(i) for i in invs], "deductible_tax_total": sum_deductible_tax(invs)}
        print(json.dumps(out, ensure_ascii=False, indent=2))
    elif args.cmd == "offset":
        print(json.dumps(offset_redletter(_load_invoices(args.input)), ensure_ascii=False, indent=2))
    elif args.cmd == "payment":
        print(json.dumps(split_by_payment_method(_load_invoices(args.input)), ensure_ascii=False, indent=2))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
