# Local KB（本地通用知识库）

基于 **LanceDB 混合检索（向量 + FTS + RRF）** 的本地嵌入式通用知识库：一份文档一个库，两步检索 `find → query`，提供 **CLI / MCP / WebUI** 三件套，不绑定任何特定智能体。**推荐接入方式：CLI + skill（`skills/kb/SKILL.md`），MCP 作为可选的结构化调用层。**

> 设计文档见 [docs/DESIGN.md](docs/DESIGN.md)，切块策略见 [docs/CHUNKING_STRATEGY.md](docs/CHUNKING_STRATEGY.md)。

## 文档索引

| 文档 | 内容 |
|---|---|
| [skills/kb/SKILL.md](skills/kb/SKILL.md) | **agent 首选接入**：YAML frontmatter + CLI 用法、决策/置信度解读/错误处理/建库规程 |
| [docs/MCP.md](docs/MCP.md) | **MCP 接入详解**：各客户端配置、6 个工具参考、调用示例、故障排查 |
| [docs/CLI.md](docs/CLI.md) | CLI 命令、参数、输出、错误码、使用流程 |
| [docs/WEBUI.md](docs/WEBUI.md) | WebUI 使用说明、Web API 接口与 curl 示例、鉴权 |
| [docs/CONFIG.md](docs/CONFIG.md) | 配置项全表、数据目录结构、embedding 服务契约 |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | 安装、构建、systemd 部署、备份、升级、故障排查 |
| [docs/PUBLISHING.md](docs/PUBLISHING.md) | 构建/发布 PyPI 包（kb-embed）、wheel 检查、发布流程 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 模块结构、状态机、存储 schema、权限矩阵、并发与恢复 |
| [docs/DESIGN.md](docs/DESIGN.md) | 设计文档（v2 + v3 agent 产品形态增补） |
| [docs/CHUNKING_STRATEGY.md](docs/CHUNKING_STRATEGY.md) | 两步切块策略 |

## 功能概览

- **按文档分库**：一份文档 = 一个知识库（独立 LanceDB 索引）
- **两步检索**：
  1. `kb_find(query)`：仅对 `ready` 库的 `name + summary` 做 FTS（ngram）选库，`query` 必填
  2. `kb_query(kb_id, query, topk)`：在选定库内做向量 + FTS + RRF 混合检索
- **置信度与上下文**：`find`/`query` 返回带 `confidence`（high/low/none）的 envelope，`query` 额外返回 `vector_similarity`；支持 `context` 附带相邻块；results 始终保留原始 topk，不做阈值过滤
- **来源元数据**：`doc_version` 可在 import 时填写、在 WebUI 编辑；`get`/`list`/`query` 提供 source_doc、imported_at、kb_updated_at 等别名
- **异步建库**：`import` 立即返回 `kb_id`；后台 worker 执行提取 → 切块 → embedding → 建索引
- **状态机**：`building` → `ready`（已有 summary）或 `pending_summary`（summary 为空）→ 后续可在 WebUI 补 summary 后转 `ready`；失败为 `failed`
- **去重**：文件类型 + md5；`building` / `pending_summary` / `ready` 视为已存在；`failed` 与回收站不算
- **支持格式**：PDF（文本层优先 pypdfium2 → `pdftotext` → `pypdf`；扫描件/无文字层自动走 CPU 的 **Indra OCR**）、HTML（trafilatura）、Markdown、TXT
- **输入来源**：本地文件**绝对路径**、可下载 URL；WebUI 支持上传文件或填 URL；不接受直接粘贴正文
- **权限边界**：删除、修改 `name` / `summary` / `doc_version` 仅限 WebUI；CLI/MCP 只负责建库、查状态、读取、检索
- **回收站**：删除后进回收站，可恢复或彻底删除
- **不调用 LLM**：知识库本身不生成摘要；`summary` 由调用方（agent 或 WebUI 用户）提供

## 快速开始

### 从 PyPI 安装（agent/用户推荐）

```bash
uv tool install kb-embed
# 或：pip install kb-embed

kb --help
kb skill --install ~/.hermes/skills/kb   # 把内置 SKILL.md 安装到目标 agent 的 skill 目录

# 配置 ~/.config/kb/config.yaml（data_dir 与 embedding 段）后启动 WebUI + worker
kb-web
```

- 包名：`kb-embed`；提供的命令：`kb`、`kb-mcp`、`kb-web`
- **embedding 服务由用户自行提供**（OpenAI-compatible `/embeddings`），在 `~/.config/kb/config.yaml` 的 `embedding` 段配置；详见 [docs/CONFIG.md](docs/CONFIG.md)
- `kb-web` 是 WebUI + 后台 worker；建库（`import`）时保持它运行
- 首次 OCR 仍会从 HuggingFace 下载 Indra 模型（约 110MB，可用 `ocr.model_dir` 指定本地模型）

### 0. 前置条件

- Python 3.10+ 与 [`uv`](https://docs.astral.sh/uv/)
- Node.js 18+（仅构建 Web 前端需要；已构建的 `web/dist` 可直接使用）
- 自行提供的 **OpenAI-compatible embedding 服务**，配置在 `embedding.url`/`model`/`dim`；默认配置指向 `http://127.0.0.1:8000/v1`、`bge-small-zh-v1.5`、dim=512（按你的实际服务修改）
  - 调用 `POST {embedding.url}/embeddings`，请求 `{"model": ..., "input": [...]}`，响应 `data[].embedding`
  - 模型需要指令前缀时，在 `embedding.query_prefix` / `embedding.passage_prefix` 配置
- 扫描件 PDF OCR 使用 [Indra OCR](https://github.com/datalab-to/indra)（`uv sync` 已安装，CPU 运行，不占 NPU）；首次 OCR 会自动下载约 110MB 模型到 HuggingFace 缓存，也可以用配置 `ocr.model_dir` 指向本地模型目录

### 1. 安装依赖并构建前端

```bash
cd /path/to/kb-embed

uv sync

cd web
npm install
npm run build
cd ..
# 如果是发布/打包，需要把构建产物同步到包内资源目录（见 docs/PUBLISHING.md）
rm -rf src/kb/web_dist && cp -r web/dist src/kb/web_dist
```

> 如果使用受限环境，可把缓存放到可写目录，例如：

```bash
export UV_CACHE_DIR="$PWD/.cache/uv"
export npm_config_cache="$PWD/.npm"
```

### 2. 配置

```bash
mkdir -p ~/.config/kb
cp config.example.yaml ~/.config/kb/config.yaml
```

至少按需修改 `data_dir`、`embedding.url`、`embedding.model`、`embedding.dim`、`web.host/port`；详见 [docs/CONFIG.md](docs/CONFIG.md)。也可以用环境变量 `KB_CONFIG` 指定其他配置文件。

### 3. 启动 WebUI + 后台 worker

```bash
uv run kb-web
```

默认监听 `http://127.0.0.1:8080`。CLI/MCP 的 `import` 只负责提交任务，**真正构建由 Web 服务的 worker 执行**，请保持它运行。

### 4. 使用 CLI

```bash
uv run kb import --source-type path --source /abs/path/manual.pdf \
  --name "XX洗衣机说明书" --summary "涵盖安装、故障代码E1-E8、清洁保养"
uv run kb status <kb_id>
uv run kb list
uv run kb find "洗衣机 故障代码"
uv run kb query <kb_id> "E1 怎么解决" --topk 5
```

详细命令见 [docs/CLI.md](docs/CLI.md)。

### 5. 接入 MCP 客户端

MCP server 是 stdio 传输；从 PyPI 安装后可直接用 `kb-mcp` 命令，源码环境则用 `.venv/bin/kb-mcp`（等价于 `.venv/bin/python -m kb.mcp_server`）。最常见配置：

```json
{
  "mcpServers": {
    "local-kb": {
      "command": "kb-mcp",
      "args": [],
      "env": {
        "KB_CONFIG": "/home/YOUR_USER/.config/kb/config.yaml"
      }
    }
  }
}
```

如果配置文件在默认位置 `~/.config/kb/config.yaml`，`env` 可以省略；否则**必须**传入 `KB_CONFIG`，并确保与 `kb-web` 使用同一个配置/数据目录。

**各客户端配置、完整工具参考、调用示例、故障排查见 [docs/MCP.md](docs/MCP.md)。** 快速自检：

```bash
.venv/bin/python scripts/mcp_smoke.py
# 或指定配置：
.venv/bin/python scripts/mcp_smoke.py --config ~/.config/kb/config.yaml
```

## 目录结构

```
kb/
├── src/kb/                 # Python 核心 + 接口
│   ├── config.py           # 配置加载
│   ├── db.py               # SQLite 元数据（唯一数据源）
│   ├── chunking.py         # 两步切块 two-step-overlap-v2
│   ├── extract.py          # PDF/HTML/MD/TXT 提取 + URL 下载
│   ├── ocr.py              # Indra OCR 集成（扫描件 PDF，CPU）
│   ├── embedding.py        # OpenAI-compatible embeddings 客户端
│   ├── vectorstore.py      # LanceDB chunks 索引 + catalog FTS
│   ├── worker.py           # 异步构建 worker
│   ├── service.py          # 核心业务操作
│   ├── cli.py              # kb 命令
│   ├── mcp_server.py       # kb-mcp (stdio MCP)
│   └── webapp.py           # FastAPI + WebUI 静态托管 + worker 宿主
├── web/                    # Vue 3 + Vite 前端
├── tests/                  # pytest 测试
├── scripts/mcp_smoke.py    # MCP 连通性自检
├── scripts/eval_confidence.py # 用真实/无关查询校准 confidence 阈值
├── skills/kb/SKILL.md      # agent CLI 使用 skill（首选接入方式）
├── deploy/kb-web.service   # systemd 用户服务示例
├── docs/                   # 详细文档
├── config.example.yaml
├── pyproject.toml / uv.lock
└── README.md
```

## 数据目录

默认 `~/kb_data`（可配置）：

```
~/kb_data/
├── meta.db               # SQLite（状态/元数据/去重）
├── catalog.lance/        # 第一步 find 的 FTS 目录索引
├── .trash/<kb_id>/       # 回收站
├── .staging/             # URL 下载 / Web 上传临时文件
├── .tmp/<kb_id>/         # 构建中的临时索引
└── <kb_id>/
    ├── index.lance/      # LanceDB chunks 表 + ngram FTS 索引
    └── source.<ext>      # 可选：keep_source=true 时的原始文件
```

## 测试

```bash
uv run pytest -q
```

当前测试覆盖：切块规则、状态流转、去重、空摘要、失败与重试、回收站、中断恢复、URL 导入、HTML/PDF 提取、OCR 回退、confidence 阈值、context 扩展、doc_version/元数据别名、OpenAI-compatible embedding 客户端、CLI 退出码/skill、Web API 与鉴权等（当前 48 passed）。

## 关键行为速览

- **ID**：由系统生成 `yyyymmdd_hhmmss_<8位随机>`，不可指定/修改；`name` 可改（仅 WebUI）
- **`summary` 字段必填但可为空**；为空时停在 `pending_summary`，WebUI 补上后变 `ready`；`ready` 的库清空摘要会退回 `pending_summary`
- **导入参数**：`source_type`（path/url）、`source`、`name`（必填非空）、`summary`（字段必填）、`keep_source`（默认 false）
- **去重命中**返回已有 `kb_id`（`duplicate=true`），不重建
- **失败库**不参与去重，再次导入同文件会新建库
- **查询限制**：`find` / `query` 只能看到 `ready` 库；`list` 返回全部未删除库（含各状态）
- **embedding 不可用**时 `query` 直接报错，不做纯 FTS 降级
- **PDF OCR**：默认 `ocr.mode: fallback`，仅当 PDF 文本层为空/过短时调用 Indra OCR；可设 `ocr.enabled: false` 关闭或 `ocr.mode: always` 全部走 Indra；OCR 模型首次使用下载并缓存（见 [CONFIG.md](docs/CONFIG.md)）
- **confidence**：`query` 用 top1 向量余弦相似度 gate（0.45/0.30 初始值，需实测校准）；`find` 用 top1 FTS 分数 gate（8/3 初始值）；`results` 永远返回原始 topk，`confidence:none` 可能仍有低分结果
- **退出码**：0 成功；1 无有效命中（query/find 的 confidence=none）；2 错误；`--json` 错误 JSON 输出到 stderr
- **context**：`kb query --context N` / MCP `kb_query(context=N)`，N=前后各 1..50 块，跨命中全局去重但主命中保留；默认 0 不输出 context 字段
- **CLI / MCP 不提供删除与编辑**；这些操作只在 WebUI

更详细的模块、状态机与存储说明见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 与 [docs/DESIGN.md](docs/DESIGN.md)。
