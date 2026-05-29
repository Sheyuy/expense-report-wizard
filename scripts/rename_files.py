#!/usr/bin/env python3
"""
发票文件重命名脚本 - 出差报销整理向导
将发票文件从原始名称（如 IMG_20260510.jpg）重命名为规范命名

命名规则选项：
  A: 日期_类别_用途_金额.ext      → 2026-05-10_交通_北京→上海高铁_553.50.jpg
  B: 序号_日期_类别.ext           → 01_2026-05-10_交通.jpg
  C: 类别_日期_序号.ext           → 交通_2026-05-10_01.jpg
  D: 日期_发票类型_金额.ext       → 2026-05-10_增值税电子发票_553.50.jpg

用法：
  python rename_files.py --mapping mapping.json --rule A --preview
  python rename_files.py --mapping mapping.json --rule A --execute
  python rename_files.py --mapping mapping.json --rule B --output-dir ~/Downloads/出差发票_重命名

mapping.json 格式：
[
  {
    "original_path": "/Users/User/Downloads/出差发票/IMG_001.jpg",
    "date": "2026-05-10",
    "category": "交通",
    "description": "北京→上海高铁G2",
    "amount": 553.50,
    "invoice_type": "增值税电子发票",
    "invoice_id": "E123456789"
  },
  ...
]

安全设计：
  - 默认只预览不执行（--preview）
  - 执行前必须用 --execute 参数
  - 不删除原文件，原文件保留或移到备份目录
  - macOS 使用 osascript 移到废纸篓（如需删除原文件）
"""

import json
import argparse
import os
import sys
import re
from datetime import datetime


# ── 命名规则 ──────────────────────────────────────────────────

def sanitize_filename(name, max_len=40):
    """清理文件名中的非法字符，截断过长名称"""
    # 替换文件系统不允许的字符
    illegal_chars = r'[<>:"/\\|?*\x00-\x1f]'
    name = re.sub(illegal_chars, '_', name)
    # 替换连续下划线
    name = re.sub(r'_+', '_', name)
    # 去首尾空格和下划线
    name = name.strip('_ ')
    # 截断过长名称
    if len(name) > max_len:
        name = name[:max_len].rstrip('_ ')
    return name


def generate_new_name(item, rule, index, total):
    """
    根据命名规则生成新文件名
    rule: A/B/C/D
    """
    ext = os.path.splitext(item.get("original_path", ""))[1] or ".jpg"
    date = item.get("date", "未知日期")
    category = item.get("category", "其他")
    desc = item.get("description", "")
    amount = item.get("amount", 0)
    invoice_type = item.get("invoice_type", "")
    invoice_id = item.get("invoice_id", "")
    
    # 格式化金额
    amount_str = f"{amount:.2f}" if amount else "0.00"
    
    # 序号
    seq = str(index).zfill(len(str(total)))
    
    if rule == "A":
        # 日期_类别_用途_金额.ext
        desc_clean = sanitize_filename(desc, 30) if desc else "无说明"
        new_name = f"{date}_{category}_{desc_clean}_{amount_str}{ext}"
    elif rule == "B":
        # 序号_日期_类别.ext
        new_name = f"{seq}_{date}_{category}{ext}"
    elif rule == "C":
        # 类别_日期_序号.ext
        new_name = f"{category}_{date}_{seq}{ext}"
    elif rule == "D":
        # 日期_发票类型_金额.ext
        type_clean = sanitize_filename(invoice_type, 20) if invoice_type else "未知类型"
        new_name = f"{date}_{type_clean}_{amount_str}{ext}"
    else:
        new_name = f"{seq}_{date}_{category}{ext}"
    
    return sanitize_filename(new_name, 80)


def preview_renames(mapping, rule):
    """预览重命名结果，返回 (新名称列表, 冲突列表)"""
    renames = []
    new_names = {}  # 用于检测冲突
    conflicts = []
    
    for i, item in enumerate(mapping, 1):
        original = item.get("original_path", "")
        original_name = os.path.basename(original) if original else f"项目{i}"
        new_name = generate_new_name(item, rule, i, len(mapping))
        
        # 检测新文件名冲突
        if new_name in new_names:
            # 添加序号避免冲突
            base, ext = os.path.splitext(new_name)
            counter = 2
            while f"{base}_{counter}{ext}" in new_names:
                counter += 1
            new_name = f"{base}_{counter}{ext}"
            conflicts.append((original_name, new_name))
        
        new_names[new_name] = True
        renames.append({
            "index": i,
            "original_path": original,
            "original_name": original_name,
            "new_name": new_name,
            "date": item.get("date", ""),
            "category": item.get("category", ""),
            "amount": item.get("amount", 0),
        })
    
    return renames, conflicts


def execute_renames(renames, output_dir=None, keep_original=True):
    """执行重命名操作"""
    import shutil
    
    results = {"success": [], "failed": []}
    
    for r in renames:
        original_path = r["original_path"]
        if not original_path or not os.path.exists(original_path):
            results["failed"].append({
                "original": r["original_name"],
                "reason": "原文件不存在"
            })
            continue
        
        if output_dir:
            # 复制到新目录
            os.makedirs(output_dir, exist_ok=True)
            new_path = os.path.join(output_dir, r["new_name"])
            try:
                shutil.copy2(original_path, new_path)
                results["success"].append({
                    "original": r["original_name"],
                    "new": r["new_name"],
                    "action": "复制到 " + output_dir
                })
            except (OSError, shutil.Error) as e:
                results["failed"].append({
                    "original": r["original_name"],
                    "reason": str(e)
                })
        else:
            # 在原目录重命名
            dir_path = os.path.dirname(original_path)
            new_path = os.path.join(dir_path, r["new_name"])
            try:
                os.rename(original_path, new_path)
                results["success"].append({
                    "original": r["original_name"],
                    "new": r["new_name"],
                    "action": "重命名（原目录）"
                })
            except OSError as e:
                results["failed"].append({
                    "original": r["original_name"],
                    "reason": str(e)
                })
    
    return results


def main():
    parser = argparse.ArgumentParser(description="发票文件规范化重命名工具")
    parser.add_argument("--mapping", "-m", required=True, help="文件映射 JSON 路径")
    parser.add_argument("--rule", "-r", default="A", choices=["A", "B", "C", "D"],
                        help="命名规则：A=日期_类别_用途_金额 B=序号_日期_类别 C=类别_日期_序号 D=日期_发票类型_金额")
    parser.add_argument("--preview", "-p", action="store_true", help="仅预览，不执行（默认）")
    parser.add_argument("--execute", "-e", action="store_true", help="执行重命名")
    parser.add_argument("--output-dir", "-o", default="", help="输出目录（不指定则在原目录重命名）")
    parser.add_argument("--keep-original", action="store_true", default=True, help="保留原文件（默认）")
    
    args = parser.parse_args()
    
    # 加载映射
    try:
        with open(args.mapping, "r", encoding="utf-8") as f:
            mapping = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        print(f"❌ 映射文件加载失败：{e}")
        sys.exit(1)
    
    if not isinstance(mapping, list) or not mapping:
        print("❌ 映射文件格式不正确，需要非空数组")
        sys.exit(1)
    
    # 规则说明
    rule_desc = {
        "A": "日期_类别_用途_金额（如 2026-05-10_交通_北京→上海高铁_553.50.jpg）",
        "B": "序号_日期_类别（如 01_2026-05-10_交通.jpg）",
        "C": "类别_日期_序号（如 交通_2026-05-10_01.jpg）",
        "D": "日期_发票类型_金额（如 2026-05-10_增值税电子发票_553.50.jpg）",
    }
    
    print(f"\n📋 命名规则：{args.rule} — {rule_desc[args.rule]}")
    print(f"📁 文件数量：{len(mapping)} 个\n")
    
    # 预览
    renames, conflicts = preview_renames(mapping, args.rule)
    
    print("预览重命名结果：")
    print("-" * 70)
    print(f"{'序号':>4}  {'原文件名':<35} →  {'新文件名':<35}")
    print("-" * 70)
    for r in renames:
        orig = r["original_name"][:33] + ".." if len(r["original_name"]) > 35 else r["original_name"]
        new = r["new_name"][:33] + ".." if len(r["new_name"]) > 35 else r["new_name"]
        print(f"{r['index']:>4}  {orig:<35} →  {new:<35}")
    
    if conflicts:
        print(f"\n⚠️ 检测到 {len(conflicts)} 个文件名冲突，已自动添加序号避免覆盖")
    
    print("-" * 70)
    print(f"共 {len(renames)} 个文件待处理")
    
    # 执行或仅预览
    if args.execute:
        output_dir = args.output_dir or None
        if output_dir:
            print(f"\n📂 目标目录：{output_dir}")
            print(f"   模式：复制（原文件保留）")
        else:
            print(f"\n📂 模式：原目录重命名")
        
        results = execute_renames(renames, output_dir=output_dir, keep_original=args.keep_original)
        
        print(f"\n✅ 成功：{len(results['success'])} 个")
        for s in results["success"]:
            print(f"   {s['original']} → {s['new']}")
        
        if results["failed"]:
            print(f"\n❌ 失败：{len(results['failed'])} 个")
            for f in results["failed"]:
                print(f"   {f['original']} — {f['reason']}")
    else:
        print(f"\n💡 这是预览模式。确认无误后加上 --execute 参数执行重命名。")
        print(f"   示例：python rename_files.py --mapping {args.mapping} --rule {args.rule} --execute")
        if args.output_dir:
            print(f"   输出到：{args.output_dir}")


if __name__ == "__main__":
    main()
