# CLI 参考

`kb` 命令行与 MCP 工具覆盖相同的建库/查询功能范围；另有 CLI 专用的 `skill` 安装辅助命令（MCP 不需要）。CLI **不提供**删除、修改 `name`/`summary`/`doc_version`（这些只在 WebUI）。推荐的 agent 接入方式是 CLI + [skills/kb/SKILL.md](../skills/kb/SKILL.md)；MCP 是可选层。

## 基本用法

```bash
# 在仓库根目录（已执行 uv sync）
uv run kb [--config PATH] <command> [options]

# 或直接使用虚拟环境里的入口
.venv/bin/kb [--config PATH] <command> [options]
```

- `--config PATH` 是**全局选项**，写在子命令之前；未指定时依次读取环境变量 `KB_CONFIG` 和默认 `~/.config/kb/config.yaml`。
- 每个子命令都支持 `--json` 输出。
- CLI 不会启动 worker：`import` 提交的任务需要 `kb-web` 服务（使用同一配置/数据目录）来构建。

## 命令总览

| 命令 | 作用 | 主要参数 |
|---|---|---|
| `import` | 提交异步建库任务 | `--source-type path|url --source --name --summary [--keep-source] [--doc-version]` |
| `status` | 查询建库状态 | `kb_id` |
| `list` | 列出所有未删除库（含状态） | 无 |
| `find` | FTS 在 ready 库的 name+summary 中选库 | `query`（必填） |
| `query` | 在指定库中混合检索 | `kb_id query [--topk N] [--context N]` |
| `get` | 查看知识库基本信息 | `kb_id` |
| `skill` | 定位或安装内置 agent skill（`SKILL.md`） | `[--print]` / `[--install DIR]` |

## 退出码与错误

- `0`：成功（`list` 为空返回 0；`query`/`find` 的 confidence 为 high/low 返回 0；`import` 的 `duplicate=true` 返回 0）
- `1`：无有效命中（仅 `query`/`find` 的 `confidence=none`；stdout 仍会输出包含低分 results 的完整 envelope）
- `2`：错误（参数/配置/服务异常，包括 `KBError` 与 argparse 用法错误）
- 人类可读模式下错误输出到 stderr：`错误[CODE]: message`
- `--json` 模式下**正常结果输出到 stdout**，错误输出到 **stderr**：`{"error": {"code": "...", "message": "..."}}`（stdout 是数据通道，stderr 是错误通道）

常见错误码：`INVALID`、`NOT_FOUND`、`KB_NOT_READY`、`UNSUPPORTED_FILE`、`EMBEDDING_FAILED`、`KB_ERROR`。详细含义见 [MCP 文档错误表](MCP.md#7-错误与异常)。

---

## import

提交异步建库任务。

```bash
kb import \
  --source-type path|url \
  --source <绝对路径或URL> \
  --name <名称> \
  --summary <摘要（可为空字符串）> \
  [--keep-source] \
  [--doc-version <文档版本>] \
  [--json]
```

- `--source-type`：`path`（本地文件绝对路径）或 `url`（http/https）
- `--source`：路径**必须为绝对路径**；URL 会被同步下载（大小上限见 `max_download_bytes`）；PDF 支持文本层与扫描件 OCR
- `--name`：必填，非空
- `--summary`：字段必填，允许 `--summary ""`
- `--keep-source`：可选，是否在库目录保存原始文件（默认不保存）
- `--doc-version`：可选文档版本（去首尾空白；空串归一为 `null`；超过 200 字符会截断）

输出（`--json`）：

```json
{
  "kb_id": "20261218_095651_98ebafc7",
  "status": "building",
  "duplicate": false
}
```

- 如果同类型+同 md5 的文档已存在（building/pending_summary/ready），返回 `duplicate: true` 与已有 `kb_id`，不会重建
- 如果 `summary` 为空，构建完成后状态会是 `pending_summary`，需要到 WebUI 补充摘要才可查询
- 提交后不会马上可用，请用 `kb status <kb_id>` 轮询（worker 由 `kb-web` 提供）

人类输出示例：

```
已提交建库：20261218_095651_98ebafc7（status=building）
```

## status

```bash
kb status <kb_id> [--json]
```

人类输出：

```
kb_id: 20261218_095651_98ebafc7
status: ready
created_at: 2026-12-18T09:56:51+08:00
updated_at: 2026-12-18T09:56:51+08:00
completed_at: 2026-12-18T09:56:51+08:00
```

JSON 字段：`kb_id`、`status`、`error`、`created_at`、`updated_at`、`completed_at`。`status` 取值：`building` / `pending_summary` / `ready` / `failed`。

## list

```bash
kb list [--json]
```

列出所有未进回收站的知识库（**包含** `building`、`pending_summary`、`failed`、`ready`）。`--json` 字段：`kb_id`、`name`、`summary`、`status`、`chunk_count`、`source_doc`、`doc_version`、`updated_at`；无库时输出 `[]` 且退出码 0。

人类输出：

```
20261218_095651_98ebafc7  [ready]  测试说明书
    涵盖故障代码E1和清洁保养
```

## find

第一步选库：在 `ready` 库的 `name + summary` 上做 FTS（ngram）。`query` **必填**。

```bash
kb find "洗衣机 故障代码" [--json]
```

人类输出：

```
confidence=high
20261218_095651_98ebafc7  score=8.5265  测试说明书
    涵盖故障代码E1和清洁保养
```

JSON 返回 envelope：`{"results": [{"kb_id","name","summary","score"}], "confidence": "high|low|none", "reason": null|"..."}`。`results` 按 `score` 降序且**不做阈值过滤**；只返回 `ready` 库。无匹配时 `results=[]`、`confidence=none`、退出码 1。

- `confidence` 由 top1 的 FTS 分数与 `confidence.find` 阈值决定
- `find` 不返回 `kb_meta`

> 想看全部库（含构建状态）请用 `kb list`，`kb find` 没有空 query 列全部的用法。

## query

第二步检索：在指定 `ready` 知识库内做向量 + FTS + RRF 混合检索。

```bash
kb query <kb_id> "故障代码 E1" [--topk 5] [--context 2] [--json]
```

- `kb_id`、`query` 必填；`--topk` 默认 5（正整数）
- `--context N`：可选，附带命中块前后**各 N 个**相邻块，N 范围 0–50，默认 0（不输出 context 字段）
- 库状态不是 `ready` → 错误 `KB_NOT_READY`
- embedding 服务不可用 → 错误 `EMBEDDING_FAILED`（不做纯 FTS 降级）

JSON 返回 envelope：

```json
{
  "results": [
    {
      "text": "滚筒洗衣机故障代码E1表示进水超时。请检查进水阀和进水管。",
      "chunk_index": 0,
      "score": 0.0328,
      "kb_id": "20261218_095651_98ebafc7",
      "name": "测试说明书",
      "vector_similarity": 0.5522,
      "context_before": [{"chunk_index": 0, "text": "..."}],
      "context_after": [{"chunk_index": 2, "text": "..."}]
    }
  ],
  "confidence": "high",
  "reason": null,
  "kb_meta": {
    "kb_id": "20261218_095651_98ebafc7",
    "name": "测试说明书",
    "source_doc": "manual.pdf",
    "doc_version": "v1.2",
    "imported_at": "2026-12-18T09:56:51+08:00",
    "kb_updated_at": "2026-12-18T09:56:51+08:00"
  }
}
```

人类输出：

```
confidence=high
[1] chunk_index=0 score=0.0328 vector_similarity=0.5522
滚筒洗衣机故障代码E1表示进水超时。请检查进水阀和进水管。
```

`score` 是 RRF 融合分数，仅用于相对排序，不是概率；`confidence` 基于 top1 的 `vector_similarity`（向量余弦相似度）与 `confidence.query` 阈值判定；`vector_similarity` 始终返回。`confidence:none` 时 results 仍可能包含低分命中，退出码为 1。`context=0` 时不输出 `context_before`/`context_after`；`context>0` 时按 chunk_index 升序，跨命中全局去重但主命中保留。

## get

```bash
kb get <kb_id> [--json]
```

返回基本信息：`kb_id`、`name`、`summary`、`status`、`source_type`、`source_ref`、`source_name`、`file_type`、`file_size`、`chunk_count`、`keep_source`、`created_at`、`updated_at`、`completed_at`、`error`，以及 `doc_version`、`source_doc`、`imported_at`、`kb_updated_at` 等别名（保留原字段名）。

## skill

定位/安装包内置的 `skills/kb/SKILL.md`（不需要配置或服务）：

```bash
kb skill                 # 输出 SKILL.md 的绝对路径
kb skill --print         # 输出 SKILL.md 内容
kb skill --install ~/.hermes/skills/kb   # 复制到 DIR/SKILL.md
kb skill --json          # 结构化输出
```

`--install DIR` 会把 `SKILL.md` 复制到指定目录（不存在会自动创建）；目标 agent 的 skill 根目录因客户端而异，请按实际调整。

## 典型流程

```bash
# 1. 提交
uv run kb import --source-type path --source /abs/manual.pdf \
  --name "XX洗衣机说明书" --summary "故障代码E1-E8与清洁保养"

# 2. 查看状态（worker 需运行）
uv run kb status <kb_id>

# 3. 选库并检索
uv run kb find "故障代码"
uv run kb query <kb_id> "E1 怎么解决" --topk 5
```

补充说明：

- `get`/`status`/`query` 对回收站中的库按不存在处理；回收站只能通过 WebUI 查看/恢复/彻底删除。
- 删除、修改 `name`/`summary`/`doc_version` 请使用 WebUI（见 [WEBUI.md](WEBUI.md)）。
- `query`/`find` 的 `confidence` 阈值在配置的 `confidence` 段；初始值需用 `scripts/eval_confidence.py` 校准。
- CLI 与 MCP 共用同一个配置文件与数据目录；配置路径可通过 `--config` 或 `KB_CONFIG` 指定。
