# 生态集成说明（可选增强）

本文档说明 expense-report-wizard 可接入的各项增强服务的集成方式、调用时机、参数规范和降级策略。

> **前提：这些集成全部是可选增强。** 向导的核心能力（发票识别、分类整理、行程重建、报销单生成、合规审查）都由内置 AI 视觉与本地逻辑完成，不装任何连接器也能完整跑完全流程。以下服务在已接入时自动启用，未接入时自动降级，不影响主流程。

---

## 0. 三层 OCR 智能调度

**设计哲学**：先用最轻量的方式，搞不定再升级——能用 Layer 1 就不用 Layer 2，能用 Layer 2 就不用 Layer 3。

### 调度规则

| 条件 | 使用层级 | 调用方式 | 优势 |
|------|---------|---------|------|
| 1-3 张清晰图片 | Layer 1 (AI 视觉) | 内置多模态 | 零延迟，零成本 |
| 4-9 张图片 | Layer 2 (批量 OCR，可选) | `mcp__tencent-docs__ocr.toexcel` | 批量高效 |
| >9 张图片 | Layer 2 分批 + Layer 1 兜底 | 分批调用 `ocr.toexcel` | 自动分批 |
| 增值税专用发票 | Layer 3 (专票 OCR，可选) | `tencentcloud-ocr-vatinvoice` 官方 Skill | 专业精准 |
| AI 视觉结果模糊 | 升级到 Layer 2/3 | 按需切换 | 提高准确率 |
| 用户要求高精度 | Layer 3 | 主动选择 | 满足需求 |

### 调度流程伪代码

```
if image_count <= 3 and image_quality == "clear":
    use Layer 1 (AI Vision)
elif image_count <= 9 and tencent_docs_connector_available:
    use Layer 2 (mcp__tencent-docs__ocr.toexcel)
elif image_count > 9 and tencent_docs_connector_available:
    batch_process(Layer 2, batch_size=9)
elif invoice_type == "增值税专用发票" and vat_invoice_skill_available:
    use Layer 3 (tencentcloud-ocr-vatinvoice)
else:
    use Layer 1 (AI Vision) as fallback
```

---

## 1. 批量 OCR 识别（Layer 2，可选增强）

可对接腾讯文档等提供批量 OCR 的服务。

### 集成点
Step 2 — 用户上传发票图片时，AI 视觉识别不足且该服务已接入时自动升级

### 使用的 MCP 工具

| 工具 | 用途 | 单次上限 |
|------|------|---------|
| `mcp__tencent-docs__ocr.extract` | 单张/少量图片精准识别 | 1张/次 |
| `mcp__tencent-docs__ocr.toexcel` | 批量识别并生成在线表格 | 1-9张/次 |

### 调用流程

#### 单张发票识别
```
1. 用户上传一张发票图片
2. 获取图片 base64 或 URL
3. 调用 mcp__tencent-docs__ocr.extract：
   - image_base64: "<图片base64数据>"
   - extract_type: "accurate"（增值税发票推荐 accurate）
4. 解析返回文本，由 AI 映射为标准字段：
   - 发票号码、开票日期、金额、项目名称、销售方、税额
5. 展示识别结果，让用户确认或修正
```

#### 批量识别（2-9张）
```
1. 用户上传多张发票图片
2. 按 9 张一组分批
3. 调用 mcp__tencent-docs__ocr.toexcel：
   - images: [{image_base64: "..."}, ...]
   - title: "发票识别-批次N"
4. 从生成的在线表格中读取识别结果
5. 批量映射为标准字段
6. 展示汇总，让用户逐条确认
```

#### 超过 9 张的批量处理
```
1. 将图片按 9 张一组分批
2. 每批调用 ocr.toexcel
3. 合并所有批次的识别结果
4. 统一展示，让用户确认
```

### 降级策略
- **连接器不可用**：回退到 Layer 1 内置 AI 视觉识别（直接让模型看图）
- **单张识别失败**：标注「OCR识别异常」，请用户手动补充
- **批量识别部分失败**：成功的正常处理，失败的标记为待手动补充

---

## 2. VatInvoiceOCR 官方 Skill（Layer 3）

### 集成点
Step 2 — 增值税专用发票/高精度需求/大批量处理时

### 使用的官方 Skill
`tencentcloud-ocr-vatinvoice`（已上架 ClawHub）

### 环境变量
```bash
export TENCENTCLOUD_SECRET_ID="你的SecretId"
export TENCENTCLOUD_SECRET_KEY="你的SecretKey"
```

### 调用方式
```bash
# 如已安装官方 VatInvoiceOCR Skill
~/.workbuddy/skills/tencentcloud-ocr-vatinvoice/scripts/vat_invoice_ocr.py --input invoice.jpg
```

### 识别能力
- 发票代码、发票号码
- 开票日期
- 金额（不含税）、税额、价税合计
- 购买方/销售方名称、税号
- 备注、校验码

### 适合场景
- 增值税专用发票（需要税额、税号等结构化字段）
- 大批量处理（>20 张，API 批量效率更高）
- 需要结构化 JSON 输出给下游系统

### 降级策略
- **未安装官方 Skill**：降级到 Layer 2 或 Layer 1
- **环境变量未配置**：提示用户配置，不阻塞流程
- **API 调用失败**：降级到 Layer 2 重试

---

## 3. 在线文档导出（可选增强）

可对接腾讯文档等在线文档服务。

### 集成点
Step 4 — 报销单和行程日志生成后

### 使用的 MCP 工具

| 工具 | 用途 | 适用场景 |
|------|------|---------|
| `mcp__tencent-docs__create_smartcanvas_by_mdx` | 创建排版丰富的智能文档 | 报销单+行程日志（推荐） |
| `mcp__kdocs__create_file_with_content` | 创建标准文档/表格 | 简版报销单、Excel格式 |
| `mcp__tencent-docs__manage.create_file` | 创建空文件 | 需要后续填充时 |

### 调用流程

#### 导出报销单（智能文档）
```
1. 将 Markdown 报销单内容转换为 MDX 格式
2. 调用 mcp__tencent-docs__create_smartcanvas_by_mdx：
   - title: "出差报销单-[姓名]-[起止日期]"
   - mdx: "<MDX格式内容>"
   - content_format: "mdx"
3. 返回文档链接给用户
```

MDX 转换要点：
- 合规提醒用 `<Callout>` 组件高亮
- 费用明细用 `<Table>` 组件
- 基本信息和费用汇总用 `<ColumnList>` 并排展示

#### 导出行程日志（智能文档）
```
1. 将行程日志 Markdown 转为 MDX
2. 调用 mcp__tencent-docs__create_smartcanvas_by_mdx：
   - title: "出差行程报告-[姓名]-[起止日期]"
   - mdx: "<MDX格式内容>"
3. 返回文档链接
```

#### 导出为 Excel 表格
```
1. 将发票数据转为单元格数据（rangeData）
2. 调用 mcp__kdocs__create_file_with_content：
   - name: "出差报销明细-[姓名]-[日期].xlsx"
   - rangeData: [<发票行数据>]
3. 返回表格链接
```

### 降级策略
- **连接器不可用**：保存为本地 Markdown 文件，提示用户手动复制
- **MDX 格式报错**：降级为 markdown content_format 重试
- **创建超时**：重试 1 次，仍失败则保存本地

---

## 4. 合规消息通知（可选增强）

可对接企业微信等消息服务。

### 集成点
Step 5 — 合规审查完成后

### 使用的技能
`wecomcli-msg`（企业微信消息技能）

### 调用流程
```
1. 合规审查完成，检查是否存在 🔴 严重问题
2. 如有 🔴 问题，调用 wecomcli-msg 发送消息：
   - 接收人：当前用户（自己）
   - 内容格式：
     🔴 出差报销合规预警
     发现 X 项需处理问题：
     1. [问题摘要1]
     2. [问题摘要2]
     ...
     请尽快核实，详细报告见 WorkBuddy 对话。
3. 同时在对话中展示完整合规报告
```

### 推送规则（避免消息疲劳）
- ✅ 推送：🔴 超标（餐饮严重超标、连号发票）
- ❌ 不推送：🟡 注意、⚠️ 缺失提醒、ℹ️ 建议类
- ❌ 不推送：合规全部通过

### 降级策略
- **连接器不可用**：仅在对话中展示合规报告，不推送消息
- **发送失败**：记录失败原因，提示用户手动查看

---

## 5. 会议日程核对（可选增强）

可对接腾讯会议等日程服务。

### 集成点
Step 3.3 — 行程日志重建时

### 使用的技能
`tmeet-skill`（腾讯会议 CLI）

### 调用流程
```
1. 用户确认出差起止日期
2. 调用 tmeet-skill 查询出差期间的会议列表
3. 提取每个会议的：
   - 会议时间（开始/结束）
   - 会议主题
   - 参会人
   - 会议地点（如有）
4. 将会议记录按日期填入行程日志：
   - 有发票的日期：会议作为补充信息
   - 无发票的日期：会议作为主要活动记录（标注来源：📎 腾讯会议日程）
5. 如果某天有会议但无发票，提醒：
   "你在X月X日有会议（主题：XXX），但没有对应发票，需要补充吗？"
```

### 行程日志中会议信息的展示格式
```markdown
### 5月12日（周一）
- 🎯 09:30-11:00 项目周会（📎 腾讯会议日程）
- 🚂 14:00 上海→杭州（高铁G7305，¥73.5）
- 🏨 住宿：XX酒店，杭州（¥298/晚）
```

### 降级策略
- **连接器不可用**：跳过日程核对，空白天保留"建议补充"提示
- **查询返回空**：提示用户可能未在腾讯会议中创建日程，建议手动补充
- **日期范围错误**：请用户确认出差起止日期

---

## 6. 连接器可用性检测

在 Skill 流程启动时，检测各连接器的可用性，并告知用户当前可用的增强功能：

```
启动时检测清单：
- [ ] 腾讯文档 OCR → 调用 ocr.extract 测试
- [ ] 腾讯文档导出 → 检查连接器状态
- [ ] 企业微信消息 → 检查 wecomcli 连接器状态
- [ ] 腾讯会议日程 → 检查 tmeet 连接器状态
- [ ] VatInvoiceOCR Skill → 检查环境变量和脚本
```

如果检测到某些连接器不可用，在开场语中提示：
> "当前可用增强功能：📷 OCR识别、📤 文档导出。如需使用企微通知/会议日程核对，请先在 WorkBuddy 连接器设置中开启对应连接器。"

---

## 7. 错误处理规范

| 错误类型 | 处理方式 |
|---------|---------|
| MCP 工具调用超时 | 等待 10s，超时则降级到离线模式 |
| MCP 工具返回错误 | 记录错误信息，降级到离线模式，告知用户 |
| 部分数据丢失 | 成功的部分正常处理，失败的部分标记待补充 |
| 重复调用 | 对同一图片去重，避免重复识别 |
| OCR 三层调度失败 | 从 Layer 3 依次降级到 Layer 2 → Layer 1 |
