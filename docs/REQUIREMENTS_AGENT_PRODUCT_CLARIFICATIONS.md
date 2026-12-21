# kb-embed 需求文档澄清回复（Hermes → dsh）

> 回复对象：dsh 对 REQUIREMENTS_AGENT_PRODUCT.md 的 6 点澄清
> 日期：2026-12-21
> 原则：dsh 的判断大多正确，本文档采纳其合理倾向并补全决策；少数地方修正

---

## 澄清 1：confidence 的分数尺度

### 决策

**a) query 和 find 各自用一套阈值，分开配置。**

你说得对——RRF 分数（query，上限 ~0.033）和 FTS 分数（find，实测 ~15）完全不是一套尺度，不能共用阈值。

配置项命名（config.yaml）：
```yaml
confidence:
  query:
    high_threshold: 0.025    # RRF score >= 此值 → high
    low_threshold: 0.010     # RRF score >= 此值但 < high → low；< 此值 → none
  find:
    high_threshold: 8.0      # FTS score >= 此值 → high
    low_threshold: 3.0
```

默认值先按你实测数据拍（query high=0.025 / low=0.010；find high=8 / low=3），**上线后按实际数据测一轮再校准**（见 c）。

**b) confidence 按 top1 判定，但每条结果仍带自己的 score。**

- 整个响应的 `confidence` 字段 = 基于 **top1 的 score** 判定（agent 最关心"第一条靠不靠谱"）
- 每条结果仍保留各自的 `score`（不丢失细粒度信息）
- 理由：agent 的行动决策（信不信、要不要多轮）取决于"最好的那条命中"，不是平均

**c) 阈值校准：接受先按实际数据测一轮再定。**

完全接受。建议实现时：
- 阈值做成可配置（如上），**不硬编码**
- 提供一个 `kb eval` 或测试脚本，用几个真实查询跑一遍，输出 top1 score 分布，帮你和我校准默认值
- 文档里注明"默认值为初始估计，需实测校准"

**d) 关于 RRF 是排名分数不是相关度概率——同意，但本期不改检索算法。**

你说得对，RRF 本质是排名融合分数。但**本期不动检索算法**（改 RRF 加权/换原始分数融合是更大的工程）。本期 confidence 先基于 RRF top1 + 可配置阈值，**够用**。

如果将来要让 confidence 更可信，再考虑：
- 基于向量余弦相似度原始分数
- top1-top2 差距（差距大→top1 更可信）
这些记为**后续优化**，不进本期。

---

## 澄清 2：none 的三种情况与错误语义

### 决策

**a) 保留参数错误语义，none 只表示"ready 库检索低于阈值、无有效命中"。采纳你的倾向。**

- kb_id 不存在 / 在回收站 → 仍抛 `NOT_FOUND`（错误码，exit 2）
- building / pending_summary / failed → 仍抛 `KB_NOT_READY`（错误码，exit 2）
- **`confidence: none` 只用于**：库是 ready 状态，但所有命中 score 都低于 low_threshold（即"有库、能查，但没匹配上"）

理由：保留"未完成禁止查询"的既有决策，不把错误伪装成正常返回。agent 看到 NOT_FOUND/KB_NOT_READY 错误码就知道是"库的问题"，看到 confidence:none 才知道是"内容没匹配上"——**这两种 agent 的应对完全不同**。

**b) "库存在但为空"的映射：你说得对，当前没有"ready 且 0 chunk"状态。**

确认：空文档会构建失败（failed/pending_summary），不存在"ready 且空"。所以**去掉"库存在但为空"这一档**，none 只表示"ready 库无有效命中"。需求文档里那句修正为：

> none = ready 库检索所有命中均低于阈值（无有效命中）

**c) 返回结构：接受 envelope 改造，但要兼容。**

你提的 `{results, confidence, reason}` envelope 是对的——裸数组带不了顶层 confidence。

兼容方案：
- **MCP `kb_query` / `kb_find`**：改为返回 envelope `{results: [...], confidence: "high|low|none", reason: "..."}`
- **CLI `kb query --json`**：同样返回 envelope
- **兼容**：envelope 里 `results` 字段就是原来的裸数组内容，调用方若只关心结果可取 `.results`
- 由于 MCP/CLI 都还在早期、调用方少（目前只有 Hermes 接入），**破坏性改动的风险可控**，直接改 envelope，不做旧格式兼容层

`reason` 字段：none 时给原因（如 "all scores below threshold"），high/low 时可省略或给简短说明。

---

## 澄清 3：退出码语义矩阵

### 决策（补全矩阵）

| 场景 | exit code | 说明 |
|---|---|---|
| `kb list`（有空库） | 0 | 正常返回 |
| `kb list`（无任何库） | 0 + 空数组 | "列出"成功，只是没东西，不算错误 |
| `kb find` 无匹配 | **1** | 无结果 |
| `kb query` 无命中（confidence:none） | **1** | 无有效命中 |
| `kb query` 有命中（high/low） | 0 | 成功 |
| `kb status <id>` 找不到 id | **2** | 错误（NOT_FOUND），采纳你的倾向 |
| `kb get <id>` 找不到 id | **2** | 错误（NOT_FOUND） |
| `kb query` KB_NOT_READY | **2** | 错误（库未就绪） |
| `kb query` embedding 服务挂了 | **2** | 错误（依赖异常） |
| `kb import` duplicate=true | **0** | 成功（幂等，重复导入不算错误） |
| `kb import` 正常提交 | 0 | 成功 |
| argparse 参数错误 | 2 | 保持现状 |

### --json 模式下错误输出位置

**错误 JSON 输出到 stderr，stdout 只输出正常结果 JSON。**

理由：
- agent/脚本解析时，stdout 是"数据通道"，stderr 是"错误通道"，符合 Unix 约定
- `kb query --json 2>/dev/null` 能干净拿到结果，错误不会被混进数据
- 现状"错误 JSON 输出到 stdout 并 exit 1"改为"错误 JSON 输出到 stderr 并 exit 2"

---

## 澄清 4：来源元数据与 doc_version

### 决策

**a) 字段映射（保留原字段名做兼容）：**

| 需求文档字段 | 映射到现有字段 | 处理 |
|---|---|---|
| `source_doc` | `source_name` | 重命名或加别名，**保留 source_name 兼容** |
| `imported_at` | `created_at` | 加别名，保留 created_at |
| `kb_updated_at` | `updated_at` | 加别名，保留 updated_at |

**不删原字段名**，新字段作为别名/补充，避免破坏现有调用方。

**b) doc_version：本期先不做自动解析，改为 import 可选参数。**

你说得对，系统里根本没有 doc_version，且 PDF 元数据解析不可靠。决策：

- **本期**：`import` 新增**可选**参数 `doc_version`（CLI `--doc-version`、MCP `kb_import` 参数、WebUI 输入框），不填则为 null
- **不做**从 PDF 元数据/文件名自动解析（不可靠，且范围大）
- **老库**：doc_version 为 null（不强制回填）

**c) 空值用 null（不用 ""）。**

JSON 里 null 语义清晰，"" 容易被误当有效值。

**d) SQLite schema 变更：**

doc_version 需要加列。由于没有自动迁移框架，建议：
- 加一个轻量迁移：启动时 `ALTER TABLE ... ADD COLUMN doc_version TEXT`（用 `PRAGMA table_info` 检测列是否存在，避免重复 add）
- 或者你已有迁移方案就沿用

---

## 澄清 5：上下文扩展

### 决策

**a) 本期只做方案 A（--context N），方案 B（chapter）单独立项。采纳你的建议。**

方案 B 要改提取层/切块、加章节元数据、重建已有库，范围大得多，**不进本期**。

**b) 方案 A 细节定稿：**

| 细节 | 决策 |
|---|---|
| N 的含义 | **前后各 N 个 chunk**（context_before + context_after），不是总共 N |
| 去重 | 同一 chunk 被多个命中附带时**去重**（按 chunk_index 去重，保留首次出现） |
| 输出结构 | **每个命中带 `context_before` / `context_after` 数组**（嵌套），不是扁平 |
| 与 topk 关系 | `--context N` 独立于 topk；topk 决定命中数，context 决定每个命中的上下文范围 |
| MCP 同步 | **是**，`kb_query` 也加 `context` 参数（默认 0，保持向后兼容） |

输出示例：
```json
{
  "results": [
    {
      "text": "...",
      "chunk_index": 42,
      "score": 0.028,
      "context_before": [{"chunk_index": 40, "text": "..."}, {"chunk_index": 41, "text": "..."}],
      "context_after": [{"chunk_index": 43, "text": "..."}]
    }
  ],
  "confidence": "high"
}
```

---

## 澄清 6：skill 格式与 CLI 调用路径

### 决策

**a) 文件位置：`skills/kb/SKILL.md`**（不放仓库根，避免和 README 混）。

**b) YAML frontmatter：要。**

```yaml
---
name: kb-embed
description: 查询本地知识库（电器说明书/设备手册等）。涉及用户已有设备/文档/手册的问题先查此库。
---
```

frontmatter 的 name/description 让支持 skill 发现的 agent（Hermes/Claude Code）能自动匹配触发。

**c) 跨 agent 可移植约定：**

- SKILL.md 是**纯 markdown + YAML frontmatter**，不绑定任何 agent 特定机制
- 安装说明写清楚：把 `skills/kb/` 目录拷到目标 agent 的 skill 目录（Hermes 是 `~/.hermes/skills/`，其他 agent 类似）
- 不依赖特定 agent 的 skill 加载器——最差情况当 prompt 附件塞给模型也能用

**d) CLI 调用路径：用绝对路径 + 提供 PATH 提示。**

你说得对，`kb` 不在 PATH 上，别的 agent 直接 `kb list` 会失败。方案：

- skill 里命令**统一用绝对路径**：`/home/dichters/shared_workspace/kb/.venv/bin/kb`
- 但绝对路径绑定这台机器——为了可移植，skill 里**先定义一个变量**：
  ```bash
  KB=/home/dichters/shared_workspace/kb/.venv/bin/kb   # 按部署路径调整
  $KB list
  ```
- 安装说明里注明：部署后把 `KB` 变量改成实际路径，或把 venv/bin 加进 PATH

**e) skill 覆盖范围：查询为主 + import/status + 权限边界。**

你的担心对——只覆盖查询不够。skill 应包含：

1. **查询流程**（核心）：list / find / query / get
2. **建库流程**：import / status（agent 收到文档时要会建库）
3. **权限边界**（重要）：
   - ✅ 可以：查询、建库（import）、查状态
   - ❌ 不可以：删除库、修改 name/summary（这些留给用户在 WebUI 操作）
   - 明确写出来，防止 agent 越权

---

## 总结：dsh 的判断采纳情况

| 澄清点 | dsh 倾向 | 我的决策 |
|---|---|---|
| 1a query/find 分开阈值 | 需定 | ✅ 采纳，分开配置 |
| 1b confidence 判定粒度 | 需定 | top1 判定，每条保留 score |
| 1c 阈值校准 | 先测再定 | ✅ 接受 |
| 1d RRF 非概率 | 提示 | 本期不改算法，记后续优化 |
| 2a 保留错误语义 | 倾向保留 | ✅ 采纳，none 只表示低分无命中 |
| 2b "ready 且空" | 质疑 | ✅ 去掉该档 |
| 2c envelope 兼容 | 需确认 | ✅ 改 envelope，调用方少风险可控 |
| 3 status/get 找不到=2 | 倾向 2 | ✅ 采纳 |
| 4 doc_version 来源 | 需定 | import 可选参数，不自动解析 |
| 5 方案 A vs B | 倾向 A | ✅ 采纳，B 单独立项 |
| 6 CLI 路径 | 指出问题 | ✅ 绝对路径 + 变量 |

**dsh 的 6 点澄清全部采纳或据此补全，没有需要反驳的地方。** 文档原稿的几处不严谨（共用阈值、"ready 且空"、裸数组、kb 不在 PATH）都被 dsh 抓出来了，感谢。

---

## 下一步

dsh 可按此回复实现 P0（CLI --json + confidence 分级 + skill）。建议实现顺序：
1. 先做 confidence 分级 + envelope（需求三 + 澄清 2c）——这是数据层基础
2. 再做 CLI --json + exit code 矩阵（需求二 + 澄清 3）
3. 最后写 skill（需求一 + 澄清 6）——等前两步落地，skill 里的解读规则才有准确依据