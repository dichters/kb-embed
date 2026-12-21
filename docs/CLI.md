# CLI 参考

`kb` 命令行与 MCP 工具覆盖相同的功能范围：建库、查状态、读取、检索。CLI **不提供**删除、修改 `name`/`summary`（这些只在 WebUI）。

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
| `import` | 提交异步建库任务 | `--source-type path|url --source --name --summary [--keep-source]` |
| `status` | 查询建库状态 | `kb_id` |
| `list` | 列出所有未删除库（含状态） | 无 |
| `find` | FTS 在 ready 库的 name+summary 中选库 | `query`（必填） |
| `query` | 在指定库中混合检索 | `kb_id query [--topk N]` |
| `get` | 查看知识库基本信息 | `kb_id` |

## 退出码与错误

- `0`：成功
- `1`：业务错误（`KBError`）
- `2`：命令行用法错误（argparse）
- 人类可读模式下错误输出到 stderr：`错误[CODE]: message`
- `--json` 模式下错误输出到 stdout：`{"error": {"code": "...", "message": "..."}}`（脚本处理时请检查退出码）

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
  [--json]
```

- `--source-type`：`path`（本地文件绝对路径）或 `url`（http/https）
- `--source`：路径**必须为绝对路径**；URL 会被同步下载（大小上限见 `max_download_bytes`）；PDF 支持文本层与扫描件 OCR
- `--name`：必填，非空
- `--summary`：字段必填，允许 `--summary ""`
- `--keep-source`：可选，是否在库目录保存原始文件（默认不保存）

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

列出所有未进回收站的知识库（**包含** `building`、`pending_summary`、`failed`、`ready`）。字段：`kb_id`、`name`、`summary`、`status`。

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
20261218_095651_98ebafc7  score=1.4384  测试说明书
    涵盖故障代码E1和清洁保养
```

JSON 返回：`[{"kb_id","name","summary","score"}]`，按 `score` 降序；无匹配返回 `[]`。只返回 `ready` 库。

> 想看全部库（含构建状态）请用 `kb list`，`kb find` 没有空 query 列全部的用法。

## query

第二步检索：在指定 `ready` 知识库内做向量 + FTS + RRF 混合检索。

```bash
kb query <kb_id> "故障代码 E1" [--topk 5] [--json]
```

- `kb_id`、`query` 必填；`--topk` 默认 5（正整数）
- 库状态不是 `ready` → 错误 `KB_NOT_READY`
- embedding 服务不可用 → 错误 `EMBEDDING_FAILED`（不做纯 FTS 降级）

JSON 返回：

```json
[
  {
    "text": "滚筒洗衣机故障代码E1表示进水超时。请检查进水阀和进水管。",
    "chunk_index": 0,
    "score": 0.0328,
    "kb_id": "20261218_095651_98ebafc7",
    "name": "测试说明书"
  }
]
```

人类输出：

```
[1] chunk_index=0 score=0.0328
滚筒洗衣机故障代码E1表示进水超时。请检查进水阀和进水管。
```

`score` 是 RRF 融合分数，仅用于相对排序，不是概率。

## get

```bash
kb get <kb_id> [--json]
```

返回基本信息：`kb_id`、`name`、`summary`、`status`、`source_type`、`source_ref`、`source_name`、`file_type`、`file_size`、`chunk_count`、`keep_source`、`created_at`、`updated_at`、`completed_at`、`error`。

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
- 删除、修改 `name`/`summary` 请使用 WebUI（见 [WEBUI.md](WEBUI.md)）。
- CLI 与 MCP 共用同一个配置文件与数据目录；配置路径可通过 `--config` 或 `KB_CONFIG` 指定。
