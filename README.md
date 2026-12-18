# Local KB（本地通用知识库）

基于 **LanceDB 混合检索（向量 + FTS + RRF）** 的本地嵌入式通用知识库，设计见
`/home/dichters/.dsh/im/KB_DESIGN_v2.md`。通用、不绑定具体 agent；任何智能体都可
通过 MCP（stdio）或 CLI 调用，WebUI 负责管理。

## 功能概览

- 一份文档 = 一个知识库（按文档分库）
- 两步检索：`find(query)` 只对 ready 库的 name+summary 做 FTS 选库 → `query(kb_id, query, topk)` 单库混合检索
- 异步建库：`import` 立即返回 `kb_id`；后台 worker 负责提取/切块/embedding/建索引
- 状态：`building` → `ready`（已有 summary）或 `pending_summary`（summary 为空）→ `ready`；失败为 `failed`
- 去重：文件类型 + md5；`building`/`pending_summary`/`ready` 视为已存在；`failed`/回收站不算
- 删除、修改 name/summary 仅 WebUI；CLI/MCP 只负责建库、查询、读取
- 支持 PDF / HTML / Markdown / TXT；输入来源为本地绝对路径或可下载 URL；不接受直接文本
- 回收站：删除后进回收站，可恢复或彻底删除

## 目录

```
kb/
├── pyproject.toml          # uv 项目
├── config.example.yaml
├── src/kb/
│   ├── config.py           # 配置加载
│   ├── db.py               # SQLite 元数据（唯一数据源）
│   ├── chunking.py         # 两步切块 two-step-overlap-v2
│   ├── extract.py          # PDF/HTML/MD/TXT 提取 + URL 下载
│   ├── embedding.py        # bge embedding 服务客户端
│   ├── vectorstore.py      # LanceDB chunks 索引 + catalog FTS
│   ├── worker.py           # 异步构建 worker
│   ├── service.py          # 核心业务操作
│   ├── cli.py              # kb 命令
│   ├── mcp_server.py       # MCP stdio server
│   └── webapp.py           # FastAPI + WebUI 静态文件 + worker 宿主
├── web/                    # Vue 3 + Vite 前端
├── tests/
└── README.md
```

## 环境要求

- Python 3.10+（使用 `uv` 管理虚拟环境）
- `uv`（已安装）
- 运行中的 embedding 服务：默认 `http://127.0.0.1:8000`（现有 `bge-embedding.service`，bge-small-zh-v1.5，dim=512）
  - `POST /embed` 接受 `{"texts": [...], "type": "query"|"passage"}`，单次最多 64 条
- PDF 提取首选 `pypdfium2`（pip 安装、纯 CPU、PDFium）；异常时回退 `pdftotext`（若系统安装）和 `pypdf`
- Node.js 18+（构建 Web 前端需要；当前机器为 Node 24）

## 安装与构建

```bash
cd ~/shared_workspace/kb
uv sync          # 创建 .venv 并安装依赖（含本项目可编辑安装）
cd web
npm install
npm run build    # 产物在 web/dist，FastAPI 会直接托管
```

> 如果使用受限环境，注意把 uv/npm 缓存也放到可写目录，例如：
> `export UV_CACHE_DIR=~/shared_workspace/.cache/uv`、`npm_config_cache=~/shared_workspace/.npm`。

## 配置

复制 `config.example.yaml` 到 `~/.config/kb/config.yaml` 修改；也可用 `--config <路径>`
或环境变量 `KB_CONFIG` 指定。主要配置项：`data_dir`、`embedding.*`、`web.*`、
`worker.*`、`chunking.*`。Web 监听地址/端口和访问令牌都由配置文件决定。

默认数据目录 `~/kb_data`：

```
~/kb_data/
├── meta.db               # SQLite（元数据/状态/去重唯一数据源）
├── catalog.lance/        # 第一步 find 的 FTS 目录索引
├── .trash/<kb_id>/       # 回收站
├── .staging/             # URL 下载 / Web 上传的临时文件
├── .tmp/<kb_id>/         # 构建中的临时索引目录
└── <kb_id>/
    ├── index.lance/      # LanceDB 库，表 chunks（chunk_index/vector/text，含 ngram FTS 索引）
    └── source.<ext>      # 可选：原始文件（keep_source=true）
```

## 运行

### 启动 WebUI + 后台 worker

```bash
cd ~/shared_workspace/kb
uv run kb-web
# 等价于 kb-web 入口：按配置文件监听（默认 127.0.0.1:8080）
```

> CLI/MCP 的 `import` 只写任务记录；**真正构建由 Web 服务的后台 worker 执行**。
> 请保持 `kb-web` 运行。服务重启时遗留的 `building` 任务会标记为 `failed`。

### 部署为 systemd 用户服务

仓库里提供了示例 `deploy/kb-web.service`（按实际路径/配置修改）：

```bash
cp /home/dichters/shared_workspace/kb/deploy/kb-web.service ~/.config/systemd/user/kb-web.service
systemctl --user daemon-reload
systemctl --user enable --now kb-web.service
systemctl --user status kb-web.service
```

`KB_CONFIG` 指向的配置文件默认是 `~/.config/kb/config.yaml`；服务依赖运行中的
`bge-embedding.service`。

### CLI

CLI 与 MCP 使用同一套参数名（`--json` 可用于程序处理）：

```bash
# 提交建库任务（返回 kb_id）
uv run kb import --source-type path --source /abs/path/manual.pdf \
  --name "XX洗衣机说明书" --summary "涵盖安装、故障代码E1-E8、清洁保养"

# 用 URL
uv run kb import --source-type url --source https://example.com/manual.pdf \
  --name "XX说明书" --summary ""

# 查询状态 / 列表 / 详情
uv run kb status <kb_id>
uv run kb list
uv run kb get <kb_id>

# 两步检索
uv run kb find "洗衣机 故障代码"
uv run kb query <kb_id> "故障代码 E1 怎么解决" --topk 5
```

`summary` 字段必填，但可为空字符串 `--summary ""`；空 summary 的库会停在
`pending_summary`，可在 WebUI 补上后变 `ready`。CLI 不提供删除/改 name/summary。

### MCP（stdio）

`kb-mcp` 是 stdio MCP server，向任意 MCP 客户端提供以下工具：

| 工具 | 说明 |
|---|---|
| `kb_import(source_type, source, name, summary, keep_source=False)` | 提交异步建库，返回 `{kb_id,status,duplicate}` |
| `kb_status(kb_id)` | 构建状态/错误 |
| `kb_list()` | 全部未删除库（含 building/pending_summary/failed） |
| `kb_find(query)` | FTS 选库（仅 ready 库） |
| `kb_query(kb_id, query, topk=5)` | 单库混合检索 |
| `kb_get(kb_id)` | 基本信息 |

MCP 客户端配置示例（以 Hermes/通用 MCP 配置为准）：

```json
{
  "mcpServers": {
    "local-kb": {
      "command": "/home/dichters/shared_workspace/kb/.venv/bin/kb-mcp",
      "args": []
    }
  }
}
```

MCP/CLI 都需要 `KB_CONFIG` 或默认配置文件指向同一个数据目录。

### Web API 摘要

除 `/api/health` 外，Web 接口均受 `web.auth` 控制（启用时需 `X-KB-Token` 或
`Authorization: Bearer <token>` 请求头）：

- `GET /api/kbs`、`GET /api/kbs/{kb_id}`
- `POST /api/kbs/import`（multipart：`name`、`summary`、`keep_source`，以及 `file` 或 `url`）
- `PATCH /api/kbs/{kb_id}`（`name`/`summary`，WebUI 专用）
- `DELETE /api/kbs/{kb_id}`（移入回收站）
- `GET /api/trash`、`POST /api/trash/{kb_id}/restore`、`DELETE /api/trash/{kb_id}`
- `POST /api/query`（`kb_id`、`query`、`topk`）

## 测试

```bash
cd ~/shared_workspace/kb
uv run pytest -q
```

## 已知说明

- **切块策略**：`two-step-overlap-v2`（第一步短句粘连到不超过 `first_max=20`；第二步累加首次超过 `window=120` 才停止，故块长可能略大于 120，最大约 139）。参数可在配置 `chunking` 中调整；已有库不会自动重建，换参数需要重新导入。
- **embedding 不可用**：查询直接报错，不做纯 FTS 降级。
- **PDF**：首选 `pypdfium2`（PDFium，纯 CPU、pip 安装、Apache/BSD 许可）；若失败再依次回退 `pdftotext -layout`（系统装了 poppler 时）和 `pypdf`。扫描版 PDF 抽不到文字会失败并提示不支持 OCR。
- **文本**：Markdown/TXT 直接读取；HTML 使用 trafilatura 提取正文。
- **回收站**：`building` 库被删除时任务会立即标记 failed 并移入回收站；恢复后仍需重新导入（避免半成品）。
- **目录权限**：数据目录包含原文（若 keep_source）和知识库内容，建议 0700 并自行备份 `~/kb_data`。
