---
name: kb-embed
description: 查询本地知识库（电器说明书/设备手册等）。涉及用户已有设备/文档/手册的问题先查此库。
---

# kb-embed 使用指南

本地知识库保存用户提供的说明书、手册、规格书等（PDF/HTML/Markdown/TXT），支持按文档分库和混合检索。作为 agent，你通过 `kb` CLI 查询/建库；**不需要也不应该凭训练知识猜测用户手册里的内容**。

## 安装（给部署者）

1. 安装 CLI（建议用 uv；也可 `pip install kb-embed`）：
   ```bash
   uv tool install kb-embed
   # 或：pip install kb-embed
   kb --help
   ```
2. 安装 skill 到目标 agent 的 skill 目录。`kb` 包内置了 SKILL.md，可用以下命令复制到指定目录（目录本身由你指定）：
   ```bash
   # Hermes 示例
   kb skill --install ~/.hermes/skills/kb

   # 查看内置 SKILL.md 路径 / 内容
   kb skill
   kb skill --print
   ```
   也可以手动把本 `skills/kb/` 目录复制到目标 agent 的 skill 目录。SKILL.md 是纯 Markdown + YAML frontmatter，不绑定特定 agent 加载器；最差情况也可以当 prompt 附件交给模型。
3. **embedding 服务由用户自行提供**：启动一个 OpenAI-compatible embeddings HTTP 服务，并在 `~/.config/kb/config.yaml` 的 `embedding` 段配置（`protocol: openai`、`url`、`model`、`dim`、可选 `api_key`/`query_prefix`/`passage_prefix`）。本包不内置 embedding 模型或服务。
4. 建库（`import`）依赖运行中的 `kb-web` 服务（worker 执行构建）；仅查询不需要 worker。配置默认在 `~/.config/kb/config.yaml`，非默认路径时设置 `KB_CONFIG`。
5. 验证：
   ```bash
   KB=${KB:-kb}
   $KB list --json
   kb-mcp --check     # 可选 MCP/配置自检
   ```
   能返回 JSON 数组即接入成功；`kb-mcp --check` 会同时确认 embedding 服务可达。

> 以下命令统一用 `KB=${KB:-kb}`（可覆盖为自定义路径），且 agent 应优先使用 `--json`（stdout 是数据通道，错误 JSON 在 stderr）。

## 决策规则：什么时候查

- 问题涉及**用户已有的设备、产品型号、说明书、手册、规格、配置、操作步骤** → **先查 kb**，不要直接凭训练知识回答。
- 判断线索：出现具体型号/设备名/文档名/术语（例如 `PRIME B650M-K`、`BIOS FlashBack`、洗衣机故障代码），或用户提到“我的/刚发的/这份说明书”。
- 通用知识问题（编程概念、通用原理、常识）→ 可以不查；但若问题可能需要用户手册的事实依据，优先查。
- 不确定是否有对应库时，先 `kb list --json` 看存量，或 `kb find` 试一次。

## 查询流程

```bash
# 1. 看已有知识库（接入/不确定时先跑；无库时数组为 []，退出码 0）
$KB list --json

# 2. 按名称+摘要选库（FTS）
$KB find "B650M-K BIOS" --json

# 3. 在所选的 ready 库内混合检索（向量+FTS+RRF）
$KB query <kb_id> "BIOS FlashBack 恢复步骤" --topk 8 --json

# 需要命中块的前后相邻内容时加 --context（前后各 N 块，0-50）
$KB query <kb_id> "BIOS FlashBack 恢复步骤" --topk 4 --context 2 --json

# 4. 查看库详情/摘要/版本等元数据
$KB get <kb_id> --json
```

`find` 返回 envelope：

```json
{"results": [{"kb_id": "...", "name": "...", "summary": "...", "score": 15.2}],
 "confidence": "high", "reason": null}
```

`query` 返回 envelope：

```json
{"results": [{"text": "...", "chunk_index": 42, "score": 0.0328,
              "kb_id": "...", "name": "...", "vector_similarity": 0.63,
              "context_before": [...], "context_after": [...]}],
 "confidence": "high", "reason": null,
 "kb_meta": {"kb_id": "...", "name": "...", "source_doc": "manual.pdf",
             "doc_version": "v1.2", "imported_at": "...", "kb_updated_at": "..."}}
```

- `score` 是 RRF **排序分数**，不是置信度；confidence 是服务端基于 top1 判定的。`query` 依据 `vector_similarity`（向量余弦相似度）；`find` 依据 FTS 分数。
- `results` **永远返回原始 topk，不做阈值过滤**；`confidence: none` 也可能带有低分结果。不要把 `none` 当成 `results` 为空，更不要把低分结果当成答案。
- `kb_meta` 中的 `source_doc`/`doc_version` 可用来判断文档来源与版本；`find` 不返回 kb_meta，`list` 会带 `source_doc`/`doc_version`/`updated_at`。
- `context>0` 时每个命中带 `context_before`/`context_after`（按 chunk_index 升序，跨命中全局去重但主命中保留）；`context=0` 不输出这些字段。

## 置信度解读

| confidence | 含义 | 你的行动 |
|---|---|---|
| `high` | top1 高于高阈值 | 可以直接依据命中的文本回答；仍需注明来源（库名/来源文档/版本） |
| `low` | 有结果但 top1 低于高阈值、不低于低阈值 | 谨慎回答，明确提示可能不完整；建议换关键词或多轮查询；不要编造缺失步骤 |
| `none` | top1 低于低阈值（或 find 无匹配） | 不要把这些低分结果当答案；明确告知知识库中没有足够相关内容，或先换关键词/确认文档是否已导入 |

阈值由服务端配置（默认是初始估计，需用 `scripts/eval_confidence.py` 实测校准）：

```yaml
confidence:
  query:
    vector_high_threshold: 0.45
    vector_low_threshold: 0.30
  find:
    high_threshold: 8.0
    low_threshold: 3.0
```

### 何时多轮

- 操作步骤常跨块：先把 `--topk` 调大（8–10），或加 `--context 2`。
- 换同义词/型号变体再查；先用 `find` 确认选对库。
- 若结果都是 `none/low`：先尝试不同关键词；仍不行则明确说知识库无足够内容。
- 不要在一轮 `none` 后直接改用训练知识长篇作答；如必须提供通用知识，请明确标注“非来自知识库”。

## 建库流程（收到新文档时）

```bash
# 提交异步建库任务（source 必须是绝对路径或可下载 URL）
$KB import --source-type path \
  --source /absolute/path/manual.pdf \
  --name "ASUS PRIME B650M-K 主板用户手册" \
  --summary "主板布局、接口、BIOS 设置与更新、故障排查" \
  --doc-version "v1.2" \
  --json

# 查询构建状态（building -> ready / pending_summary / failed）
$KB status <kb_id> --json
```

- `summary` 字段**必填但可为空**；为空时构建完成后为 `pending_summary`，需要在 WebUI 补摘要才进入 `ready`（才能被 find/query）。如果只是代用户导入，尽量填写准确摘要。
- `doc_version` 可选；空字符串会归一为 `null`。重复文件（同 file_type+md5）会返回已有 `kb_id`、`duplicate=true`，不会重建或更新元数据。
- 构建由 `kb-web` 的 worker 执行；仅查询可不要求 worker，但 `kb-web` 必须是运行中的。
- 权限边界：**可以**查询、导入、查状态；**不可以**删除知识库、修改 name/summary/doc_version——这些只能在 WebUI 操作（agent 不要绕过）。

## 退出码与错误处理

`--json` 时：正常结果 JSON 在 **stdout**；错误 JSON 在 **stderr**，形如 `{"error": {"code": "...", "message": "..."}}`。

| exit | 含义 | 处理 |
|---|---|---|
| 0 | 成功（`query` /`find` 的 high/low 也是 0；`list` 空数组也是 0） | 正常读取 JSON |
| 1 | 无有效命中（`query`/`find` 的 `confidence:none`；stdout 仍是完整 envelope，可能含低分 results） | 查看 `confidence`/`reason`；不要当作系统错误；按上文换查询或告知无答案 |
| 2 | 错误（参数/配置/服务异常，包含 `NOT_FOUND`/`KB_NOT_READY`/embedding 异常） | 读 stderr 的 error.code，不要编造答案 |

常见错误：

- `NOT_FOUND`：kb_id 不存在或在回收站 → 重新 `list`/`find`；不要猜测 id。
- `KB_NOT_READY`：库仍为 building/pending_summary/failed → `kb status` 查看；等 ready 或告诉用户尚未构建完成。
- `EMBEDDING_FAILED`：embedding 服务不可用 → 告知用户暂时无法检索，稍后重试；不要用训练知识冒充知识库结果。
- 参数错误（`INVALID` 等）：检查命令/`--context` 范围（0–50）/`--doc-version` 类型等。

## 没有答案时的回复模板

> 我在本地知识库中没有找到足够相关的内容来回答这个问题（查询：「{query}」，confidence=none）。
> 你可以：① 换一个更具体的型号/关键词让我再查；② 确认对应的说明书是否已经导入；③ 如果你需要，我也可以按通用知识回答，但那不是来自你的文档。

## 可选：MCP 层

服务还提供 `kb-mcp`（stdio MCP），工具 `kb_import`/`kb_status`/`kb_list`/`kb_find`/`kb_query`/`kb_get`，返回字段与 CLI `--json` 对齐（同样含 confidence、kb_meta、vector_similarity、context 参数）。MCP 是可选薄封装；CLI + 本 skill 是首选接入方式。可用 `kb-mcp --check` 自检配置、embedding、数据目录和 LanceDB。
