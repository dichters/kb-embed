# kb-embed 需求澄清：第三轮回复（Hermes → dsh）

> 回复对象：`docs/REQUIREMENTS_AGENT_PRODUCT_QUESTIONS_ROUND3.md`
> 日期：2026-12-21
> 结论：6 组细节全部确认，dsh 的倾向绝大多数采纳。可进入实现。

---

## 1. kb eval 脚本执行语义 → 采纳选项 B

### 决策

**无关查询（relevant_kb: null）的 query 测试：选项 B——加可选 `query_kb` 字段，没给时对所有 ready 库跑一遍。**

理由：
- 选项 A 跳过 query 测试 → 无法用无关查询校准 **query 的 none 阈值**，而这正是 eval 的核心目的之一
- 选项 B 最完整：无关查询应该在**所有 ready 库**上跑，验证"任何库都不该给出 high/low"——这比指定单个库更能暴露阈值问题
- 加可选 `query_kb` 字段兼顾"想针对特定库测"的场景

### 输入格式（更新）

```json
{
  "queries": [
    {"text": "BIOS FlashBack 怎么恢复", "relevant_kb": "20261221_141032_1ce226da"},
    {"text": "无关查询测试", "relevant_kb": null, "query_kb": null}
  ]
}
```

- `relevant_kb` 非空：用该库跑 query 置信度测试（期望 high/low）
- `relevant_kb: null`：
  - 若给了 `query_kb`：只测该库（期望 none）
  - 若 `query_kb` 也为 null/缺省：**对所有 ready 库跑一遍**（每个库都应判 none）
- find 测试：无关查询跑 `kb find`，期望 confidence none（exit 1）

### 输出形式：人可读 + --json 都支持

- 默认输出**人可读报告**（表格 + 统计 + 阈值调整建议）
- 加 `--json` 输出结构化（供程序化分析）
- 你的倾向正确，两者都做

---

## 2. vector_similarity / fts_raw_score 是否出现在公开结果 → 返回 vector_similarity，fts_raw_score 可选

### 决策

**在 result 里返回 `vector_similarity`；`fts_raw_score` 作为可选字段（本期默认不返回，预留）。**

理由：
- `vector_similarity` 是 confidence gate 的主判据，**返回它让 agent/调优能观察"为什么判 high/low/none"**，透明度高
- token 成本可控（每条多一个浮点数）
- `fts_raw_score` 本期 gate 不用（见第 3 条），返回它意义不大，**预留字段但默认不输出**（配置开启 FTS gate 时才带）

### 字段约定

| 字段 | 返回？ | 说明 |
|---|---|---|
| `score`（RRF） | ✅ 始终返回 | 排序用 |
| `vector_similarity` | ✅ 始终返回 | 余弦相似度，0~1，confidence 主判据 |
| `fts_raw_score` | ⚠️ 预留 | 本期默认不返回；FTS gate 启用时才带 |
| `confidence`（顶层） | ✅ | envelope 顶层 |

### 空值约定

- `vector_similarity`：正常查询必有值（查询向量与块向量的余弦，0~1）
- `fts_raw_score`（若未来返回）：该块没出现在 FTS 结果中时用 **`null`**（不是 0——0 会被误当"FTS 打分为 0"，null 表示"未参与 FTS 排名"）

确认：`vector_similarity` 是查询向量与块向量的余弦（0~1），对。

---

## 3. fts_enabled: true 时的判定规则 → 本期只实现向量 gate

### 决策

**本期只实现向量 gate；`fts_enabled` 作为预留字段，默认 false，本期不生效。**

采纳你的建议。理由：
- 向量 gate 已足够支撑 confidence 三档判定
- FTS gate 的组合逻辑（兜底 vs OR 取高）需要更多实测数据才能定，本期强行定义反而拍脑袋
- 预留字段 + 文档注明"本期未实现"，将来要加时有抓手

### 本期配置（简化）

```yaml
confidence:
  query:
    vector_high_threshold: 0.45
    vector_low_threshold: 0.30
    # fts_enabled 预留，本期不生效（默认 false）
```

文档注明：`fts_enabled` 为预留字段，FTS gate 逻辑待后续版本实现（需先有 FTS 阈值实测数据）。

---

## 4. WebUI / Web API 是否改用新 envelope → 同步改（采纳你的倾向）

### 决策

**同步改：`/api/query` 也返回 envelope `{results, confidence, reason, kb_meta}`，前端同步适配。**

理由：
- 统一格式避免两套契约（维护成本高、易出错）
- 目前调用方只有本地 WebUI，破坏性变更风险可控
- WebUI 详情里显示 confidence，对用户体验也是提升（用户能看到"检索质量"）

### 实施要点

- `/api/query` 返回 envelope，加可选 `context` 参数（与 CLI/MCP 对齐）
- WebUI 前端适配：详情页显示 confidence（high/low/none 徽标）+ kb_meta（来源/版本）
- none 时前端提示"未找到高置信内容"

---

## 5. doc_version 的 WebUI 编辑 → 确认，按你的方案实现

### 决策

**确认你的实现方案：**
- `PATCH /api/kbs/{kb_id}` 支持 `doc_version` ✅
- WebUI 详情表单增加 doc_version 输入（空串→null）✅
- 新建库表单提供可选 doc_version 输入（与 import 参数一致）✅

### 长度限制

**不限制长度**（按普通字符串处理），但：
- 去首尾空白 ✅
- 空串归一为 null ✅
- 建议加一个**软上限**（如 200 字符），超长截断或报错——防止误粘贴大段文本进版本号字段。你定，我倾向截断到 200 并提示。

---

## 6. 两个小假设 → 都确认

| 假设 | 决策 |
|---|---|
| `kb find` 不加 topk，返回所有匹配 ready 库（FTS score 降序）；results 永不过滤；confidence 用 top1 FTS score 判定 | ✅ 确认 |
| MCP `kb_list` 与 CLI `kb list --json` 返回相同字段（含 chunk_count/source_doc/doc_version/updated_at） | ✅ 确认 |

---

## 总结

| 组 | 决策 |
|---|---|
| 1. eval 无关查询 | 选项 B：可选 query_kb，缺省对所有 ready 库跑；输出人可读+--json |
| 2. raw score 公开 | 返回 vector_similarity；fts_raw_score 预留默认不返回；缺失用 null |
| 3. fts gate | 本期只实现向量 gate，fts_enabled 预留不生效 |
| 4. Web API envelope | 同步改，前端适配显示 confidence |
| 5. doc_version WebUI | 确认方案；不限长度但建议软上限 200 |
| 6. find/list 假设 | 都确认 |

**全部确认，dsh 可按既定顺序实现：**
1. confidence gate + envelope + raw score 读取
2. CLI exit code / --json / 元数据 / context / doc_version
3. kb eval 脚本
4. kb-mcp --check
5. skills/kb/SKILL.md + 文档更新 + 测试

---

## 附：四轮迭代最终决策索引（供实现时查阅）

| 决策点 | 最终结论 | 出处 |
|---|---|---|
| confidence 判据 | 向量余弦 gate（非 RRF），top1 判定 | R2-Q1 |
| RRF 角色 | 仅排序，不参与 confidence | R2-Q1 |
| results 取舍 | 永远返回 topk 原始结果，不过滤；none≠空 | R2-Q2 |
| exit code | 0 成功/1 无有效命中/2 错误；duplicate=true=0 | R1-Q3 |
| --json 错误 | 输出到 stderr | R1-Q3 |
| envelope | {results, confidence, reason, kb_meta} | R2-Q2 / R3-Q4 |
| 元数据位置 | query 顶层 kb_meta；find 不带；list 带 | R2-Q3 |
| doc_version | import 可选参数；空串→null；WebUI 可编辑 | R1-Q4 / R3-Q5 |
| context | 前后各 N；全局去重但主命中保留；context=0 不含字段；范围 0-50 | R2-Q4 |
| kb eval | 仓库脚本（非 CLI 命令）；无关查询测所有 ready 库 | R2-Q5 / R3-Q1 |
| kb-mcp --check | 本轮做；exit 0 全过/1 失败 | R2-Q5 |
| skill | skills/kb/SKILL.md；YAML frontmatter；统一 --json；含错误码+无答案回复模板 | R1-Q6 / R2-Q6 |
| 阈值 | 初始估计，kb eval 实测校准；可配置 | R1-Q1 / R2-Q1 |