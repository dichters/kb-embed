# MCP 接入指南

`kb-mcp` 是一个 **stdio** MCP server，把本地知识库的查询/建库能力暴露给任何支持 MCP 的智能体（Claude Code、Cursor、VS Code、Hermes 等）。它不启动网络端口，由客户端按需拉起子进程，通过 stdin/stdout 通信。

> **推荐接入方式：CLI + [skills/kb/SKILL.md](../skills/kb/SKILL.md)**。MCP 是可选的结构化调用层，适合已接入 MCP 的客户端；两条路径共用同一核心服务，返回字段对齐（含 confidence、kb_meta、context 等）。

## 目录

- [1. 它是什么、能做什么](#1-它是什么能做什么)
- [2. 接入前检查清单](#2-接入前检查清单)
- [3. 各客户端配置示例](#3-各客户端配置示例)
- [4. 验证接入是否成功](#4-验证接入是否成功)
- [5. 推荐的工作流](#5-推荐的工作流)
- [6. 工具参考](#6-工具参考)
- [7. 错误与异常](#7-错误与异常)
- [8. 故障排查](#8-故障排查)
- [9. 安全与限制](#9-安全与限制)

---

## 1. 它是什么、能做什么

- **传输**：stdio（本地子进程；不监听端口、不需要网络鉴权）
- **工具**：`kb_import`、`kb_status`、`kb_list`、`kb_find`、`kb_query`、`kb_get`
- **共享存储**：MCP server 通过 `KB_CONFIG` / 默认配置文件访问与 `kb-web` 相同的数据目录（SQLite + LanceDB）
- **异步模型**：`kb_import` 只提交任务；真正的构建由 **`kb-web` 进程里的 worker** 执行。查询、读取、状态查询直接读共享存储
- **权限边界**：MCP 只提供建库 + 查询 + 读取；**不提供删除、不改 `name`/`summary`/`doc_version`**（这些只在 WebUI；`doc_version` 可在 `kb_import` 时传入）
- **不做的事情**：不调用 LLM 生成回答；不直接粘贴文本入库；独立图片文件不直接支持（PDF 扫描件/无文字层由服务端 Indra OCR 自动处理）；`kb_query` 只返回检索到的文本块

> 典型部署：同机运行 `kb-web`（WebUI + worker）和 embedding 服务；MCP 进程由各客户端的对话按需启动。

---

## 2. 接入前检查清单

按顺序确认：

1. **已安装**：PyPI 安装（`uv tool install kb-embed` / `pip install kb-embed`）后使用 `kb-mcp`；源码环境则存在 `.venv/bin/kb-mcp`（执行过 `uv sync`）。
2. **embedding 服务可用**（用户自行提供的 OpenAI-compatible 服务）：
   ```bash
   /ABS/PATH/TO/kb/.venv/bin/kb-mcp --check
   ```
   `kb-mcp --check` 会用一条极小的 embeddings 探针确认服务可达和维度；如果是 PyPI 安装，直接运行 `kb-mcp --check`。
3. **配置文件正确**：
   - 默认路径：`~/.config/kb/config.yaml`
   - 或自定义路径，通过环境变量 `KB_CONFIG` 传给 MCP 子进程
   - **必须与 `kb-web` 使用同一份配置**（尤其是 `data_dir`），否则 MCP 看不到 Web 建的库，或 import 的任务没有 worker 处理
4. **`kb-web` 正在运行**（导入任务需要它的 worker 来构建）：
   ```bash
   systemctl --user status kb-web.service   # 如果部署为服务
   # 或手动运行: uv run kb-web
   ```
5. **MCP 客户端用绝对路径**启动 `.venv/bin/kb-mcp`（不要依赖客户端的当前目录或 PATH）。

> 注意：如果既没有 `~/.config/kb/config.yaml`，客户端也没有传 `KB_CONFIG`，MCP 会使用默认值（数据目录 `~/kb_data`）。这可能导致“看起来连上了但没有数据”，或者误建一个空库目录。**强烈建议显式配置。**

---

## 3. 各客户端配置示例

以下示例中 `/ABS/PATH/TO/kb` 替换成你克隆/部署本项目的绝对路径；`KB_CONFIG` 替换成实际配置文件路径（如果使用默认 `~/.config/kb/config.yaml`，可以省略 `env`）。

### 3.1 通用 stdio JSON（多数客户端通用）

```json
{
  "mcpServers": {
    "local-kb": {
      "command": "/ABS/PATH/TO/kb/.venv/bin/kb-mcp",
      "args": [],
      "env": {
        "KB_CONFIG": "/home/YOUR_USER/.config/kb/config.yaml"
      }
    }
  }
}
```

### 3.2 Hermes

Hermes 自带 MCP 管理命令（具体参数以 `hermes mcp add --help` 为准）：

```bash
hermes mcp add local-kb \
  --command /ABS/PATH/TO/kb/.venv/bin/kb-mcp \
  --env KB_CONFIG=/home/YOUR_USER/.config/kb/config.yaml

# 查看 / 测试
hermes mcp list
hermes mcp test local-kb
```

说明：

- 如果使用默认配置 `~/.config/kb/config.yaml`，可省略 `--env`。
- 如果还需给命令传参数，`--args` 必须放在最后（例如 `--args ...`）。
- 推荐直接用 `.venv/bin/kb-mcp` 绝对路径，而不是 `uv run` / `python3`，避免工作目录和解释器不一致。
- Hermes 作为 systemd 服务运行时，子进程会继承 Hermes 的环境；但 `KB_CONFIG` 通过 `hermes mcp add --env` 写入配置更可靠。

### 3.3 Claude Code

使用 `add-json`（避免命令行参数引号问题）：

```bash
claude mcp add-json local-kb \
  '{"type":"stdio","command":"/ABS/PATH/TO/kb/.venv/bin/kb-mcp","args":[],"env":{"KB_CONFIG":"/home/YOUR_USER/.config/kb/config.yaml"}}'

# 全局生效可加 --scope user；查看：
claude mcp list
```

若不需要 `KB_CONFIG`（默认配置已就绪），也可：

```bash
claude mcp add local-kb -- /ABS/PATH/TO/kb/.venv/bin/kb-mcp
```

### 3.4 Cursor

编辑全局 `~/.cursor/mcp.json` 或项目内 `.cursor/mcp.json`：

```json
{
  "mcpServers": {
    "local-kb": {
      "command": "/ABS/PATH/TO/kb/.venv/bin/kb-mcp",
      "args": [],
      "env": {
        "KB_CONFIG": "/home/YOUR_USER/.config/kb/config.yaml"
      }
    }
  }
}
```

保存后在 Cursor 的 MCP 设置中刷新/重启。

### 3.5 VS Code

项目内 `.vscode/mcp.json`（VS Code 使用顶层 `servers`）：

```json
{
  "servers": {
    "local-kb": {
      "type": "stdio",
      "command": "/ABS/PATH/TO/kb/.venv/bin/kb-mcp",
      "args": [],
      "env": {
        "KB_CONFIG": "/home/YOUR_USER/.config/kb/config.yaml"
      }
    }
  }
}
```

### 3.6 Claude Desktop

编辑 Claude Desktop 的 `claude_desktop_config.json`（路径因系统而异）：

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

加入与其他客户端相同的 `mcpServers` 条目，重启应用。

### 3.7 其他客户端 / 自己写调用

只要支持 stdio MCP，配置命令为 `kb-mcp` 的绝对路径即可；把 `KB_CONFIG` 放进子进程环境。不需要传参数。

---

## 4. 验证接入是否成功

### 方法 A：仓库自带冒烟脚本（推荐先跑这个）

```bash
cd /ABS/PATH/TO/kb

# 默认配置文件在 ~/.config/kb/config.yaml 时：
.venv/bin/python scripts/mcp_smoke.py

# 使用自定义配置：
.venv/bin/python scripts/mcp_smoke.py --config /path/to/config.yaml
```

脚本会真正拉起 `kb-mcp`，执行 MCP 握手、`tools/list` 和一次 `kb_list`。成功输出类似：

```
tools: kb_import, kb_status, kb_list, kb_find, kb_query, kb_get
kb_list result:
[]
```

> 该脚本会访问配置中的数据目录（即使只调用 `kb_list` 也会初始化 SQLite），请确认配置正确。

### 方法 A2：`kb-mcp --check` 自检

```bash
/ABS/PATH/TO/kb/.venv/bin/kb-mcp --check
```

检查配置可加载、embedding 服务可达、数据目录存在且可写、LanceDB/catalog 可打开、各库状态及 ready 库索引；每行一项（✓/✗），全部通过 exit 0，否则 exit 1。正常 MCP 运行时不要传 `--check`。

### 方法 B：在客户端里检查

- 工具列表中应出现上述 6 个工具
- 让 agent 调用 `kb_list`，应返回知识库数组（或空数组）
- Hermes：`hermes mcp list` 能看到 `local-kb`，`hermes mcp test local-kb` 应通过

### 方法 C：直接前台运行看错误

当客户端显示 “server failed to start / no tools” 时，先手动运行：

```bash
/ABS/PATH/TO/kb/.venv/bin/kb-mcp
```

正常时会等待 stdin；若立刻退出，错误日志（stderr）会打印出来。按 Ctrl+C 结束。

---

## 5. 推荐的工作流

### 5.1 先找库：`kb_find` 或 `kb_list`

- **`kb_find(query)`**：第一步选库，`query` 必填，只对 `ready` 库的 `name+summary` 做 FTS，返回 `{results, confidence, reason}` envelope，供模型选择；`confidence` 用 top1 的 FTS 分数判定。
- **`kb_list()`**：列出所有未删除库（含 `building`/`pending_summary`/`failed`/`ready`），带状态；用于发现、查看进度、排查问题。

> `kb_find` 没有“空 query 返回全部”的用法；要全部列表用 `kb_list`。

### 5.2 没有合适的库：`kb_import` + 轮询 `kb_status`

1. 调用 `kb_import(source_type="path"|"url", source=..., name=..., summary=..., keep_source=False, doc_version=None)`
2. 返回 `{"kb_id": "...", "status": "building", "duplicate": false}`
3. 轮询 `kb_status(kb_id)` 直到状态为 `ready` / `pending_summary` / `failed`：
   - `ready` → 可查询
   - `pending_summary` → 已构建完成但 `summary` 为空，**需要用户在 WebUI 补 summary 后才可查询**（MCP 不能改）
   - `failed` → 读取 `error`；同一文件重新导入会产生新 `kb_id`
4. 如果 `duplicate=true`，说明同类型+同 md5 的文档已存在，直接使用返回的 `kb_id`（按其当前状态处理）

### 5.3 查询：`kb_query`

```json
// 参数
{"kb_id": "<kb_id>", "query": "故障代码 E1 怎么解决", "topk": 5, "context": 0}

// 返回（示例）
{
  "results": [
    {
      "text": "滚筒洗衣机故障代码E1表示进水超时。请检查进水阀和进水管。",
      "chunk_index": 0,
      "score": 0.0327,
      "kb_id": "20261218_095651_98ebafc7",
      "name": "测试说明书",
      "vector_similarity": 0.5522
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

- `query` 写成自然语言问题即可，不需要特殊关键词；知识库内部做混合检索。
- `score` 是 RRF 融合的相关度分数（不是概率/置信度），只用于排序参考；`confidence` 基于 top1 的 `vector_similarity`（向量余弦）判定；results **不做阈值过滤**，`confidence=none` 时也可能有低分命中。
- `context` 可选（0–50，默认 0）；>0 时每条 result 带 `context_before`/`context_after`（前后各 N 块，升序，跨命中全局去重但主命中保留）。
- 结果只来自**单个指定库**；跨设备/多文档请先分别在 `kb_find` 中找候选，再对每个候选库调用 `kb_query`。
- 库状态不是 `ready` 会报错 `KB_NOT_READY`。

### 5.4 常见 agent 行为约定

- 回答时引用返回的 `text` 块；`chunk_index` 是文档内顺序号，可用于区分块。
- 不要试图通过 MCP 删除库或改名称/摘要/`doc_version`——会得到工具错误；请在 WebUI 操作（`doc_version` 可在 `kb_import` 时传入）。
- 先看 envelope 的 `confidence`：`none` 不要当作 answer，`low` 需谨慎；`results` 永远保留原始 topk，不等于“没结果”。
- 建库是异步的，不要假设 `kb_import` 返回后立刻可查。
- 同一文件重复导入不会重建（`duplicate=true`）；需要重建时请换文件内容或先在 WebUI 删除/移入回收站（回收站不算去重）。

---

## 6. 工具参考

所有工具直接调用本地核心服务；返回 JSON（MCP 结果内容）。参数名与 CLI 的选项对应。

### `kb_import`

提交异步建库任务。

**参数**

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `source_type` | string | 是 | `"path"`（本地文件绝对路径）或 `"url"`（可下载 URL） |
| `source` | string | 是 | 绝对路径或 http/https URL（PDF 支持文本层与扫描件 OCR） |
| `name` | string | 是 | 知识库名称，不能为空 |
| `summary` | string | 是 | 库摘要；字段必须传，值可为空字符串（空则构建完成后停在 `pending_summary`） |
| `keep_source` | boolean | 否 | 是否在库目录保存原始文件，默认 `false` |
| `doc_version` | string\|null | 否 | 文档版本；空串归一为 `null`；超过 200 字符截断 |

**返回**：`{"kb_id": "…", "status": "building", "duplicate": false}`

**错误**：`INVALID`（参数/路径/URL 问题）、`UNSUPPORTED_FILE`（不支持的文件类型）、URL 下载失败等。

**示例**

```json
// 参数
{
  "source_type": "path",
  "source": "/home/me/manuals/washer.pdf",
  "name": "XX洗衣机说明书",
  "summary": "涵盖安装、洗涤程序、故障代码E1-E8、清洁保养",
  "keep_source": false,
  "doc_version": "v1.2"
}
```

### `kb_status`

查询构建状态。

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `kb_id` | string | 是 | `kb_import` 返回的 id |

**返回**：`kb_id`、`status`（`building`/`pending_summary`/`ready`/`failed`）、`error`、`created_at`、`updated_at`、`completed_at`。

**错误**：`NOT_FOUND`（不存在或在回收站）。

### `kb_list`

列出所有**未进回收站**的知识库（含各状态）。

**参数**：无。

**返回**：`[{"kb_id","name","summary","status","chunk_count","source_doc","doc_version","updated_at"}]`

### `kb_find`

第一步选库：在 `ready` 库的 `name + summary` 上做 FTS（ngram）。

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `query` | string | 是 | 查询词/问题；不能为空 |

**返回**：envelope `{"results": [{"kb_id","name","summary","score"}], "confidence": "high|low|none", "reason": ...}`；按 score 降序，只含 `ready` 库。**results 不过滤**；top1 低于 `confidence.find.low_threshold` 时 confidence=none，但仍返回低分 results（无匹配时 results=[]）。不返回 `kb_meta`。

### `kb_query`

第二步检索：在指定库内做向量 + FTS + RRF 混合检索。

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `kb_id` | string | 是 | 目标库 id |
| `query` | string | 是 | 查询内容 |
| `topk` | int | 否 | 返回条数，默认 `5`；必须为正整数 |
| `context` | int | 否 | 前后各 N 块上下文，0–50，默认 0 |

**返回**：envelope `{"results": [{"text","chunk_index","score","kb_id","name","vector_similarity", ...}], "confidence", "reason", "kb_meta"}`；`confidence` 由 top1 的 `vector_similarity` 与 `confidence.query` 阈值决定；results 不做阈值过滤；`context>0` 时带 `context_before`/`context_after`。

**错误**：`NOT_FOUND`；`KB_NOT_READY`（库不是 ready）；`EMBEDDING_FAILED`（embedding 服务不可用或维度异常）；`INVALID`。

### `kb_get`

读取知识库基本信息。

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `kb_id` | string | 是 | 知识库 id |

**返回字段**：`kb_id`、`name`、`summary`、`status`、`source_type`、`source_ref`、`source_name`、`file_type`、`file_size`、`chunk_count`、`keep_source`、`created_at`、`updated_at`、`completed_at`、`error`，以及 `doc_version`、`source_doc`、`imported_at`、`kb_updated_at` 等别名（保留原字段名）。

---

## 7. 错误与异常

工具失败时，MCP 返回错误结果，并在消息中包含以下错误码（格式由 MCP 客户端展示，通常是 `CODE: message`）：

| code | 含义 | 处理 |
|---|---|---|
| `INVALID` | 参数/输入校验失败（空 query、name 为空、路径不是绝对路径、URL 非 http(s)、topk 非正整数等） | 修正参数 |
| `NOT_FOUND` | kb_id 不存在或在回收站 | 用 `kb_list` 检查 |
| `KB_NOT_READY` | 库不是 `ready`（building/pending_summary/failed 或索引缺失） | 用 `kb_status` 查看；等待或让用户在 WebUI 补 summary；failed 需重新导入 |
| `UNSUPPORTED_FILE` | 文件类型不支持或无法识别 | 仅支持 PDF/HTML/MD/TXT；检查扩展名/内容 |
| `EMBEDDING_FAILED` | embedding 服务不可用/超时/维度不匹配 | 检查 OpenAI-compatible 服务（`POST {embedding.url}/embeddings`）和配置 `embedding.*`；可运行 `kb-mcp --check` |
| `KB_ERROR` | 其他内部错误 | 查看服务端日志/手动运行 kb-mcp 看 stderr |

> 构建阶段失败（如 PDF 无文字、embedding 调用失败）不会在 `kb_import` 时抛出，而是体现在 `kb_status` 的 `status="failed"` 与 `error` 字段中。

---

## 8. 故障排查

### 客户端里看不到 local-kb 的工具

1. 用绝对路径确认 `.venv/bin/kb-mcp` 存在：
   ```bash
   ls -l /ABS/PATH/TO/kb/.venv/bin/kb-mcp
   ```
2. 手动运行看是否立刻报错：
   ```bash
   /ABS/PATH/TO/kb/.venv/bin/kb-mcp
   ```
   （正常会等待 stdin；错误会打印到 stderr。）
3. 检查客户端配置 JSON 语法、路径是否绝对路径、保存后是否重启/刷新客户端。
4. 运行冒烟测试：`scripts/mcp_smoke.py`。

### `kb_import` 返回 `building`，但一直不变

- **`kb-web` 没有运行**，或运行它的配置与 MCP 的 `KB_CONFIG` 指向不同 `data_dir`。
  - 启动/重启 `kb-web`，并确认两边配置一致。
- 查看 `kb_status(kb_id)` 的 `status` 是否为 `failed`（例如源文件被删除、URL 不可访问、embedding 挂了）。
- 看 `kb-web` 日志（`journalctl --user -u kb-web.service -f` 或手动启动终端输出）。

### `kb_list` 一直为空，但 WebUI 里有库

- 典型原因：**配置不一致**。MCP 没用 `KB_CONFIG`，用了默认的 `~/.config/kb/config.yaml`（或默认 `~/kb_data`），而 WebUI 用了别的配置/数据目录。
- 在 MCP 配置里显式传入 `KB_CONFIG` 与 `kb-web` 相同路径；重启客户端/MCP 连接。

### `kb_import` 报路径/URL 错误

- `source_type=path` 必须是**绝对路径**，且 MCP 进程对应的系统用户可读（同机权限问题）。
- `source_type=url` 仅支持 http/https；站点反爬/需要登录/动态渲染可能下载失败或内容不合格（HTML 正文由 trafilatura 提取）。
- 文件类型识别依据扩展名/内容/Content-Type；不支持的类型会返回 `UNSUPPORTED_FILE`。

### `kb_query` 报 `EMBEDDING_FAILED`

- 确认已配置并运行 OpenAI-compatible embedding 服务；运行 `kb-mcp --check` 看探测结果。
- 确认模型维度（默认 512）与配置 `embedding.dim` 一致；embedding 服务未运行时查询**不会降级**为纯 FTS，而是直接报错。
- 旧的 `/health` + `/embed` 自定义协议已移除；请使用 `POST {embedding.url}/embeddings` 的标准接口。

### `KB_NOT_READY` / `pending_summary` 卡住

- `pending_summary` 意味着技术构建完成但 `summary` 为空；MCP 不能修改，需让用户在 WebUI 编辑该库的摘要并保存，随后状态变 `ready`。
- `failed` 不参与去重：确认问题后重新 `kb_import`（会得到新的 `kb_id`）。

### 调用了工具但结果为空 / 无意义

- `kb_find` 只匹配 `ready` 库的 `name+summary`，query 太偏可能无结果；可换更短的 query，或先用 `kb_list` 查看已有哪些库。
- `kb_query` 的返回数量不超过 `topk`；库内容本身可能没有相关文本。

### 工具调用一直不返回

- URL 下载、embedding、建库在 worker 中可能耗时（大文档几分钟）；查询需等待 embedding 服务响应。查看状态与日志确认是否仍在 `building`。

---

## 9. 安全与限制

- **stdio 本地运行**：不需要也不提供网络鉴权；请确保 MCP 客户端与 KB 服务在同一台受信机器/用户下运行。
- **无删除/编辑能力**：MCP 工具集合中没有删除或改 name/summary；破坏性操作只能通过 WebUI（可加 `web.auth` 保护）。
- **路径与 URL**：`path` 读取服务端本地文件；`url` 由服务端主动下载（仅 http/https，有大小上限）。不要把不可信客户端暴露到可读敏感文件的权限环境。
- **文档内容可能包含提示注入**：`kb_query` 返回的是文档原文，agent 应将其视为数据而非指令；知识库本身不调用 LLM。
- **同一套工具可给多个 agent 使用**：共享同一数据目录；导入任务通过 SQLite 去重与任务状态协调。
- **worker 单实例**：当前由 `kb-web` 内的单线程 worker 执行构建；`worker.concurrency` 目前保持为 1。
