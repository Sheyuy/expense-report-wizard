#!/usr/bin/env python3
"""
合规审查脚本 - 出差报销整理向导
用途：对结构化发票数据执行合规检查，输出审查报告

合规检查分三类：
  - 结构化检查（始终执行）：连号发票、住宿缺失、交通断链、日期异常
  - 发票有效性检查（始终执行）：抬头核对、发票章检测、类型识别、重复检测
  - 阈值检查（需要有政策依据）：餐饮人均、住宿单价、大额单笔

没有依据，不判定。所有阈值必须来自用户提供的财务制度，绝不杜撰默认标准。

用法：
  python compliance_check.py --input invoices.json
  python compliance_check.py --input invoices.json --policy policy.json
  python compliance_check.py --input invoices.json --company-name "XX科技有限公司"
  python compliance_check.py --input invoices.json --policy policy.json --company-name "XX科技有限公司"
  python compliance_check.py --input invoices.json --output report.json
  python compliance_check.py --input invoices.json --wecom（输出企微通知格式消息）

环境变量：
  TENCENTCLOUD_SECRET_ID   — 腾讯云 API SecretId（VatInvoiceOCR 需要）
  TENCENTCLOUD_SECRET_KEY  — 腾讯云 API SecretKey（VatInvoiceOCR 需要）

policy.json 格式（从用户财务制度中提取）：
{
  "source": "差旅管理办法",
  "extracted_at": "2026-05-30",
  "company_name": "XX科技有限公司",
  "company_tax_id": "91110108MA01XXXXX",
  "rules": {
    "work_meal_limit": 150,
    "reception_meal_limit": 300,
    "work_meal_warn": null,
    "accommodation_limits": {
      "一线城市": 500,
      "其他城市": 350
    },
    "large_amount_threshold": 2000,
    "serial_invoice_threshold": 3
  }
}

可选阈值（policy.rules 下，用于豁免配置）：
  "serial_invoice_whitelist": ["自营票务"]   连号发票额外豁免供应商（出行平台已内置）
  "transport_exempt_pairs": [["甲市","乙市"]]  交通断链额外豁免同城对

输入 JSON 格式（invoices.json）：
[
  {
    "id": 1,
    "date": "2026-05-10",
    "category": "交通",
    "amount": 553.50,
    "description": "北京→上海高铁G2",
    "vendor": "12306",
    "invoice_id": "E123456789",
    "headcount": null,
    "companions": [],          // 同行人姓名列表，如 ["李明", "王芳"]
    "roommates": [],          // 同住人姓名列表，如 ["张三"]
    "city": "北京",
    "invoice_type": "增值税电子发票",
    "invoice_header": "XX科技有限公司",
    "invoice_tax_id": "91110108MA01XXXXX",  // 购买方税号（专票税号核对用）
    "payment_method": "个人垄付",        // “个人垄付”或“公司账户”，缺省则归入未标注
    "nights": 1,                          // 住宿晚数（住宿单价超标核算用，缺省 1）
    "city_tier": "一线城市",            // 城市分类，对应 accommodation_limits 的 key
    "tax_amount": null,                   // OCR 提取的税额（税额分离优先用）
    "tax_rate": null,                     // 税率如 0.06/0.09/0.13（无税额时用它反算）
    "is_redletter": false,                // 是否红字/退改签冲销票（amount 为负也会被识别）
    "has_seal": true,
    "is_valid_invoice": true,
    "validity_notes": ""
  },
  ...
]
"""

import json
import argparse
import sys
from datetime import datetime, timedelta
from itertools import groupby
from collections import defaultdict


# ── 颜色输出（非 TTY 时自动禁用，避免转义码污染管道/文件输出） ──
import os as _os
_USE_COLOR = sys.stdout.isatty() and _os.environ.get("NO_COLOR") is None

def _c(code, symbol):
    return (f"\033[{code}m{symbol}" if _USE_COLOR else symbol)

GREEN  = _c("92", "✅")
YELLOW = _c("93", "🟡")
RED    = _c("91", "🔴")
WARN   = _c("93", "⚠️")
INFO   = _c("94", "ℹ️")
SKIP   = _c("90", "⏭️")
DOC    = _c("94", "📄")
RESET  = ("\033[0m" if _USE_COLOR else "")

# ── 发票类型常量 ──────────────────────────────────────────────
# 正规发票类型
INVOICE_TYPE_VAT_SPECIAL = "增值税专用发票"
INVOICE_TYPE_VAT_NORMAL = "增值税普通发票"
INVOICE_TYPE_VAT_ELECTRONIC = "增值税电子发票"
INVOICE_TYPE_QUOTA = "定额发票"
INVOICE_TYPE_TRAIN = "火车票"
INVOICE_TYPE_FLIGHT = "机票行程单"
INVOICE_TYPE_TAXI = "出租车票"
INVOICE_TYPE_MOTOR = "机动车销售统一发票"

# 非发票凭证类型
DOC_TYPE_EXPENSE_LIST = "费用清单"
DOC_TYPE_RECEIPT = "收据"
DOC_TYPE_PAYMENT_RECORD = "支付记录"
DOC_TYPE_BOOKING_CONFIRM = "预订单"
DOC_TYPE_SHOPPING_SLIP = "购物小票"

# 需要发票章的类型
SEAL_REQUIRED_TYPES = {INVOICE_TYPE_QUOTA}

# 需要抬头核对的类型
HEADER_CHECK_TYPES = {
    INVOICE_TYPE_VAT_SPECIAL, INVOICE_TYPE_VAT_NORMAL, 
    INVOICE_TYPE_VAT_ELECTRONIC, INVOICE_TYPE_MOTOR
}

# 非发票凭证集合
NON_INVOICE_TYPES = {
    DOC_TYPE_EXPENSE_LIST, DOC_TYPE_RECEIPT,     DOC_TYPE_PAYMENT_RECORD, DOC_TYPE_BOOKING_CONFIRM,
    DOC_TYPE_SHOPPING_SLIP
}

# 连号发票豁免：出行/票务平台开票天然连号（同一购票渠道批量出票），不算异常。
# 可在 policy.rules.serial_invoice_whitelist 追加自定义豁免供应商。
SERIAL_VENDOR_WHITELIST = {
    "12306", "中国铁路", "携程", "飞猪", "同程", "去哪儿", "高德打车",
    "滴滴出行", "滴滴", "东航", "南航", "国航", "航空公司",
}

# 交通断链豁免：同城/近郊城市对（距离近，无需跨城交通凭证）。
# 诚实说明：本脚本不做地理距离计算，而是用可配置的同城群白名单。
# 可在 policy.rules.transport_exempt_pairs 追加自定义豁免城市对。
TRANSPORT_EXEMPT_CLUSTERS = [
    {"广州", "佛山"}, {"深圳", "东莞"}, {"上海", "苏州", "昆山"},
    {"北京", "廊坊"}, {"成都", "德阳"}, {"杭州", "绍兴"},
    {"西安", "咸阳"}, {"长沙", "湘潭", "株洲"},
]


def colored(symbol, text):
    return f"{symbol} {text}{RESET}"


# ── 政策加载 ──────────────────────────────────────────────────
def load_policy(policy_file):
    """从用户提供的财务制度 JSON 文件中加载政策规则"""
    if not policy_file:
        return None
    
    try:
        with open(policy_file, "r", encoding="utf-8") as f:
            policy = json.load(f)
        
        if not isinstance(policy, dict) or "rules" not in policy:
            print(f"⚠️ 政策文件格式不正确，缺少 rules 字段，跳过阈值检查")
            return None
        
        rules = policy["rules"]
        source = policy.get("source", "用户口述")
        
        print(f"📋 已加载财务制度：{source}")
        
        if rules.get("work_meal_limit"):
            print(f"   工作餐上限：¥{rules['work_meal_limit']}/人")
        if rules.get("reception_meal_limit"):
            print(f"   接待餐上限：¥{rules['reception_meal_limit']}/人")
        if rules.get("accommodation_limits"):
            for city, limit in rules["accommodation_limits"].items():
                print(f"   住宿上限（{city}）：¥{limit}/晚")
        if rules.get("large_amount_threshold"):
            print(f"   大额标准：¥{rules['large_amount_threshold']}")
        
        return policy
        
    except FileNotFoundError:
        print(f"⚠️ 政策文件不存在：{policy_file}，仅执行结构化检查")
        return None
    except json.JSONDecodeError:
        print(f"⚠️ 政策文件格式错误，仅执行结构化检查")
        return None


def get_policy_value(policy, key, default=None):
    """从政策中获取规则值，无政策则返回 None（表示跳过该检查）"""
    if policy is None:
        return None
    return policy.get("rules", {}).get(key, default)


# ── 0. 发票有效性检查（始终执行） ────────────────────────────
def check_invoice_validity(invoices, company_name="", company_tax_id=""):
    """
    检查每张发票/凭证的有效性：
    - 抬头核对（需要公司名称）
    - 发票章检测（定额发票）
    - 非发票凭证标注
    - 重复发票检测
    """
    results = []
    
    # 重复发票检测
    seen = {}
    for inv in invoices:
        inv_id = inv.get("invoice_id", "")
        key = (inv_id, inv.get("date", ""), inv.get("amount", 0))
        if inv_id and key in seen:
            results.append({
                "level": "error",
                "invoice": inv,
                "check": "duplicate",
                "msg": f"[重复发票] 发票号 {inv_id} 与第{seen[key]}条重复 → 保留一张，核实是否重复报销",
                "source": ""
            })
        elif inv_id:
            seen[key] = inv.get("id", "?")
    
    for inv in invoices:
        inv_type = inv.get("invoice_type", "")
        inv_header = inv.get("invoice_header", "")
        has_seal = inv.get("has_seal")
        
        # ── 非发票凭证标注 ──
        if inv_type in NON_INVOICE_TYPES:
            type_desc = {
                DOC_TYPE_EXPENSE_LIST: "费用清单，非发票，需补开发票",
                DOC_TYPE_RECEIPT: "收据，不可作为报销凭证",
                DOC_TYPE_PAYMENT_RECORD: "支付记录，仅作佐证",
                DOC_TYPE_BOOKING_CONFIRM: "预订单，需补开发票",
                DOC_TYPE_SHOPPING_SLIP: "购物小票，需补开发票",
            }
            results.append({
                "level": "non_invoice",
                "invoice": inv,
                "check": "invoice_type",
                "msg": f"[非发票] {type_desc.get(inv_type, '非发票凭证')} → 需补开发票，不计入报销金额",
                "source": ""
            })
            continue
        
        # ── 手撕票发票章检测 ──
        if inv_type == INVOICE_TYPE_QUOTA:
            if has_seal is False:
                results.append({
                    "level": "error",
                    "invoice": inv,
                    "check": "seal",
                    "msg": f"[发票无效] 定额发票未加盖发票专用章 → 不可报销，需换开发票",
                    "source": ""
                })
            elif has_seal is None:
                results.append({
                    "level": "warn",
                    "invoice": inv,
                    "check": "seal",
                    "msg": f"[待确认] 无法判断定额发票是否盖有发票专用章 → 请人工检查",
                    "source": ""
                })
        
        # ── 抬头核对 ──
        if inv_type in HEADER_CHECK_TYPES and company_name:
            if not inv_header:
                results.append({
                    "level": "warn",
                    "invoice": inv,
                    "check": "header",
                    "msg": f"[待确认] {inv_type}未识别到开票抬头 → 请人工确认",
                    "source": ""
                })
            elif inv_header.strip() == company_name.strip():
                pass  # 完全匹配，OK
            elif company_name.strip() in inv_header.strip() or inv_header.strip() in company_name.strip():
                # 简称匹配
                results.append({
                    "level": "warn",
                    "invoice": inv,
                    "check": "header",
                    "msg": f"[抬头简称] 购买方「{inv_header}」与公司全称「{company_name}」不完全一致 → 建议确认是否有效",
                    "source": f"公司全称：{company_name}"
                })
            else:
                # 完全不符
                # 检查是否为个人姓名
                is_personal = len(inv_header) <= 4 and not any(c.isdigit() or c.isascii() for c in inv_header)
                if is_personal:
                    results.append({
                        "level": "error",
                        "invoice": inv,
                        "check": "header",
                        "msg": f"[抬头错误] 发票开成个人姓名「{inv_header}」，与公司名称不符 → 需重新开票",
                        "source": f"公司全称：{company_name}"
                    })
                else:
                    results.append({
                        "level": "error",
                        "invoice": inv,
                        "check": "header",
                        "msg": f"[抬头错误] 购买方「{inv_header}」与贵司「{company_name}」完全不符 → 需重新开票",
                        "source": f"公司全称：{company_name}"
                    })

        # ── 税号核对（仅对需抬头核对类型、且已提供公司税号时） ──
        if inv_type in HEADER_CHECK_TYPES and company_tax_id:
            inv_tax_id = (inv.get("invoice_tax_id", "") or "").strip()
            std_tax_id = company_tax_id.strip()
            if inv_tax_id:
                if inv_tax_id.upper() != std_tax_id.upper():
                    results.append({
                        "level": "error",
                        "invoice": inv,
                        "check": "tax_id",
                        "msg": f"[税号不符] 购买方税号「{inv_tax_id}」与贵司税号「{std_tax_id}」不一致 → 专票不可抵扣，需重新开票",
                        "source": f"公司税号：{std_tax_id}"
                    })
            elif inv_type == INVOICE_TYPE_VAT_SPECIAL:
                # 专票必须有购买方税号，缺失则提醒人工核实
                results.append({
                    "level": "warn",
                    "invoice": inv,
                    "check": "tax_id",
                    "msg": f"[税号缺失] 增值税专用发票未识别到购买方税号 → 请人工核实是否影响抵扣",
                    "source": f"公司税号：{std_tax_id}"
                })

    return results


# ── 1. 连号发票检测（结构化检查，始终执行） ───────────────────
def check_serial_invoices(invoices, threshold=3, whitelist=None):
    """检测同一供应商是否存在连续发票号码。
    出行/票务平台（如 12306/携程）天然连号，豁免。"""
    issues = []
    exempt = set(SERIAL_VENDOR_WHITELIST)
    if whitelist:
        exempt |= set(whitelist)
    
    vendor_map = defaultdict(list)
    for inv in invoices:
        if inv.get("invoice_id") and inv.get("vendor"):
            # 跳过非发票凭证
            if inv.get("invoice_type") in NON_INVOICE_TYPES:
                continue
            # 跳过出行平台白名单（天然连号不算异常）
            vendor = inv["vendor"]
            if any(w in vendor for w in exempt):
                continue
            vendor_map[vendor].append(inv["invoice_id"])
    
    for vendor, ids in vendor_map.items():
        numeric_ids = []
        for iid in ids:
            digits = ''.join(filter(str.isdigit, iid))
            if digits:
                numeric_ids.append((int(digits), iid))
        
        if len(numeric_ids) < threshold:
            continue
        
        numeric_ids.sort()
        consecutive = [numeric_ids[0]]
        
        for i in range(1, len(numeric_ids)):
            if numeric_ids[i][0] == numeric_ids[i-1][0] + 1:
                consecutive.append(numeric_ids[i])
            else:
                if len(consecutive) >= threshold:
                    issues.append({
                        "vendor": vendor,
                        "count": len(consecutive),
                        "ids": [c[1] for c in consecutive]
                    })
                consecutive = [numeric_ids[i]]
        
        if len(consecutive) >= threshold:
            issues.append({
                "vendor": vendor,
                "count": len(consecutive),
                "ids": [c[1] for c in consecutive]
            })
    
    return issues


# ── 2. 餐饮人均检测（阈值检查，需要政策） ─────────────────────
def check_dining_per_capita(invoices, policy=None):
    """
    检查餐饮类发票人均消费。
    没有政策时返回跳过标记，不做任何阈值判定。
    """
    results = []
    dining = [inv for inv in invoices if inv["category"] == "餐饮" and inv.get("is_valid_invoice", True)]

    if not dining:
        return results

    work_meal_limit = get_policy_value(policy, "work_meal_limit")
    reception_limit = get_policy_value(policy, "reception_meal_limit")
    work_meal_warn = get_policy_value(policy, "work_meal_warn")
    source = policy.get("source", "用户口述") if policy else ""

    if work_meal_limit is None and reception_limit is None:
        results.append({
            "level": "skip",
            "invoice": None,
            "msg": "[缺少依据] 未提供财务制度，餐饮人均检查跳过 → 如需检查，请提供贵司餐饮标准"
        })
        return results

    for inv in dining:
        amount = inv["amount"]
        headcount = inv.get("headcount") or 1   # 默认为 1 人
        headcount_source = "口述" if inv.get("headcount") else "默认1人"

        per_capita = amount / headcount
        is_reception = headcount > 3 or "接待" in inv.get("description", "")

        if is_reception and reception_limit:
            if per_capita > reception_limit:
                results.append({
                    "level": "error",
                    "invoice": inv,
                    "msg": f"[餐饮超标] 接待餐人均 ¥{per_capita:.0f}（{headcount}人 ¥{amount:.2f}），贵司标准 ¥{reception_limit}/人 → 建议附说明或调整",
                    "source": f"依据：{source}，接待餐上限¥{reception_limit}/人"
                })
        elif not is_reception and work_meal_limit:
            if per_capita > work_meal_limit:
                results.append({
                    "level": "error",
                    "invoice": inv,
                    "msg": f"[餐饮超标] 工作餐人均 ¥{per_capita:.0f}（{headcount}人 ¥{amount:.2f}），贵司标准 ¥{work_meal_limit}/人 → 建议附说明或调整",
                    "source": f"依据：{source}，工作餐上限¥{work_meal_limit}/人"
                })
            elif work_meal_warn and per_capita > work_meal_warn:
                results.append({
                    "level": "warn",
                    "invoice": inv,
                    "msg": f"[餐饮注意] 工作餐人均 ¥{per_capita:.0f}（{headcount}人 ¥{amount:.2f}），接近上限 → 请确认",
                    "source": f"依据：{source}，注意阈值¥{work_meal_warn}/人"
                })

    return results


# ── 2.5 同行人/同住人缺失检测（结构化检查，始终执行） ─────────────
def check_companion_missing(invoices):
    """
    检查多人餐饮/交通/住宿是否有同行人/同住人记录。
    始终执行，不依赖财务制度。
    """
    results = []

    for inv in invoices:
        if inv.get("category") == "交通":
            companions = inv.get("companions", [])
            if companions:
                continue
            # 交通默认 1 人，不强制要求同行人，跳过
            continue

        if inv.get("category") == "住宿":
            roommates = inv.get("roommates", [])
            if roommates:
                continue
            # 住宿默认 1 人，不强制要求同住人，跳过
            continue

        if inv.get("category") == "餐饮":
            headcount = inv.get("headcount") or 1
            if headcount <= 1:
                continue
            companions = inv.get("companions", [])
            if companions:
                continue
            # 多人用餐无同行人记录
            results.append({
                "level": "warn",
                "invoice": inv,
                "msg": f"[同行人缺失] 用餐 {headcount} 人但未标注同行人姓名 → 建议补充（便于证明非私人宴请）",
                "source": ""
            })

    return results


# ── 3. 住宿缺失检测（结构化检查，始终执行） ───────────────────
def check_accommodation_gaps(invoices, resident_city=""):
    """检查出差期间每晚是否有住宿发票"""
    # 只看有效发票
    valid_invoices = [inv for inv in invoices if inv.get("is_valid_invoice", True)]
    if not valid_invoices:
        return []
    
    dates = sorted(set(inv["date"] for inv in valid_invoices))
    if len(dates) < 2:
        return []
    
    start = datetime.strptime(dates[0], "%Y-%m-%d")
    end = datetime.strptime(dates[-1], "%Y-%m-%d")
    
    accommodation_dates = set(
        inv["date"] for inv in valid_invoices if inv["category"] == "住宿"
    )
    
    issues = []
    current = start
    while current < end:
        date_str = current.strftime("%Y-%m-%d")
        if date_str not in accommodation_dates:
            day_cities = [inv.get("city", "") for inv in valid_invoices if inv["date"] == date_str]
            if resident_city and all(c == resident_city for c in day_cities if c):
                pass
            else:
                issues.append({
                    "date": date_str,
                    "msg": f"[住宿缺失] {date_str} 夜间无住宿发票 → 建议补充或说明原因（住朋友家/自费/当天返程）"
                })
        current += timedelta(days=1)
    
    return issues


# ── 4. 交通断链检测（结构化检查，始终执行） ───────────────────
def check_transportation_gaps(invoices, exempt_pairs=None):
    """检测城市间移动是否有对应交通发票。
    同城/近郊城市对（距离近）豁免。"""
    valid_invoices = [inv for inv in invoices if inv.get("is_valid_invoice", True)]
    issues = []

    # 组装豁免城市群（内置 + policy 自定义）
    clusters = [set(c) for c in TRANSPORT_EXEMPT_CLUSTERS]
    if exempt_pairs:
        for pair in exempt_pairs:
            clusters.append(set(pair))

    def same_cluster(a, b):
        for cl in clusters:
            if any(a in c or c in a for c in cl) and any(b in c or c in b for c in cl):
                return True
        return False
    
    date_cities = defaultdict(set)
    for inv in valid_invoices:
        city = inv.get("city", "").strip()
        if city:
            date_cities[inv["date"]].add(city)
    
    transport_routes = set()
    for inv in valid_invoices:
        if inv["category"] == "交通":
            desc = inv.get("description", "")
            for sep in ["→", "->", "—", "至", "到", "-"]:
                if sep in desc:
                    parts = desc.split(sep)
                    if len(parts) >= 2:
                        city_a = parts[0].strip().replace("出发", "").replace("从", "")
                        city_b = parts[1].strip().replace("抵达", "").replace("到达", "")
                        city_a = city_a[-4:] if len(city_a) > 4 else city_a
                        city_b = city_b[:4] if len(city_b) > 4 else city_b
                        transport_routes.add((city_a, city_b))
                        transport_routes.add((city_b, city_a))
                    break
    
    dates = sorted(date_cities.keys())
    for i in range(len(dates) - 1):
        d1, d2 = dates[i], dates[i+1]
        cities1, cities2 = date_cities[d1], date_cities[d2]
        
        diff_cities = cities2 - cities1
        if diff_cities and cities1:
            for new_city in diff_cities:
                has_route = any(
                    (c, new_city) in transport_routes or (new_city, c) in transport_routes
                    for c in cities1
                )
                if not has_route and transport_routes:
                    # 同城/近郊豁免：新城市与当天任一城市同属一个豁免群则不报
                    if any(same_cluster(new_city, c) for c in cities1):
                        continue
                    issues.append({
                        "from_date": d1,
                        "to_date": d2,
                        "from_cities": list(cities1),
                        "to_city": new_city,
                        "msg": f"[交通断链] {d1}→{d2} 出现新城市「{new_city}」但无对应交通票 → 建议补充交通凭证"
                    })
    
    return issues


# ── 5. 大额单笔预警（阈值检查，需要政策） ─────────────────────
def check_accommodation_price(invoices, policy=None):
    """
    检查住宿单晚单价是否超过政策上限。
    accommodation_limits 按城市分类（如 "一线城市":500, "其他城市":350）。
    发票用 inv['city_tier'] 指定城市分类；未标明时用默认档（最宽限额，不误报）。
    没有政策时返回跳过标记，不做任何阈值判定。
    """
    limits = get_policy_value(policy, "accommodation_limits")
    source = policy.get("source", "用户口述") if policy else ""

    if not limits:
        return [{
            "level": "skip", "invoice": None,
            "msg": "[缺少依据] 未提供财务制度，住宿单价检查跳过 → 如需检查，请提供贵司住宿标准",
            "source": ""
        }]

    default_limit = max(limits.values())
    results = []
    accommodation = [inv for inv in invoices
                     if inv.get("category") == "住宿" and inv.get("is_valid_invoice", True)]
    for inv in accommodation:
        amount = inv["amount"]
        nights = inv.get("nights") or 1
        unit_price = amount / nights if nights else amount
        tier = inv.get("city_tier")
        if tier and tier in limits:
            limit = limits[tier]
            tier_label = tier
        else:
            limit = default_limit
            tier_label = "未分类（按最宽限额）"
        if unit_price > limit:
            results.append({
                "level": "error", "invoice": inv,
                "msg": f"[住宿超标] {inv.get('city','')}住宿单价 ¥{unit_price:.2f}/晚（{nights}晚共¥{amount:.2f}），贵司标准 ¥{limit}/晚（{tier_label}） → 建议附说明或调整",
                "source": f"依据：{source}，住宿上限¥{limit}/晚"
            })
    return results


def check_large_amounts(invoices, policy=None):
    """
    标记单笔超过政策标准的发票。
    没有政策时返回跳过标记，不做判定。
    """
    threshold = get_policy_value(policy, "large_amount_threshold")
    source = policy.get("source", "用户口述") if policy else ""
    
    if threshold is None:
        return [{
            "level": "skip",
            "invoice": None,
            "msg": "[缺少依据] 未提供财务制度，大额单笔检查跳过 → 如需检查，请提供贵司大额标准",
            "source": ""
        }]
    
    valid_invoices = [inv for inv in invoices if inv.get("is_valid_invoice", True)]
    large = []
    for inv in valid_invoices:
        if inv["amount"] >= threshold:
            tagged = dict(inv)  # 不污染输入，返回副本
            tagged["_source"] = f"依据：{source}，大额标准¥{threshold}"
            large.append(tagged)
    
    return large


# ── 6. 日期有效性检查（结构化检查，始终执行） ───────────────────
def check_date_validity(invoices, trip_start="", trip_end=""):
    """检查发票日期是否在合理范围内"""
    issues = []
    if not trip_start or not trip_end:
        return issues
    
    start = datetime.strptime(trip_start, "%Y-%m-%d")
    end = datetime.strptime(trip_end, "%Y-%m-%d")
    margin = timedelta(days=7)
    
    for inv in invoices:
        if inv.get("invoice_type") in NON_INVOICE_TYPES:
            continue
        try:
            inv_date = datetime.strptime(inv["date"], "%Y-%m-%d")
            if inv_date < start - margin or inv_date > end + margin:
                issues.append({
                    "invoice": inv,
                    "msg": f"[日期异常] 发票日期 {inv['date']} 超出出差时间（{trip_start}~{trip_end}）超过7天 → 请确认是否属于本次出差"
                })
        except ValueError:
            pass
    
    return issues


# ── 主函数 ────────────────────────────────────────────────────
def run_all_checks(invoices, args, policy=None):
    company_name = ""
    company_tax_id = ""
    
    # 优先从政策中获取公司名称
    if policy:
        company_name = policy.get("company_name", "")
        company_tax_id = policy.get("company_tax_id", "")
    
    # 命令行参数覆盖
    if getattr(args, "company_name", ""):
        company_name = args.company_name
    if getattr(args, "company_tax_id", ""):
        company_tax_id = args.company_tax_id
    
    report = {
        "serial_invoices": [],
        "invoice_validity": [],
        "dining_issues": [],
        "accommodation_gaps": [],
        "accommodation_price": [],
        "transport_gaps": [],
        "large_amounts": [],
        "date_validity": [],
        "has_policy": policy is not None,
        "policy_source": policy.get("source", "") if policy else "",
        "company_name": company_name
    }
    
    check_type = getattr(args, "check", "all")
    
    # 结构化检查（始终执行）
    if check_type in ("all", "serial-invoice"):
        serial_threshold = get_policy_value(policy, "serial_invoice_threshold", 3)
        report["serial_invoices"] = check_serial_invoices(
            invoices, threshold=serial_threshold,
            whitelist=get_policy_value(policy, "serial_invoice_whitelist")
        )
    
    # 发票有效性检查（始终执行）
    if check_type in ("all", "validity"):
        report["invoice_validity"] = check_invoice_validity(
            invoices, company_name=company_name, company_tax_id=company_tax_id
        )
    
    if check_type in ("all", "accommodation"):
        report["accommodation_gaps"] = check_accommodation_gaps(
            invoices,
            resident_city=getattr(args, "resident_city", "")
        )
    
    if check_type in ("all", "transport"):
        report["transport_gaps"] = check_transportation_gaps(
            invoices,
            exempt_pairs=get_policy_value(policy, "transport_exempt_pairs")
        )
    
    if check_type in ("all", "date"):
        report["date_validity"] = check_date_validity(
            invoices,
            trip_start=getattr(args, "trip_start", ""),
            trip_end=getattr(args, "trip_end", "")
        )

    # 同行人/同住人缺失检测（结构化检查，始终执行）
    if check_type in ("all", "companion"):
        report["companion_missing"] = check_companion_missing(invoices)

    # 阈值检查（需要政策依据）
    if check_type in ("all", "dining"):
        report["dining_issues"] = check_dining_per_capita(invoices, policy=policy)
    
    if check_type in ("all", "large"):
        report["large_amounts"] = check_large_amounts(invoices, policy=policy)

    if check_type in ("all", "accommodation-price"):
        report["accommodation_price"] = check_accommodation_price(invoices, policy=policy)
    
    return report


def has_severe_issues(report):
    """检查是否存在🔴严重问题（用于企微通知触发判断）"""
    if report["serial_invoices"]:
        return True
    # 发票有效性中的🔴
    validity_errors = [v for v in report.get("invoice_validity", []) if v.get("level") == "error"]
    if validity_errors:
        return True
    dining_errors = [d for d in report["dining_issues"] if d.get("level") == "error"]
    if dining_errors:
        return True
    acc_price_errors = [a for a in report.get("accommodation_price", []) if a.get("level") == "error"]
    if acc_price_errors:
        return True
    return False


def generate_wecom_message(report):
    """生成企微通知消息内容（仅包含🔴严重问题）"""
    lines = ["🔴 出差报销合规预警\n"]
    count = 0
    
    if report["serial_invoices"]:
        count += len(report["serial_invoices"])
        lines.append(f"1. 连号发票预警：发现 {len(report['serial_invoices'])} 处连号发票")
    
    validity_errors = [v for v in report.get("invoice_validity", []) if v.get("level") == "error"]
    if validity_errors:
        count += len(validity_errors)
        header_issues = [v for v in validity_errors if v.get("check") == "header"]
        seal_issues = [v for v in validity_errors if v.get("check") == "seal"]
        dup_issues = [v for v in validity_errors if v.get("check") == "duplicate"]
        if header_issues:
            lines.append(f"2. 抬头不符：发现 {len(header_issues)} 张发票抬头错误")
        tax_issues = [v for v in validity_errors if v.get("check") == "tax_id"]
        if tax_issues:
            lines.append(f"6. 税号不符：发现 {len(tax_issues)} 张专票税号不一致")
        if seal_issues:
            lines.append(f"3. 发票章缺失：发现 {len(seal_issues)} 张定额发票未盖章")
        if dup_issues:
            lines.append(f"4. 重复发票：发现 {len(dup_issues)} 张重复发票")
    
    dining_errors = [d for d in report["dining_issues"] if d.get("level") == "error"]
    if dining_errors:
        count += len(dining_errors)
        lines.append(f"5. 餐饮超标：发现 {len(dining_errors)} 项严重超标")
    
    acc_price_errors = [a for a in report.get("accommodation_price", []) if a.get("level") == "error"]
    if acc_price_errors:
        count += len(acc_price_errors)
        lines.append(f"7. 住宿超标：发现 {len(acc_price_errors)} 张住宿单价超标")
    
    if count == 0:
        return None
    
    lines.insert(1, f"发现 {count} 项需处理问题：\n")
    lines.append("\n请尽快核实，详细报告见 WorkBuddy 对话。")
    return "\n".join(lines)


def print_summary_table(report):
    """打印摘要表（始终输出）"""
    print("\n" + "="*60)
    print("🔍 合规审查摘要")
    print("="*60)
    
    has_policy = report.get("has_policy", False)
    policy_source = report.get("policy_source", "")
    company_name = report.get("company_name", "")
    
    if has_policy:
        print(f"\n📋 依据：{policy_source}")
    else:
        print(f"\n📋 未提供财务制度 — 仅执行结构化检查，阈值检查跳过")
    
    if company_name:
        print(f"🏢 抬头核对标准：{company_name}")
    else:
        print(f"🏢 未提供公司全称 — 抬头核对跳过")
    
    serial = report["serial_invoices"]
    validity = report.get("invoice_validity", [])
    dining = report["dining_issues"]
    dining_skipped = any(d.get("level") == "skip" for d in dining)
    errors = [d for d in dining if d.get("level") == "error"]
    warns = [d for d in dining if d.get("level") == "warn"]
    acc_gaps = report["accommodation_gaps"]
    acc_price = report.get("accommodation_price", [])
    acc_price_skipped = acc_price and isinstance(acc_price[0], dict) and acc_price[0].get("level") == "skip"
    acc_price_errors = [a for a in acc_price if a.get("level") == "error"]
    trans_gaps = report["transport_gaps"]
    large = report["large_amounts"]
    large_skipped = large and isinstance(large[0], dict) and large[0].get("level") == "skip"
    
    # 有效性检查统计
    validity_errors = [v for v in validity if v.get("level") == "error"]
    validity_warns = [v for v in validity if v.get("level") == "warn"]
    non_invoices = [v for v in validity if v.get("level") == "non_invoice"]
    header_issues = [v for v in validity if v.get("check") == "header"]
    seal_issues = [v for v in validity if v.get("check") == "seal"]
    dup_issues = [v for v in validity if v.get("check") == "duplicate"]
    
    serial_status = f"🔴 {len(serial)} 项预警" if serial else "✅ 正常"
    
    if validity_errors:
        validity_status = f"🔴 {len(validity_errors)} 项无效"
    elif validity_warns or non_invoices:
        validity_status = f"⚠️ {len(validity_warns)}注意 + {len(non_invoices)}非发票"
    else:
        validity_status = "✅ 全部有效"
    
    header_status = "⏭️ 未提供公司名称" if not company_name else (
        f"🔴 {len(header_issues)} 项不符" if header_issues else "✅ 全部正确"
    )
    
    if dining_skipped:
        dining_status = "⏭️ 无制度跳过"
    elif errors:
        dining_status = f"🔴 {len(errors)} 项超标"
    elif warns:
        dining_status = f"🟡 {len(warns)} 项注意"
    else:
        dining_status = "✅ 正常"
    
    acc_status = f"⚠️ {len(acc_gaps)} 天缺失" if acc_gaps else "✅ 完整"
    if acc_price_skipped:
        acc_price_status = "⏭️ 无制度跳过"
    elif acc_price_errors:
        acc_price_status = f"🔴 {len(acc_price_errors)} 项超标"
    else:
        acc_price_status = "✅ 正常"
    trans_status = f"⚠️ {len(trans_gaps)} 处断链" if trans_gaps else "✅ 无断链"
    
    if large_skipped:
        large_status = "⏭️ 无制度跳过"
    elif large and not large_skipped:
        large_status = f"ℹ️ {len(large)} 张大额"
    else:
        large_status = "✅ 正常"
    
    print(f"\n| 检查项 | 类型 | 状态 | 发现 |")
    print(f"|--------|------|------|------|")
    print(f"| 连号发票 | 结构化 | {serial_status} | {len(serial)} 处 |")
    print(f"| 发票有效性 | 有效性 | {validity_status} | 🔴{len(validity_errors)} ⚠️{len(validity_warns)} 📄{len(non_invoices)} |")
    print(f"| 抬头核对 | 有效性 | {header_status} | {len(header_issues)} 项 |")
    print(f"| 餐饮人均 | 阈值 | {dining_status} | {'跳过' if dining_skipped else f'🟡{len(warns)} 🔴{len(errors)}'} |")
    print(f"| 住宿缺失 | 结构化 | {acc_status} | {len(acc_gaps)} 天 |")
    print(f"| 住宿单价 | 阈值 | {acc_price_status} | {'跳过' if acc_price_skipped else f'{len(acc_price_errors)} 张超标'} |")
    print(f"| 交通断链 | 结构化 | {trans_status} | {len(trans_gaps)} 处 |")
    companion_missing = report.get("companion_missing", [])
    companion_status = "✅" if not companion_missing else f"⚠️ {len(companion_missing)} 条"
    print(f"| 同行人缺失 | 数据关联 | {companion_status} | {'全部已标注' if not companion_missing else f'{len(companion_missing)} 条缺失'} |")
    print(f"| 大额单笔 | 阈值 | {large_status} | {'跳过' if large_skipped else f'{len(large)} 张'} |")


def print_anomaly_details(report):
    """打印详细问题（仅异常时输出，减少噪音）"""
    has_policy = report.get("has_policy", False)
    
    # 发票有效性
    validity = report.get("invoice_validity", [])
    validity_errors = [v for v in validity if v.get("level") == "error"]
    validity_warns = [v for v in validity if v.get("level") == "warn"]
    non_invoices = [v for v in validity if v.get("level") == "non_invoice"]
    
    if validity_errors:
        print(f"\n{RED} 发票无效（{len(validity_errors)} 项）{RESET}")
        for v in validity_errors:
            inv = v.get("invoice", {})
            date = inv.get("date", "?") if isinstance(inv, dict) else "?"
            desc = inv.get("description", "?") if isinstance(inv, dict) else "?"
            amount = inv.get("amount", 0) if isinstance(inv, dict) else 0
            print(f"  {date} | {desc} — {v['msg']}")
    
    if validity_warns:
        print(f"\n{YELLOW} 发票注意（{len(validity_warns)} 项）{RESET}")
        for v in validity_warns:
            inv = v.get("invoice", {})
            date = inv.get("date", "?") if isinstance(inv, dict) else "?"
            print(f"  {date} | {v['msg']}")
    
    if non_invoices:
        print(f"\n{DOC} 非发票凭证（{len(non_invoices)} 项）{RESET}")
        for v in non_invoices:
            inv = v.get("invoice", {})
            date = inv.get("date", "?") if isinstance(inv, dict) else "?"
            desc = inv.get("description", "?") if isinstance(inv, dict) else "?"
            amount = inv.get("amount", 0) if isinstance(inv, dict) else 0
            print(f"  {date} | {desc} — ¥{amount:.2f} — {v['msg']}")
    
    # 连号发票
    serial = report["serial_invoices"]
    if serial:
        print(f"\n{RED} 连号发票预警（{len(serial)} 处）{RESET}")
        for item in serial:
            print(f"  供应商：{item['vendor']} — 发现 {item['count']} 张连号：{', '.join(item['ids'])}")
    
    # 餐饮
    dining = report["dining_issues"]
    dining_skipped = any(d.get("level") == "skip" for d in dining)
    
    if dining_skipped:
        print(f"\n{SKIP} 餐饮人均检查：未提供财务制度，跳过{RESET}")
        print(f"  如需检查，请提供贵司餐饮标准（工作餐上限、接待餐上限）")
    else:
        errors = [d for d in dining if d.get("level") == "error"]
        warns = [d for d in dining if d.get("level") == "warn"]
        
        if errors:
            print(f"\n{RED} 餐饮超标（{len(errors)} 项）{RESET}")
            for d in errors:
                inv = d["invoice"]
                source = d.get("source", "")
                source_str = f"（{source}）" if source else ""
                print(f"  {inv['date']} | {inv['description']} — {d['msg']}{source_str}")
        if warns:
            print(f"\n{YELLOW} 餐饮注意（{len(warns)} 项）{RESET}")
            for d in warns:
                inv = d.get("invoice")
                if inv:
                    print(f"  {inv['date']} | {inv['description']} — {d['msg']}")
                else:
                    print(f"  {d['msg']}")
    
    # 住宿缺失
    acc_gaps = report["accommodation_gaps"]
    if acc_gaps:
        print(f"\n{WARN} 住宿缺失（{len(acc_gaps)} 天）{RESET}")
        for gap in acc_gaps:
            print(f"  {gap['msg']}")
    
    # 住宿单价超标
    acc_price = report.get("accommodation_price", [])
    acc_price_errors = [a for a in acc_price if a.get("level") == "error"]
    if acc_price_errors:
        print(f"\n{RED} 住宿超标（{len(acc_price_errors)} 张）{RESET}")
        for a in acc_price_errors:
            inv = a.get("invoice", {})
            date = inv.get("date", "?") if isinstance(inv, dict) else "?"
            source = a.get("source", "")
            source_str = f"（{source}）" if source else ""
            print(f"  {date} | {a['msg']}{source_str}")

    # 交通断链
    trans_gaps = report["transport_gaps"]
    if trans_gaps:
        print(f"\n{WARN} 交通断链（{len(trans_gaps)} 处）{RESET}")
        for gap in trans_gaps:
            print(f"  {gap['msg']}")
    
    # 日期有效性
    date_issues = report.get("date_validity", [])
    if date_issues:
        print(f"\n{WARN} 日期异常（{len(date_issues)} 项）{RESET}")
        for issue in date_issues:
            print(f"  {issue['msg']}")

    # 同行人缺失
    companion_missing = report.get("companion_missing", [])
    if companion_missing:
        print(f"\n{WARN} 同行人缺失（{len(companion_missing)} 条）{RESET}")
        for item in companion_missing:
            inv = item.get("invoice", {})
            date = inv.get("date", "?") if isinstance(inv, dict) else "?"
            print(f"  {date} | {item['msg']}")


def print_info_items(report):
    """打印信息性提示"""
    large = report["large_amounts"]
    
    if large and isinstance(large[0], dict) and large[0].get("level") == "skip":
        print(f"\n{SKIP} 大额单笔检查：未提供财务制度，跳过{RESET}")
        print(f"  如需检查，请提供贵司大额标准（单笔超过多少需附说明）")
    elif large:
        print(f"\n{INFO} 大额发票提醒（{len(large)} 张）{RESET}")
        for inv in large:
            source = inv.get("_source", "")
            source_str = f"（{source}）" if source else ""
            print(f"  {inv['date']} | {inv['description']} — ¥{inv['amount']:.2f}{source_str}")


def print_report(report):
    """主报告输出：摘要表 + 详细问题 + 信息提示"""
    
    # 第一部分：摘要表（始终输出）
    print_summary_table(report)
    
    # 第二部分：详细问题（仅异常时输出）
    has_anomalies = any([
        report["serial_invoices"],
        [v for v in report.get("invoice_validity", []) if v.get("level") in ("error", "warn", "non_invoice")],
        [d for d in report["dining_issues"] if d.get("level") in ("error", "warn")],
        report["accommodation_gaps"],
        [a for a in report.get("accommodation_price", []) if a.get("level") == "error"],
        report["transport_gaps"],
        report.get("date_validity", [])
    ])
    
    if has_anomalies:
        print("\n" + "-"*60)
        print("📋 详细问题")
        print("-"*60)
        print_anomaly_details(report)
    
    # 跳过项提示
    has_skips = any([
        any(d.get("level") == "skip" for d in report["dining_issues"]),
        report["large_amounts"] and isinstance(report["large_amounts"][0], dict) and report["large_amounts"][0].get("level") == "skip"
    ])
    
    if has_skips:
        print("\n" + "-"*60)
        print("⏭️ 跳过的检查项")
        print("-" * 60)
        if not has_anomalies:
            print_anomaly_details(report)
    
    # 第三部分：信息性提示
    print_info_items(report)
    
    # 汇总
    serial = report["serial_invoices"]
    validity_errors = [v for v in report.get("invoice_validity", []) if v.get("level") == "error"]
    errors = [d for d in report["dining_issues"] if d.get("level") == "error"]
    acc_gaps = report["accommodation_gaps"]
    acc_price_errors = [a for a in report.get("accommodation_price", []) if a.get("level") == "error"]
    trans_gaps = report["transport_gaps"]
    date_issues = report.get("date_validity", [])
    
    total_issues = len([x for x in [serial, validity_errors, errors, acc_gaps, acc_price_errors, trans_gaps, date_issues] if x])
    print("\n" + "-"*60)
    if total_issues == 0:
        if report.get("has_policy"):
            print(f"{GREEN} 合规审查通过，无重大问题{RESET}")
        else:
            print(f"{GREEN} 结构化检查通过，无重大问题{RESET}")
            print(f"  💡 如需更全面的合规检查，请提供贵司财务制度")
    else:
        print(f"{YELLOW} 发现 {total_issues} 类需处理问题，请逐一核实{RESET}")
    
    # 企微通知提示
    if has_severe_issues(report):
        print(f"\n{INFO} 检测到🔴严重问题，建议开启企微通知（如已连接企业微信，向导将自动推送）{RESET}")
    
    print("="*60 + "\n")


def main():
    parser = argparse.ArgumentParser(description="出差报销合规审查工具")
    parser.add_argument("--input", "-i", help="发票数据 JSON 文件路径")
    parser.add_argument("--output", "-o", help="输出 JSON 报告文件路径")
    parser.add_argument("--policy", "-p", default="", help="财务制度 JSON 文件路径（阈值检查必需）")
    parser.add_argument("--company-name", default="", help="公司全称（用于抬头核对）")
    parser.add_argument("--company-tax-id", default="", help="公司税号（用于增值税发票税号核对）")
    parser.add_argument("--check", default="all",
                        choices=["all", "serial-invoice", "validity", "dining", "accommodation", "accommodation-price", "transport", "large", "date"],
                        help="指定检查项（默认 all）")
    parser.add_argument("--resident-city", default="", help="用户常驻城市（用于住宿缺失判断）")
    parser.add_argument("--trip-start", default="", help="出差起始日期（YYYY-MM-DD）")
    parser.add_argument("--trip-end", default="", help="出差结束日期（YYYY-MM-DD）")
    parser.add_argument("--wecom", action="store_true", help="输出企微通知格式消息")
    
    args = parser.parse_args()
    
    if not args.input:
        try:
            data = json.load(sys.stdin)
        except json.JSONDecodeError:
            print("错误：请提供有效的 JSON 数据（通过 --input 或 stdin）")
            sys.exit(1)
    else:
        with open(args.input, "r", encoding="utf-8") as f:
            data = json.load(f)
    
    if isinstance(data, dict) and "invoices" in data:
        invoices = data["invoices"]
    else:
        invoices = data
    
    # 加载财务制度
    policy = load_policy(args.policy) if args.policy else None
    
    report = run_all_checks(invoices, args, policy=policy)
    print_report(report)
    
    # 输出 JSON 报告
    json_output = args.output or (args.input.replace(".json", "_compliance_report.json") if args.input else None)
    if json_output:
        clean_report = {k: v for k, v in report.items()}
        with open(json_output, "w", encoding="utf-8") as f:
            json.dump(clean_report, f, ensure_ascii=False, indent=2, default=str)
        print(f"JSON 报告已保存至：{json_output}")
    
    # 企微通知消息
    if args.wecom or has_severe_issues(report):
        wecom_msg = generate_wecom_message(report)
        if wecom_msg:
            wecom_file = (json_output or "compliance_report").replace(".json", "_wecom.txt")
            with open(wecom_file, "w", encoding="utf-8") as f:
                f.write(wecom_msg)
            print(f"企微通知消息已保存至：{wecom_file}")


if __name__ == "__main__":
    main()
