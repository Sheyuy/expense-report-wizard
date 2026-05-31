#!/usr/bin/env python3
"""
行程重建脚本 - 出差报销整理向导
从结构化发票数据自动重建出差行程日志（兼作出差报告初稿）
支持融合腾讯会议日程数据，补全空白天

用法：
  python rebuild_itinerary.py --input invoices.json
  python rebuild_itinerary.py --input invoices.json --name 张三 --purpose 客户拜访
  python rebuild_itinerary.py --input invoices.json --output itinerary.md
  python rebuild_itinerary.py --input invoices.json --meetings meetings.json

输入 JSON 格式同 compliance_check.py

meetings.json 格式（可选，由 tmeet-skill 查询获得）：
[
  {
    "date": "2026-05-11",
    "start_time": "09:30",
    "end_time": "11:00",
    "subject": "项目周会",
    "attendees": ["张三", "李四"],
    "location": "3楼会议室"
  },
  ...
]
"""

import json
import argparse
import sys
from datetime import datetime, timedelta
from collections import defaultdict


CATEGORY_ICONS = {
    "交通": "🚂",
    "住宿": "🏨",
    "餐饮": "🍽️",
    "其他": "📦"
}

WEEKDAY_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def get_weekday_zh(date_str):
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return WEEKDAY_ZH[dt.weekday()]


def infer_cities(invoices):
    """从发票信息推断涉及城市"""
    cities = set()
    for inv in invoices:
        city = inv.get("city", "").strip()
        if city:
            cities.add(city)
        # 从交通描述中提取城市
        if inv["category"] == "交通":
            desc = inv.get("description", "")
            for sep in ["→", "->", "—", "至", "到"]:
                if sep in desc:
                    parts = desc.split(sep)
                    for part in parts:
                        part = part.strip()
                        if len(part) >= 2:
                            # 取最后2-4个汉字
                            for suffix in ["市", "区", "县"]:
                                if suffix in part:
                                    idx = part.rfind(suffix)
                                    city_candidate = part[max(0, idx-3):idx+1]
                                    if city_candidate:
                                        cities.add(city_candidate)
    return cities


def group_by_date(invoices):
    """按日期分组发票"""
    date_groups = defaultdict(list)
    for inv in invoices:
        date_groups[inv["date"]].append(inv)
    return dict(sorted(date_groups.items()))


def format_amount(amount):
    return f"¥{amount:.2f}"


def load_meetings(meetings_file):
    """加载会议日程数据（由 tmeet-skill 查询获得）"""
    if not meetings_file:
        return {}
    
    try:
        with open(meetings_file, "r", encoding="utf-8") as f:
            meetings = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    
    # 按日期分组
    date_meetings = defaultdict(list)
    for m in meetings:
        date = m.get("date", "")
        if date:
            date_meetings[date].append(m)
    
    # 每天内按时间排序
    for date in date_meetings:
        date_meetings[date].sort(key=lambda x: x.get("start_time", ""))
    
    return dict(date_meetings)


def format_meeting_entry(meeting):
    """格式化单条会议记录为行程条目"""
    subject = meeting.get("subject", "未命名会议")
    time_range = ""
    if meeting.get("start_time") and meeting.get("end_time"):
        time_range = f"{meeting['start_time']}-{meeting['end_time']} "
    
    location = meeting.get("location", "")
    loc_str = f"（{location}）" if location else ""
    
    return f"- 🎯 {time_range}{subject}（📎 腾讯会议日程）{loc_str}"


def build_day_section(date, day_invoices, day_meetings=None):
    """构建单天行程（融合发票+会议日程）"""
    weekday = get_weekday_zh(date)
    lines = [f"\n### {date}（{weekday}）"]
    
    # 按类别排序：交通 > 住宿 > 餐饮 > 其他
    category_order = {"交通": 0, "住宿": 1, "餐饮": 2, "其他": 3}
    sorted_invs = sorted(day_invoices, key=lambda x: category_order.get(x["category"], 9))
    
    total = sum(inv["amount"] for inv in day_invoices)
    
    # 先插入会议日程（如果有）
    if day_meetings:
        for m in day_meetings:
            lines.append(format_meeting_entry(m))
    
    # 再插入发票信息
    for inv in sorted_invs:
        icon = CATEGORY_ICONS.get(inv["category"], "📄")
        amount_str = format_amount(inv["amount"])
        desc = inv.get("description", "")
        vendor = inv.get("vendor", "")
        headcount = inv.get("headcount")

        parts = [f"- {icon} **{inv['category']}**：{desc}"]
        if vendor and vendor not in desc:
            parts[0] += f"（{vendor}）"
        parts[0] += f" — {amount_str}"

        # 人数/同行人/同住人标注
        companions = inv.get("companions", [])
        roommates = inv.get("roommates", [])
        if inv["category"] == "交通" and companions:
            parts[0] += f"，**同行人：{', '.join(companions)}**"
        if inv["category"] == "住宿" and roommates:
            parts[0] += f"，**同住人：{', '.join(roommates)}**"
        if headcount and inv["category"] == "餐饮":
            per_capita = inv["amount"] / headcount
            parts[0] += f"（{headcount}人，人均¥{per_capita:.0f}）"

        lines.append(parts[0])
    
    lines.append(f"  > 当日小计：{format_amount(total)}")
    return lines


def rebuild_itinerary(invoices, name="", purpose="", extra_notes="", meetings=None):
    """主重建函数，返回 Markdown 字符串"""
    if not invoices:
        return "暂无发票数据，无法重建行程。"
    
    dates = sorted(set(inv["date"] for inv in invoices))
    start_date = dates[0]
    end_date = dates[-1]
    trip_days = (datetime.strptime(end_date, "%Y-%m-%d") -
                 datetime.strptime(start_date, "%Y-%m-%d")).days + 1
    
    cities = infer_cities(invoices)
    cities_str = "、".join(sorted(cities)) if cities else "（待补充）"
    
    total_amount = sum(inv["amount"] for inv in invoices)
    
    # 分类小计
    category_totals = defaultdict(float)
    for inv in invoices:
        category_totals[inv["category"]] += inv["amount"]
    
    date_groups = group_by_date(invoices)
    
    # 检测无发票日期（行程中间的空白日）
    all_dates = set()
    start_dt = datetime.strptime(start_date, "%Y-%m-%d")
    end_dt = datetime.strptime(end_date, "%Y-%m-%d")
    current = start_dt
    while current <= end_dt:
        all_dates.add(current.strftime("%Y-%m-%d"))
        current += timedelta(days=1)
    missing_dates = sorted(all_dates - set(date_groups.keys()))
    
    # 会议日程数据
    meetings = meetings or {}
    has_meetings = len(meetings) > 0
    
    # 开始构建 Markdown
    lines = []
    
    # 封面信息
    lines.append("# 出差行程日志 & 报销说明")
    lines.append("")
    lines.append("| 项目 | 内容 |")
    lines.append("|------|------|")
    lines.append(f"| 出差人员 | {name or '（填写姓名）'} |")
    lines.append(f"| 出差事由 | {purpose or '（填写出差目的）'} |")
    lines.append(f"| 出差时间 | {start_date} 至 {end_date}（共 {trip_days} 天） |")
    lines.append(f"| 涉及城市 | {cities_str} |")
    lines.append(f"| 报销总额 | **{format_amount(total_amount)}** |")
    if has_meetings:
        total_meetings = sum(len(v) for v in meetings.values())
        lines.append(f"| 会议日程 | 已同步 {total_meetings} 场腾讯会议 |")
    lines.append("")
    
    # 费用汇总
    lines.append("## 费用汇总")
    lines.append("")
    lines.append("| 类别 | 金额 | 占比 |")
    lines.append("|------|------|------|")
    for cat in ["交通", "住宿", "餐饮", "其他"]:
        if cat in category_totals:
            amt = category_totals[cat]
            pct = amt / total_amount * 100 if total_amount else 0
            icon = CATEGORY_ICONS.get(cat, "📄")
            lines.append(f"| {icon} {cat} | {format_amount(amt)} | {pct:.1f}% |")
    lines.append(f"| **合计** | **{format_amount(total_amount)}** | 100% |")
    lines.append("")
    
    # 逐日行程
    lines.append("## 逐日行程记录")
    
    for date in sorted(all_dates):
        day_meetings = meetings.get(date, [])
        if date in date_groups:
            day_lines = build_day_section(date, date_groups[date], day_meetings)
            lines.extend(day_lines)
        elif day_meetings:
            # 无发票但有会议日程的空白天
            weekday = get_weekday_zh(date)
            lines.append(f"\n### {date}（{weekday}）")
            for m in day_meetings:
                lines.append(format_meeting_entry(m))
            lines.append("- ⚠️ 本日无发票记录（仅有会议日程），请补充其他活动")
        else:
            weekday = get_weekday_zh(date)
            lines.append(f"\n### {date}（{weekday}）")
            lines.append("- ⚠️ 本日暂无发票记录，请补充或说明")
    
    # 行程小结
    lines.append("")
    lines.append("## 行程小结")
    lines.append("")
    
    # 自动生成要点
    transport_invs = [inv for inv in invoices if inv["category"] == "交通"]
    if transport_invs:
        routes = [inv.get("description", "") for inv in transport_invs if "→" in inv.get("description", "") or "至" in inv.get("description", "")]
        if routes:
            lines.append(f"- **主要行程**：{' → '.join(routes[:3])}{'...' if len(routes) > 3 else ''}")
    
    lines.append(f"- **出差总天数**：{trip_days} 天")
    lines.append(f"- **涉及城市**：{cities_str}")
    lines.append(f"- **总报销金额**：{format_amount(total_amount)}")
    
    if has_meetings:
        total_meetings = sum(len(v) for v in meetings.values())
        lines.append(f"- **会议日程**：已同步 {total_meetings} 场腾讯会议")
    
    if extra_notes:
        lines.append(f"- **补充说明**：{extra_notes}")
    
    # 工作成果（占位）
    lines.append("")
    lines.append("## 工作成果与收获（请补充）")
    lines.append("")
    lines.append("1. （请填写本次出差的主要工作成果）")
    lines.append("2. （客户/合作方沟通情况）")
    lines.append("3. （后续跟进事项）")
    lines.append("")
    
    if missing_dates:
        # 过滤有会议的日期
        meeting_covered = [d for d in missing_dates if d in meetings and meetings[d]]
        still_missing = [d for d in missing_dates if d not in meeting_covered]
        
        if still_missing:
            lines.append("---")
            lines.append(f"> ⚠️ 以下日期无发票记录，请核实：{', '.join(still_missing)}")
        if meeting_covered:
            lines.append(f"> 📎 以下日期已通过腾讯会议日程补全：{', '.join(meeting_covered)}")
    
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="从发票数据重建出差行程日志")
    parser.add_argument("--input", "-i", help="发票数据 JSON 文件路径")
    parser.add_argument("--output", "-o", help="输出 Markdown 文件路径（不指定则打印到控制台）")
    parser.add_argument("--name", default="", help="出差人员姓名")
    parser.add_argument("--purpose", default="", help="出差事由")
    parser.add_argument("--notes", default="", help="补充说明")
    parser.add_argument("--meetings", "-m", default="", help="会议日程 JSON 文件路径（由 tmeet-skill 生成）")
    
    args = parser.parse_args()
    
    if not args.input:
        try:
            data = json.load(sys.stdin)
        except json.JSONDecodeError:
            print("错误：请提供有效的 JSON 数据")
            sys.exit(1)
    else:
        with open(args.input, "r", encoding="utf-8") as f:
            data = json.load(f)
    
    invoices = data.get("invoices", data) if isinstance(data, dict) else data
    
    # 加载会议日程
    meetings = load_meetings(args.meetings) if args.meetings else {}
    
    result = rebuild_itinerary(invoices, name=args.name, purpose=args.purpose, 
                                extra_notes=args.notes, meetings=meetings)
    
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(result)
        print(f"行程日志已保存至：{args.output}")
    else:
        print(result)


if __name__ == "__main__":
    main()
