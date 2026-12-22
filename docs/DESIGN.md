# 本地知识库系统设计 v2（通用型 · LanceDB 混合检索）

> 修订日期：2026-12-17
> 基于初版 `KB_DESIGN.md` + 本轮 clarify 决策 + 评审修正
> 切块策略详见 [`docs/CHUNKING_STRATEGY.md`](CHUNKING_STRATEGY.md)

---

## 0. 与初版的主要变化（速览）

| 项 | 初版 | 本版 |
|---|---|---|
| 定位 | 家电说明书知识库 | **通用**本地知识库工具；无设备/型号等垂直字段 |
| id | slug（可人工指定） | 系统自动生成 `yyyymmdd_hhmmss_<8位随机>`，不可指定/修改 |
| 检索入口 | 直接 query，跨库可选 | **两步**：`find(query)` 只走 FTS 选库 → `query(kb_id, query)` 单库混合检索；另提供 `list` |
| 摘要生成 | 后端调 LLM 自动生成 | **调用方传入**；后端不调 LLM |
| 建库 | 同步 CLI | **异步任务**，`import` 返回 `kb_id`，由常驻 worker 执行；支持状态 |
| 状态 | 无 | `building` → `ready`（已有 summary）或 `building` → `pending_summary` → `ready`（summary 为空）；出错 `failed`；回收站 |
| 输入 | CLI/WebUI，本地文件 | agent（MCP/CLI）+ WebUI（上传/URL）；文件来源支持**本地绝对路径 / 可下载 URL**；不接受直接文本 |
| 权限 | MCP 可改可删 | **删除、改 name、改 summary 仅 WebUI**；agent/CLI 只做查询/建库/读状态 |
| 溯源 | 无页码/段落 | 不存页码、自然段号；只保留 `chunk_index` |
| 去重 | 仅记录 hash | 文件类型+md5；`building`/`pending_summary`/`ready` 视为已存在 |
| 元数据 | registry.json + meta.json + summary.md 三处 | SQLite 单库单一数据源 |
| 存储结构 | “每文档独立库”与 `db.open_table(doc_slug)` 混用 | 明确：每库一个 LanceDB 目录、固定表名 `chunks` |

### 已确认不做的（一期边界）

- 独立图片文件（png/jpg 等）暂不直接支持；**PDF 扫描件/无文字层由 Indra OCR（CPU）自动处理**（2026-12-21 新增）
- 不做直接粘贴正文输入
- 不做跨库检索（两步检索替代）
- 检索不做降级（embedding 不可用即报错）
- WebUI 暂不提供详情之外的额外功能（chunk 浏览、进度百分比等）——后续可加
- 不提供 `failed` 库的重试（再次 import 会新建库）

---

## 1. 定位

一个**本地、嵌入式、通用**的知识库系统：用户/agent 提交文档文件，系统异步建库；之后任何智能体可通过统一接口选库、检索。

- 不绑定 Hermes，任何 agent 可接入（MCP stdio / CLI）。
- 文档模型是通用的：库 = 一份文档，只有名称、摘要、来源、构建信息等通用字段。
- 知识库本身不调用 LLM；摘要由调用方（agent / WebUI 用户）提供。
- 三件套：**CLI、MCP、WebUI**。CLI 与 MCP 的能力和参数保持一致；WebUI 是唯一的修改/管理入口。

---

## 2. 总体架构

```
                    ┌──────────────────────────────┐
  agent (MCP stdio) │   kb core (Python 包)         │      浏览器
  CLI (人/脚本) ───▶ │  SQLite 元数据 · LanceDB读写   │ ◀─── WebUI (FastAPI)
                    │  文本提取 · 切块 · embedding客户端│
                    └──────────────┬───────────────┘
                                   │
                      ┌────────────▼─────────────┐
   kb-service（systemd │  任务队列 worker          │
   user 服务，常驻）    │  building → ready 或        │
                      │            → ready / failed │
                      └────────────┬─────────────┘
                                   │
                ┌──────────────────┼───────────────────┐
                ▼                  ▼                   ▼
   OpenAI-compatible embedding 服务   LanceDB 每库索引    SQLite meta.db
       (127.0.0.1:8000)     ~/kb_data/<kb_id>/    （元数据/状态/去重）
```

- **核心包**：实现所有读写、提取、切块、embedding 调用；CLI / MCP / WebUI 共用它，避免逻辑分叉。
- **常驻 kb-service**：提供 WebUI，并运行后台 worker 执行异步建库。CLI/MCP 的 `import` 只向队列写入任务记录；**构建由 kb-service 的 worker 执行**（服务需在运行；也可用专门的 worker 子命令前台启动）。
- **读操作**（status/list/find/query/get）CLI/MCP 可直接读 SQLite/LanceDB，不依赖 worker 存活。
- **MCP 传输**：stdio（本地子进程，不开放网络端口）。WebUI 的监听地址与认证由后端配置文件决定。

> 注：数据库并发以 SQLite 事务 + 文件锁处理；建库在临时目录完成并原子替换；同一份文件并发 import 由唯一索引兜底（第二个请求返回已存在的 kb_id）。

---

## 3. 存储布局

数据目录默认 `~/kb_data`，可配置（配置项 `data_dir`）。

```
~/kb_data/
├── meta.db                     # SQLite：元数据/状态/去重（唯一数据源）
├── catalog.lance/              # 全局目录 FTS 索引（ready 库的 name+summary）
├── .tmp/                       # 构建中的临时目录（失败/中断后清理）
├── .trash/                     # 回收站（移动整个库目录）
│   └── <kb_id>-<timestamp>/
└── <kb_id>/                    # 单库目录
    ├── index.lance/            # LanceDB 库；固定表名 chunks
    └── source.<ext>            # 可选：原始文件（keep_source=true）
```

### 3.1 `kb` 表（SQLite，元数据唯一来源）

```sql
CREATE TABLE kb (
  kb_id          TEXT PRIMARY KEY,          -- yyyymmdd_hhmmss_<8位随机>
  name           TEXT NOT NULL,             -- 必填，可改（仅 WebUI）
  summary        TEXT NOT NULL DEFAULT '',  -- 字段必填，值可为空
  status         TEXT NOT NULL CHECK(status IN ('building','pending_summary','ready','failed')),
  error          TEXT,                      -- failed 时的错误信息
  source_type    TEXT NOT NULL,             -- 'path' | 'url'
  source_ref     TEXT NOT NULL,             -- 绝对路径 或 URL
  source_name    TEXT,                      -- 原文件名 / URL 末段
  file_type      TEXT NOT NULL,             -- pdf | html | md | txt
  file_md5       TEXT NOT NULL,             -- 原文件字节的 md5
  file_size      INTEGER,
  keep_source    INTEGER NOT NULL DEFAULT 0,
  chunk_count    INTEGER,
  chunk_strategy TEXT NOT NULL DEFAULT 'two-step-overlap-v2',
  embedding_model TEXT,
  embedding_dim  INTEGER,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  completed_at   TEXT,
  trashed_at     TEXT                       -- 非空表示在回收站
);

-- 去重：未删除且非 failed 的同类型同 md5 文档只允许存在一份
CREATE UNIQUE INDEX kb_dedupe ON kb(file_type, file_md5)
  WHERE trashed_at IS NULL AND status IN ('building','pending_summary','ready');
```

说明：
- **没有** device、model、页码、自然段号、registry.json、独立的 meta.json、summary.md。WebUI 的摘要编辑直接写 `kb.summary`。
- 回收站只把 `trashed_at` 置为时间戳，并移动库目录；记录保留以便恢复。彻底删除 = 删目录 + 删行。
- 每次 name/summary 变更、状态变更，同步刷新 `catalog.lance`（见 3.3）。

### 3.2 `chunks` 表（每库一个 LanceDB 库，固定表名 `chunks`）

| 字段 | 类型 | 说明 |
|---|---|---|
| `chunk_index` | int32 | 文档内顺序号（从 0 开始），唯一保留的定位字段 |
| `vector` | fixed-size list\<float32>[dim] | 用户配置的 embedding 服务输出 |
| `text` | string | chunk 文本 |

- 向量检索：**不建向量索引**（FLAT/精确暴力检索）。几万条内延迟与精度可接受；若未来规模变大再评估。
- FTS 索引：在 `text` 上建 ngram 分词全文索引（`base_tokenizer="ngram"`，具体 API 以锁定的 lancedb 版本为准）。
- 入库顺序：先写 SQLite 记录（building）→ worker 在 `.tmp/<kb_id>/` 建库并建索引 → 成功后原子重命名到 `~/kb_data/<kb_id>/` → 更新状态。

### 3.3 `catalog.lance`（第一步 find 的 FTS 索引）

- 表字段：`kb_id`、`name`、`summary`；仅收录 `status='ready'` 且未进回收站的库。
- 在 `name` 和 `summary` 上做 FTS（ngram）；`find` 只查这里，所以**未完成/失败/回收站的库天然查不到**。
- 以下事件同步更新：建库完成 → `ready`；WebUI 改 name/summary；`ready` 被清空 summary 回退 `pending_summary`；删除/恢复/彻底删除；回滚状态。SQLite 事务提交后同步，允许重建（可用 SQLite 数据全量重建 catalog）。

---

## 4. 建库（import）与状态机

状态机：

```
building ──(构建成功且 summary 非空)──▶ ready
   │
   └──(构建成功且 summary 为空)──▶ pending_summary ──(WebUI 补 summary)──▶ ready
   │
   └──(任意构建步骤失败)──▶ failed
```

- `pending_summary` **不是必经状态**：只要构建完成时 `summary` 非空，**从 `building` 直接进入 `ready`**，不经过 `pending_summary`。
- 仅当构建完成时 `summary` 为空，才进入 `pending_summary`；待 WebUI 补上摘要后转 `ready`。
- 任意未进回收站的状态都可以经 WebUI 删除进入回收站（`trashed_at` 非空），恢复时回到原状态；回收站不参与 find/query/去重。

### 4.1 输入

`import` 的参数（CLI 与 MCP 一致）：

| 参数 | 必填 | 说明 |
|---|---|---|
| `source_type` | 是 | `path`（本地文件绝对路径）或 `url`（可下载 URL） |
| `source` | 是 | 绝对路径或 URL |
| `name` | 是 | 知识库名称 |
| `summary` | 是 | 字段必须提供，值可空字符串 |
| `keep_source` | 否 | 是否在库目录保存原始文件，默认 `false` |

- **只接受文件**：不接受直接粘贴正文、不接受通过 MCP/CLI 传文件二进制。WebUI 上传由服务端落临时文件后走同一条文件路径。
- 支持类型：PDF、HTML、Markdown、TXT。类型识别结合扩展名/内容（URL 用响应头+内容）；不支持的类型直接拒绝。
- URL：仅 `http`/`https`，后端下载到临时文件后再提取；下载失败/超时/类型不支持 → 拒绝（不建库）。
- 校验失败不产生 kb 记录；返回明确错误。

### 4.2 异步与去重

- `import` 在 SQLite 事务中检查去重键（`file_type`, `file_md5`）在 `building`/`pending_summary`/`ready` 且未删除的记录：命中则直接返回已有 `kb_id`（不重建）。
- 未命中则生成新 `kb_id`，插入 `status='building'` 的记录，计算文件 md5、类型、大小，拷贝/临时保存输入，立即返回 `kb_id`。
- 真正的提取/切块/embedding/建索引由常驻 worker 执行。`kb_id` 同时充当任务 id；`status(kb_id)` 查询构建进度结果。
- `failed` 记录与回收站记录不参与去重；再次导入同文件会新建库。

### 4.3 worker 流程

1. 领取 `building` 任务（单个 worker 串行；构建耗时主要在 embedding 服务，可加简单并发控制）。
2. 文本提取：PDF → 文本层优先 **pypdfium2**（PDFium，pip 依赖、纯 CPU、Apache/BSD 许可；失败/空文本时可选回退 `pdftotext -layout`（若系统安装）→ `pypdf`）；**当文本层为空或少于 `ocr.min_text_chars`，或 `ocr.mode=always` 时，使用 CPU 的 Indra OCR**（`indra-ocr`，ONNX Runtime，不占 NPU；默认 `ocr.math=false`，首次 OCR 下载约 110MB 模型并缓存；`ocr.model_dir` 可指向本地模型目录）；HTML → trafilatura；MD/TXT → 直接读（UTF-8）。提取结果仍为空 → 失败并报错。
3. 切块：复用 `chunk_text.py`（见 4.4），给每块编号 `chunk_index`。
4. Embedding：调用用户提供的 OpenAI-compatible 服务 `POST {embedding.url}/embeddings`，请求 `{"model": ..., "input": [...]}`，按 `batch_size`（默认 64）分批；查询/文档的前缀由 `embedding.query_prefix` / `embedding.passage_prefix` 可选配置。调用前用一条探针请求校验服务可用及 `dim`；失败重试（有限次）后仍失败 → 任务失败。
5. 在 `.tmp/<kb_id>/index.lance` 建 LanceDB 表 `chunks` 并建 ngram FTS 索引；核对行数=chunk 数。
6. 原子提交：临时目录 rename 到 `~/kb_data/<kb_id>/`；更新 SQLite：`chunk_count`、`embedding_model`、`embedding_dim`、`completed_at`。
7. 状态收尾（读取完成时的最新 `summary`）：
   - 若 `summary` 非空 → **直接 `ready`**（跳过 `pending_summary`），加入 catalog；
   - 若 `summary` 为空 → `pending_summary`（技术构建完成，但不算完成，不进入 catalog/find/query）。
8. 任何一步异常：记录 `status='failed'`、`error`，清理临时目录；已建出的目录不保留（避免半成品）。
9. 服务重启时发现遗留 `building`：标记为 `failed`，`error="interrupted by restart; re-import to rebuild"`（不自动重试）。

### 4.4 切块策略（已修订并确认，`two-step-overlap-v2`）

复用 `src/kb/chunking.py` 的两步策略，参数均可配置（`step1_max=20`、`step2_window=120`、`step2_backoff=2`，单位：字符）：

- **第一步（自然段 → 句子 → 短块，无重叠）**：
  - 先按自然段分段（有空行按空行，无空行按单换行）；
  - 段内按句末标点 `。！？；.!?;` 切句；短句向右粘连，**加入下一句会超过 `step1_max` 就停**（每个短块 ≤ `step1_max`）；
  - 超长句按 `step1_max` 硬切；段落之间不粘连。
- **第二步（块级滑动窗口，有重叠）**：
  - 从起点逐个累加短块，**合计首次超过 `step2_window` 才停止**；触发超限的那个短块保留在本块内，所以块长可能略大于 `step2_window`（最大约 `step2_window + step1_max - 1`，默认 ≤139）；
  - 下一个块起点回退 `step2_backoff` 个短块（默认 2）；到尾端收束。
- **已修复**：空行分段判断 `re.search(r'\n\s*\n', text)`；空文本明确报错；不再跳过纯数字行 / `【...】` 行。
- **落库**：每块只存 `text` 与 `chunk_index`；`start_index/end_index` 只是第一步短块列表下标，仅调试用，不持久化、不对外返回。
- 参数/策略版本记录在 `chunk_strategy` 字段；换策略需要重建库。
- 历史实测数据（红楼梦/论语）来自旧实现，需按新策略重跑后再作为验收依据。

### 4.5 摘要的补全

- 摘要由调用方在 import 时传入；agent 不能改已有库的 summary/name。
- `pending_summary` 库可在 WebUI 编辑 summary：非空保存后 → `ready`，写入 catalog。
- 已 `ready` 的库若 WebUI 把 summary 清空：回退为 `pending_summary`，从 catalog 移除（保持“空 summary 不算完成”的不变量）。
- 允许在 `building` 期间由 WebUI 提前填 summary；worker 收尾时会读取最新值：非空则**直接 `ready`**，为空才进入 `pending_summary`（不会先落到 `pending_summary` 再转）。

---

## 5. 查询接口

### 5.1 `find(query)` —— 第一步选库

- `query` **必填**；仅对 `catalog.lance` 做 FTS（匹配 `name` + `summary`），只返回 `ready` 库。
- 返回：`[{kb_id, name, summary, score}]`，按相关度排序。
- 不提供“无 query 列出全部”；要看全部用 `list`。

### 5.2 `list()` —— 全部库

- 返回**所有未进回收站**的库（含 `building`、`pending_summary`、`failed`、`ready`）。
- 字段：`kb_id`、`name`、`summary`、`status`。

### 5.3 `query(kb_id, query, topk=5)` —— 第二步单库检索

- 必须指定 `kb_id` 且该库状态为 `ready`（其他状态 → 明确错误）。
- 单库内混合检索：向量（用户配置的 OpenAI-compatible embedding）+ FTS（ngram）+ RRF 融合 rerank；FLAT 暴力向量检索。
- `query` 文本需要 embedding 时必须用 `type="query"`。
- embedding 服务不可用/超时 → **直接报错**，不降级到纯 FTS。
- 返回：

```json
[
  {
    "text": "……",
    "chunk_index": 12,
    "score": 0.031,
    "kb_id": "20261217_173045_a1b2c3d4",
    "name": "XX洗衣机使用说明书"
  }
]
```

- `topk` 由调用方指定，默认 5。

### 5.4 `status(kb_id)` 与 `get(kb_id)`

- `status(kb_id)`：`kb_id`、`status`、`error`（可为空）、`created_at`、`updated_at`、`completed_at`。
- `get(kb_id)`：基本信息——`kb_id`、`name`、`summary`、`status`、`source_type`、`source_ref`、`source_name`、`file_type`、`file_size`、`chunk_count`、`keep_source`、`created_at`、`updated_at`、`completed_at`、`error`。不存在的 id 或回收站中的库（对 agent/CLI）按找不到处理。

---

## 6. 接口形态

### 6.1 MCP（stdio，任何 agent 可接）

工具集（只读 + 建库；无删除/无编辑）：

| 工具 | 参数 | 返回 |
|---|---|---|
| `kb_import` | `source_type`, `source`, `name`, `summary`, `keep_source?` | `{kb_id}`（异步） |
| `kb_status` | `kb_id` | 状态对象 |
| `kb_list` | 无 | 全部非回收站库 `[{kb_id,name,summary,status}]` |
| `kb_find` | `query` | 匹配的 ready 库 |
| `kb_query` | `kb_id`, `query`, `topk?` | chunks |
| `kb_get` | `kb_id` | 基本信息 |

### 6.2 CLI（与 MCP 同能力、同参数）

`kb import|status|list|find|query|get`，参数与 MCP 一一对应，输出支持人类可读与 `--json`。**不提供** delete 或改 name/summary 的子命令。

### 6.3 WebUI（管理入口，唯一可修改/删除的地方）

1. 库列表：全部非回收站库及状态（building / pending_summary / ready / failed）；含名称、摘要
2. 新建库：上传文件 **或** 填 URL；填 name、summary（可空）、keep_source；异步建库
3. 查看单个库信息（含失败错误信息、来源、块数、时间等）
4. 编辑 name、summary（补 summary → `ready`；清空 → 回退 `pending_summary`）
5. 删除 → 进回收站（building 中被删除的任务在 worker 提交前检测到即放弃并清理）
6. 回收站：查看、恢复、彻底删除
7. 检索测试：选库、输入 query 查看检索结果

WebUI 监听主机/端口、是否启用认证（token）由后端配置文件控制；本机开发默认仅监听 `127.0.0.1`，如开局域网访问应配置认证。

---

## 7. 配置与部署

### 7.1 配置文件（默认 `~/.config/kb/config.yaml`，可用 `KB_CONFIG` 指定；具体路径实现时以配置加载器为准）

```yaml
data_dir: ~/kb_data
embedding:
  protocol: openai
  url: http://127.0.0.1:8000/v1
  model: bge-small-zh-v1.5
  dim: 512
  api_key: ""
web:
  host: 127.0.0.1
  port: 8080
  auth:
    enabled: false
    token: ""
worker:
  concurrency: 1
```

- 所有入口（CLI/MCP/WebUI）读取同一份配置；WebUI 的 bind/auth 只由配置决定，改配置后重启生效。
- 可配置数据目录；代码目录与数据目录分离（建议代码放 `~/kb/`，数据放 `~/kb_data`）。
- MCP 启动命令使用独立 venv 的绝对路径 Python，不依赖系统 `python3`。

### 7.2 依赖与运行

- Python venv（`uv` 管理，`pyproject.toml` + `uv.lock` 锁定）：lancedb（验证过的版本）、pyarrow、fastapi、uvicorn、trafilatura、httpx/requests、pydantic、mcp 等。
- 系统依赖：无强制系统依赖；PDF 文本层用 `pypdfium2`，扫描件 OCR 用 `indra-ocr`（pip 依赖：onnxruntime/opencv-python-headless/pypdfium2/huggingface_hub）；若系统另装了 `poppler-utils`，其 `pdftotext` 可作为文本层回退路径。
- 服务：systemd 用户服务 `kb-web.service`（WebUI + worker），建议 linger 开启；embedding 服务由用户自行提供（OpenAI-compatible `/embeddings`）。
- 安全建议：embedding 服务若只供本机使用，尽量监听 `127.0.0.1` 或加鉴权。

### 7.3 安全与边界

- 路径：`kb_id` 由系统生成，不接受外部 id，避免目录穿越；`source` 路径做存在性/可读性校验，原始文件名只作为 `source_name` 展示。
- 删除只走 WebUI；agent 接口无删除、无修改操作；WebUI 若监听局域网必须开认证；建议局域网访问统一走 HTTPS 或 SSH 隧道。
- 网页下载仅 http/https；注意潜在 SSRF（如不需要可加内网地址限制，实现时再定）。
- 数据目录权限 0700；定期备份 `~/kb_data`（含 SQLite 与 LanceDB）；重建 catalog 可由 SQLite 推导。
- 知识库后端不调用 LLM；文档内容是外部数据，调用方（agent）自行处理提示注入风险。

---

## 8. 实现优先级

| 阶段 | 内容 |
|---|---|
| **P0** | 核心包：SQLite 元数据/去重/状态、提取、切块修复、embedding 客户端、worker、LanceDB 建库、catalog FTS、`import/status/list/find/query/get`；MCP server + CLI 对齐；单元/集成测试 |
| **P1** | WebUI（列表、上传/URL 建库、编辑 name/summary、删除→回收站、回收站恢复/彻底删除、检索测试）+ 配置加载 + auth + systemd 服务 |
| **P2** | 打磨：性能、日志、备份脚本、评测集、可能的重试/进度能力 |

### 验收测试要点（P0/P1）

- 切块：空行/单换行分段；短句粘连不超过 `step1_max`；超长句硬切；第二步首次超过窗口才停；空文档报错；数字行保留；参数可配置。按新策略重跑 `CHUNKING_STRATEGY.md` 的评测后再定基线。
- 建库：异步返回 → `status` 变化；`summary` 空 → `pending_summary`；WebUI 补 summary → `ready`。
- 去重：并发 import 同文件只建一个；`failed` 和回收站不参与；`building`/`pending_summary`/`ready` 参与。
- 检索：未 ready 库 `find` 查不到、`query` 报错；`find` 必须带 query；`list` 含所有未删除状态；embedding 服务停掉时 `query` 报错。
- WebUI：改 name/summary 同步 catalog；删除/恢复/彻底删除；URL 与上传两种入口。
- CLI/MCP：参数和返回结构一致；权限边界（无法删除/改摘要）。

---

## 9. 仍留待实现时确定的小项

- `lancedb` 具体版本与 FTS/混合检索 API 的实测写法（及 ngram 参数）。
- SQLite 与 catalog 同步的失败重试/修复命令（可从 SQLite 全量重建 catalog）。
- URL 下载的大小上限/超时/内网地址策略。
- WebUI 认证具体形式（token cookie / Basic）。
- 失败任务是否需要自动重试一次（当前：不重试）。
- 日志格式与轮转、备份脚本。

---

## 10. v3 agent 产品形态增补（2026-12-21）

基于 Hermes 作为失忆 agent 的真实接入复盘（需求与四轮澄清见 `REQUIREMENTS_AGENT_PRODUCT*.md`），在不改检索排序算法和既有分库模型的前提下，增加以下产品能力：

- **接入形态**：**CLI + skill（`skills/kb/SKILL.md`）为首选**，MCP 保留为可选薄封装；CLI 与 MCP 共用 `KnowledgeBaseService`，返回字段对齐。
- **结构化输出**：CLI 所有子命令支持 `--json`；退出码 `0=成功 / 1=无有效命中（query/find confidence=none）/ 2=错误`；`--json` 模式正常结果到 stdout，错误 JSON 到 stderr。
- **confidence 分级**：`query` 基于 top1 向量余弦相似度（`confidence.query` 的 `vector_high_threshold/vector_low_threshold`）；`find` 基于 top1 FTS 分数（`confidence.find` 的 `high_threshold/low_threshold`）；RRF `score` 仅排序，不参与判定；结果固定分 `high/low/none`。`confidence=none` **不等于** `results` 为空，results 永远返回原始 topk、不做阈值过滤。`fts_enabled` 为预留字段，本期不生效。
- **envelope**：`find` 返回 `{results, confidence, reason}`；`query` 返回 `{results, confidence, reason, kb_meta}`，`kb_meta` 在顶层（`kb_id/name/source_doc/doc_version/imported_at/kb_updated_at`）；`list` 仍为数组（字段增加 `chunk_count/source_doc/doc_version/updated_at`）。
- **上下文扩展**：`kb query --context N` / MCP `kb_query(context=N)` / Web API `context`，N=前后各 1..50 个相邻块，嵌套在每条 result 的 `context_before/context_after`；跨命中全局去重但主命中保留；N=0 不输出字段。章节级命令 `kb chapter` 不在本期。
- **来源元数据**：`doc_version` 为 import 可选参数（CLI `--doc-version`、MCP、WebUI），空串归一为 null，超过 200 字符截断；WebUI 可编辑；`source_doc`/`imported_at`/`kb_updated_at` 为原字段别名；SQLite 轻量迁移增加 `doc_version` 列。
- **校准与自检**：`scripts/eval_confidence.py` 用相关/无关查询输出 top1 分布与阈值建议（人可读 + `--json`）；`kb-mcp --check` 检查配置/embedding/数据目录/LanceDB/各库状态。阈值初始值仅为经验占位，上线后应按实际语料校准。
- **WebUI/API**：`/api/query` 同步返回新 envelope；详情显示 confidence 与来源/版本，支持编辑 `doc_version`，新建库支持 `doc_version`。

> 本增补不改既有决策：按文档分库、两步检索、异步 worker、权限边界（删除/修改仍只在 WebUI）、切块策略与 embedding 服务不变。

---

*本版取代初版 `KB_DESIGN.md`。初版中的“设备/型号/registry.json/meta.json/同步导入/MCP 编辑删除”等设计已按上述决策废弃。*
