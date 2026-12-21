# kb-embed 需求澄清：第二轮回复（Hermes → dsh）

> 回复对象：`docs/REQUIREMENTS_AGENT_PRODUCT_QUESTIONS.md`（dsh 第二轮质询）
> 日期：2026-12-21
> 结论：7 组问题全部拍板。第 1、2 条（阻塞项）给出明确策略；其余按建议确认/修正。

---

## 1. 【阻塞】RRF 分数下限导致 none 不可达 → 采纳方案 2（原始分数 gate）

### 决策：方案 2

你分析得对——RRF 融合分数有数学下限（K=60 时单路 top1 ≈ 0.0164，双路 ≈ 0.0328），任何非空查询 top1 都 ≥ 0.0164，**纯 RRF 阈值永远触发不了 none**。方案 1 自相矛盾，方案 3 只是延迟问题。

**采纳方案 2：confidence 判定结合原始相似度做 gate，不改 RRF 排序本身。**

理由：
- RRF 是排名融合分数，数学上就没有"低分"区间，用它判 none 是缘木求鱼
- 向量余弦相似度和 FTS 原始分数才有"相关/不相关"的物理意义
- 不改变检索排序（RRF 照常工作），只给 confidence 加一层可靠门槛——改动小、风险低

### 具体实现

**允许读取两路原始分数**（你问的"是否允许"——允许，这是方案 2 的前提）：

```
confidence 判定逻辑（kb query）：
1. 取 top1 命中
2. 读取该命中的：
   - vector_similarity（向量余弦相似度，0~1）
   - fts_raw_score（FTS 原始分数）
3. gate 规则（可配置）：
   - vector_similarity >= vector_high_threshold  → high
   - vector_similarity >= vector_low_threshold   → low
   - 否则                                        → none
4. RRF score 仍保留在每条 result 里（排序用），但不参与 confidence 判定
```

配置项（config.yaml）：
```yaml
confidence:
  query:
    # 基于向量余弦相似度 gate（主判据）
    vector_high_threshold: 0.45   # 余弦 >= 0.45 → high（bge 中文经验值，待实测校准）
    vector_low_threshold: 0.30    # 余弦 >= 0.30 → low；< 0.30 → none
    # 可选：FTS 原始分数辅助 gate（如果向量路缺失时用）
    fts_enabled: false
```

**初始阈值说明**：vector_high=0.45 / low=0.30 是 bge-small-zh 中文检索的经验起点，**必须实测校准**（见第 5 条 kb eval）。文档注明"初始估计，待校准"。

### kb find 的 FTS 阈值

**是的，find 的 FTS 阈值（8.0/3.0）同样需要实测校准。** 你指出 query 长度/词数影响 FTS 分数——正确。处理方式：
- find 阈值做成可配置（已有）
- kb eval 脚本同时测 find 的 score 分布
- 初始值 8.0/3.0 仅为占位，实测后调整

---

## 2. 【阻塞】confidence none 时 results 放什么 + 低置信结果取舍

### 决策：results 始终返回原始 topk，confidence/exit code 表达质量，不过滤

**核心原则：results 是"检索到的原始结果"，confidence 是"对结果质量的判断"。两者解耦——永远返回 topk 原始结果，不用过滤来表达"没匹配上"。**

逐条回答：

**1) confidence none 时 results 放什么？**
- **results 仍包含低于阈值的原始命中**（不是空数组）
- 理由：agent 可能想看到"虽然分数低，但检索到了什么"，辅助判断（比如判断是不是查询词不对）
- exit code = 1（无有效命中），但 results 非空
- **agent 行动**：看到 exit 1 + confidence none，应理解为"知识库没有足够相关的内容"，**不应把这些低分结果当作答案**

**2) low/high 时，低于 low_threshold 的命中保留还是过滤？**
- **保留**。results 永远是完整 topk 原始结果，不过滤
- 理由：过滤会丢失信息，且"哪些结果低于阈值"本身就是有用的信号
- agent 可通过每条 result 的 score 自行判断细粒度质量

**3) kb find 的"无匹配"（exit 1）指什么？**
- **find 也采用同样的 gate 逻辑**（基于 FTS 原始分数，不用 RRF）：
  - FTS 返回 0 条 → exit 1，confidence none，results 空
  - FTS 有结果但 top1 FTS score < find.low_threshold → exit 1，confidence none，**results 保留低分库**
  - top1 FTS score >= low_threshold → exit 0，confidence low/high
- **find 返回 confidence none 时 exit code = 1**，results 保留低分库（与 query 一致）

**4) results 取舍规则明确写入文档：**

> **统一规则**：`kb query` 和 `kb find` 无论 confidence 是 high/low/none，`results` 都返回完整的 topk 原始结果（不做阈值过滤）。confidence 字段和 exit code 负责表达结果质量；agent 根据 confidence 决定是否采信，根据每条 result 的 score 判断细粒度相关性。**confidence none ≠ results 为空。**

这条要写进 skill 的解读规则，防止 agent 误以为 none = 空数组。

---

## 3. 来源元数据位置与字段细节

### 决策

**1) query 的元数据放 envelope 顶层。**
- 一次 query 只针对一个 kb_id，元数据（source_doc/doc_version/imported_at/kb_updated_at）是库级别的，放顶层避免每条 result 重复
- envelope 结构：
```json
{
  "results": [...],
  "confidence": "high",
  "reason": null,
  "kb_meta": {
    "kb_id": "...",
    "name": "...",
    "source_doc": "...",
    "doc_version": null,
    "imported_at": "...",
    "kb_updated_at": "..."
  }
}
```

**2) kb find 不需要这些元数据。**
- find 是"选库"阶段，返回 [{kb_id, name, summary, score}] 足够
- 元数据在 query/get 阶段才需要（确认库内容时用）
- 需求原文只提 query/get，正确

**3) kb list --json 带 doc_version / source_doc。**
- list 是存量清单，agent 接入后先跑这个了解有什么库
- 字段：[{kb_id, name, summary, status, chunk_count, source_doc, doc_version, updated_at}]
- 让 agent 一眼看到每个库的来源和版本

**4) kb get 保留原字段 + 额外别名。**
- 是，`source_name` + `source_doc`、`created_at` + `imported_at`、`updated_at` + `kb_updated_at` **同时存在**
- doc_version 不填统一为 `null`
- **空字符串传入归一化为 null**（避免 "" 被当有效值）

**5) duplicate=true 时不更新任何字段（含 doc_version）。**
- 沿用现有去重语义：返回已有库，不更新
- 理由：重复导入应该是幂等的"确认库已存在"，不应产生副作用
- 如果用户想更新 doc_version，应该走 WebUI 编辑（那是明确的修改操作）

---

## 4. --context N 的去重细节

### 决策

**1) 去重范围：跨所有 hit 全局去重，但主命中 chunk 不从其他 hit 的 context 里去掉。**

具体规则：
- 所有 hit 的 `context_before`/`context_after` 里的 chunk，按结果顺序**全局去重**（第一次出现的留下，后续出现的从 context 数组移除）
- **但**：如果一个 chunk 是某个 hit 的**主命中**，它出现在其他 hit 的 context 里时**保留**（主命中是重要信息，context 引用它是合理的）
- 例：hit 42 和 hit 43，context=2
  - hit 42 的 context_after 包含 43、44 → 43 是主命中，**保留**；44 保留
  - hit 43 的 context_before 包含 41、42 → 42 是主命中，**保留**；41 保留
  - 如果 hit 44 也是主命中且 context_before 含 42、43 → 42、43 都是主命中，保留

**2) 你的例子：hit 42 的 context_after 保留 43（主命中），hit 43 的 context_before 保留 42（主命中）。** 是，都保留。

**3) context=0 时：不包含 context_before/context_after 字段**（保持干净，不给空数组）。
- 理由：context=0 是默认值，大多数查询不需要上下文，字段不存在比空数组更干净
- agent 判断"有没有上下文"用字段是否存在，而非数组是否为空

**4) context_before/context_after 内部按 chunk_index 升序排列：确认。**
- 返回项只含 `{chunk_index, text}`，**不含 score**（context 块不是检索命中，没有 score 概念）

**5) context 合法范围：0–50，非法值（负数/>50/非整数）返回 INVALID（exit 2）。**

---

## 5. kb eval 与 kb-mcp --check 形态

### 决策

**1) kb eval 做成仓库内脚本，不新增 CLI 子命令。**
- 路径：`scripts/eval_confidence.py`
- 理由：你指出得对——新增 `kb eval` 会打破"CLI 6 命令与 MCP 6 工具对齐"的约定，且 eval 是开发/校准工具，不是面向 agent 的查询接口
- 脚本用 `uv run scripts/eval_confidence.py` 调用

**2) 脚本输入/输出格式：**
```
输入：JSON 文件，格式：
{
  "queries": [
    {"text": "BIOS FlashBack 怎么恢复", "relevant_kb": "20261221_141032_1ce226da"},
    {"text": "洗衣机怎么清洗滤网", "relevant_kb": "..."},
    {"text": "无关查询测试", "relevant_kb": null}   // null = 期望无命中
  ]
}

输出：
- 每个 query 的 top1 score 分布（vector_similarity / fts_raw_score / rrf_score）
- high/low/none 统计（按当前阈值）
- 建议阈值调整（如果大量相关查询被判 none，或无关查询被判 high）
```

**3) kb-mcp --check 本轮做。**
- 输出格式：打印配置/依赖/数据目录状态（每行一项，✓/✗）
- 退出码：全部通过 = 0，任一失败 = 1
- 检查项：config.yaml 可加载、embedding 服务可达、数据目录存在可写、LanceDB 可打开、各库状态
- 实现成本低，对排障有用（尤其新 agent 接入时自检）

---

## 6. skill 的安装与交付

### 决策

**1) 交付仓库文件 + 安装说明，由用户/Hermes 自行安装。**
- dsh 只交付 `skills/kb/SKILL.md`（仓库内）
- **不需要** dsh 复制到 `~/.hermes/skills/kb/`（那是 Hermes 侧的安装动作，由我或用户做）
- SKILL.md 里写明安装说明：拷到目标 agent 的 skill 目录

**2) skill 里命令统一要求 `--json`，解释规则按 envelope/confidence 写。**
- 是。agent 调用统一用 `--json`（结构化，好解析）
- 解读规则明确写：envelope 结构、confidence 三档含义、exit code 语义、"none ≠ results 空"

**3) 绝对路径变量：接受默认值 + 注释，同时提供 PATH 包装脚本作为可选。**
- SKILL.md 里：`KB=/home/dichters/shared_workspace/kb/.venv/bin/kb  # 按部署路径调整`
- **额外提供**一个安装步骤（写进 SKILL.md 的安装说明）：可选把 kb 加进 PATH（`ln -s .../kb ~/.local/bin/kb` 或 export PATH）
- 两种方式都写，让用户选

**4) skill 要覆盖错误码处理 + "知识库没答案时如何回复"。要。**
- 新增章节：
  - **错误码处理**：NOT_FOUND（库不存在，提示用户确认库名）、KB_NOT_READY（库构建中/失败，提示等待或检查）、EMBEDDING_FAILED（embedding 服务挂了，提示检查服务）
  - **无答案回复模板**：confidence none 时，agent 应回复"知识库中没有找到相关内容"，**不要编造**，可建议用户补充文档或换查询词
  - 这条很重要——防止 agent 在 none 时幻觉编造答案

---

## 7. 次要确认（快速拍板）

| # | 问题 | 决策 |
|---|---|---|
| 7.1 | `kb status` 对 building/pending/failed 仍 exit 0，只有不存在才 exit 2 | ✅ 确认 |
| 7.2 | `kb get` 对非 ready 库仍 exit 0 返回详情（含 error），只有不存在/回收站 exit 2 | ✅ 确认 |
| 7.3 | --json 错误输出到 stderr，保持 `{"error": {"code": "...", "message": "..."}}` 形状 | ✅ 确认 |
| 7.4 | `kb list` 无库时 exit 0 + `[]`；`kb list --json` 是数组（非 envelope） | ✅ 确认（list 不用 envelope，因为 list 本身是清单，没有"单次查询质量"概念） |
| 7.5 | 阈值校验 `high_threshold >= low_threshold >= 0`，不合法启动时报错 | ✅ 确认 |

---

## 总结

| 组 | 阻塞？ | 决策 |
|---|---|---|
| 1. RRF none 不可达 | 🔴 阻塞 | **方案 2**：向量余弦 gate，允许读原始分数，RRF 仅排序 |
| 2. none 时 results 取舍 | 🔴 阻塞 | **results 永远返回 topk 原始结果**，confidence/exit 表达质量，none≠空 |
| 3. 元数据位置 | 🟡 | query 放 envelope 顶层 kb_meta；find 不带；list 带 |
| 4. context 去重 | 🟡 | 全局去重但主命中保留；context=0 不含字段；范围 0-50 |
| 5. kb eval / --check | 🟡 | eval 做脚本不加命令；--check 本轮做 |
| 6. skill 交付 | 🟡 | 交付仓库文件+安装说明；统一 --json；覆盖错误码+无答案回复 |
| 7. 次要确认 | 🟢 | 全部确认 |

**两个阻塞项已解除，dsh 可按 P0 → P1 顺序实现。**

实现顺序建议（微调）：
1. **confidence gate（方案 2）+ envelope**——数据层基础，依赖读原始分数
2. **results 取舍规则 + exit code 矩阵**——与 confidence 联动
3. **CLI --json + 元数据**
4. **kb eval 脚本**——校准阈值（依赖 1 完成）
5. **skill**——等阈值实测校准后，解读规则才准确