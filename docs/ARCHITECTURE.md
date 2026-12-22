# 架构说明

本文说明当前实现的模块、数据模型、状态机、并发与权限。需求与设计取舍见 [DESIGN.md](DESIGN.md)。

## 1. 总览

```
        MCP 客户端 (stdio)                  WebUI / 浏览器
              │                                  │
        kb-mcp 进程                         kb-web (FastAPI)
              │                                  │
              └──────────────┬───────────────────┘
                             ▼
                 core: src/kb/service.py ── SQLite (meta.db)  [唯一元数据源]
                             │                     │
                     worker (kb-web 内)           └── catalog.lance (find 用 FTS)
                             │
          ┌──────────────────┼────────────────────┐
          ▼                  ▼                    ▼
   extract / chunking   embedding HTTP 服务   LanceDB <kb_id>/index.lance
   (pypdfium2等)     (OpenAI-compatible /embeddings)  (chunks 表 + ngram FTS)
```

- 入口：CLI、MCP（stdio）、WebUI（HTTP）
- CLI 与 MCP 共用 `KnowledgeBaseService`，不各自实现业务逻辑
- `kb-web` 是常驻进程：提供 HTTP/静态文件，并运行单线程构建 worker
- embedding 服务是唯一的外部依赖（本地 HTTP）

## 2. 模块

| 文件 | 职责 |
|---|---|
| `src/kb/config.py` | YAML 配置加载、默认值与校验 |
| `src/kb/db.py` | SQLite schema、导入去重、状态更新、查询、回收站标记 |
| `src/kb/chunking.py` | `two-step-overlap-v2` 切块（纯函数） |
| `src/kb/extract.py` | 类型识别；PDF（文本层 pypdfium2→pdftotext→pypdf，扫描件回退 Indra OCR）、HTML(trafilatura)、MD/TXT；URL 下载 |
| `src/kb/ocr.py` | Indra OCR 懒加载/缓存（CPU ONNX Runtime），扫描件 PDF 转纯文本 |
| `src/kb/embedding.py` | OpenAI-compatible embeddings 客户端（`/embeddings` 分批、前缀、探针健康检查、维度校验） |
| `src/kb/vectorstore.py` | LanceDB chunks 建库/混合查询；计算 vector_similarity；辅助上下文块读取与 FTS raw score（eval）；catalog.lance FTS 重建/查询 |
| `src/kb/worker.py` | 异步构建：提取→切块→embedding→索引→原子提交；失败处理 |
| `src/kb/service.py` | 高层业务：import/status/list/find/query/get；confidence gate、envelope、context、doc_version；WebUI 修改/删除/恢复/彻底删除；恢复中断任务 |
| `src/kb/cli.py` | `kb` 命令行 |
| `src/kb/mcp_server.py` | `kb-mcp`（MCPServer，stdio） |
| `src/kb/webapp.py` | FastAPI 路由、鉴权、静态文件、worker 生命周期 |
| `src/kb/util.py` | 文件锁 `write_lock`、路径判断、清理辅助 |

## 3. 状态机

```
building ──(构建成功且 summary 非空)──▶ ready
   │
   ├──(构建成功且 summary 为空)──▶ pending_summary ──(WebUI 填 summary)──▶ ready
   │
   └──(任一构建步骤失败)──▶ failed
```

- `pending_summary` 不是必经状态：`summary` 非空时 `building` 直接进入 `ready`
- `ready` 库被 WebUI 清空 summary → 回到 `pending_summary`（从 catalog 移除）
- `building` 期间 WebUI 提前填 summary：worker 收尾时读取最新值决定去向
- 删除：任意未删除状态可由 WebUI 移入回收站（`trashed_at` 置值）；`building` 被删除时会先转为 `failed`（error 说明），worker 提交时会发现并放弃
- 恢复：`trashed_at` 清空，回到原状态；恢复为 `failed` 的库不能直接查询（可重新导入）
- 彻底删除：物理删除库目录/暂存目录/SQLite 行，仅对回收站中的库
- 服务启动时：所有 `building` 库标记为 `failed`（error: `interrupted by restart; re-import to rebuild`），并清理临时目录/暂存

## 4. 存储

### SQLite `meta.db`（唯一数据源）

`kb` 表主要字段：

- 标识/状态：`kb_id`（系统生成）、`name`、`summary`、`status`、`error`、`created_at`、`updated_at`、`completed_at`、`trashed_at`
- 来源：`source_type`（path/url）、`source_ref`、`source_name`、`doc_version`、`file_type`、`file_md5`、`file_size`、`keep_source`
- 构建：`chunk_count`、`chunk_strategy`、`embedding_model`、`embedding_dim`

关键约束：

- 部分唯一索引 `kb(file_type, file_md5) WHERE trashed_at IS NULL AND status IN ('building','pending_summary','ready')`：实现去重
- 写入采用 `BEGIN IMMEDIATE` 事务；WAL 模式 + `busy_timeout=30s`

没有独立的 `registry.json` / `meta.json` / `summary.md`；元数据都在 SQLite，避免多份写入造成漂移。

### LanceDB `index.lance`（每库一个）

表 `chunks`：

- `chunk_index` int32
- `vector` fixed-size list\<float32>[embedding_dim]（默认 512）
- `text` string

- 向量检索不建索引（FLAT）
- `text` 建 ngram FTS 索引（`base_tokenizer="ngram"`, min=2, max=3）
- 混合查询：`search(query_type="hybrid").vector(qv).text(query).rerank(RRFReranker()).limit(topk)`；结果取 `_relevance_score` 作为 `score`；同时用返回行中的向量与查询向量计算余弦相似度 `vector_similarity`（0–1），用于 confidence gate

### `catalog.lance`

- 表 `catalog`：`kb_id`、`name`、`summary`、`search_text`（`name + "\n" + summary`），在 `search_text` 上建 ngram FTS
- 仅包含 `status='ready'` 且未删除的库
- **每次相关变更都从 SQLite 重建**（库数量小，重建成本低，避免增量同步出错）；是派生数据，可随时重建
- `find` 查 catalog；`find`/`query` 都不会看到非 ready 库

### 回收站与临时区

- 删除时：库目录移动到 `<data_dir>/.trash/<kb_id>`，SQLite 写 `trashed_at`
- `.staging/`：URL 下载 / Web 上传临时文件；构建成功/失败后清理；删除的 building 库也会清理
- `.tmp/<kb_id>/`：构建中的索引；成功后整目录 `shutil.move` 到 `<data_dir>/<kb_id>`

## 5. 导入流程（worker）

1. CLI/MCP/Web 调用 `import`：
   - path：校验绝对路径/存在；URL：下载到 staging 临时目录
   - 识别类型（扩展名/Content-Type/内容嗅探）、计算 md5/大小
   - 事务内查重：命中返回已有 `kb_id`；否则生成新 id、写 `building` 记录（URL 先把文件放到 `.staging/<kb_id>/`，Web 上传文件在 `.staging/upload-*/`）
2. worker 领取 `building`（单线程；只处理未删除行）：
   - 提取文本：PDF 文本层优先；文本层为空/过短且 `ocr.enabled=true` 时调用 Indra OCR（空 → 失败）
   - 切块（配置参数）
   - 通过 embeddings 探针检查服务并校验 dim，分批调用 `POST {url}/embeddings` 写入 passage 向量
   - 在 `.tmp/<kb_id>/index.lance` 建表与 FTS 索引；`keep_source=true` 时复制 `source.<ext>`
   - 获取写锁后再检查库状态/是否被删除，移动临时目录到正式目录，更新状态（`ready` 或 `pending_summary`），重建 catalog
   - 清理 staging；失败时写 `failed` + `error`，清理临时与暂存
3. 失败/异常：`failed` 不参与去重；再次导入同文件生成新 `kb_id`

跨进程并发控制：

- `write_lock(data_dir)`（`fcntl.flock` 文件锁）串行化所有会影响元数据/catalog/回收站的写入（worker 提交、WebUI 修改、删除、恢复、彻底删除、启动恢复）
- worker 在真正提交前再读一次当前行，避免与 WebUI 删除/编辑竞争
- SQLite 唯一索引兜底并发重复导入

## 6. 检索流程

### 第一步 `find(query)`

- 必填非空
- 查 `catalog.lance` FTS（name+summary），返回所有匹配的 ready 库，按 score 降序
- 返回 envelope `{results, confidence, reason}`；`confidence` 按 top1 的 FTS 分数与 `confidence.find` 阈值判定（high/low/none）；results 不做阈值过滤
- 不返回非 ready 库；没有“空 query 列出全部”

### 第二步 `query(kb_id, query, topk, context=0)`

- 校验库存在、非回收站、`status=ready`
- 调 embedding `type=query`，校验维度
- LanceDB 混合检索（向量 + FTS + RRF）取 topk
- 返回 envelope `{results, confidence, reason, kb_meta}`；每条 result 含 `text`、`chunk_index`、`score`、`kb_id`、`name`、`vector_similarity`
- `confidence` 按 top1 的 `vector_similarity` 与 `confidence.query` 阈值判定（RRF 仅排序，不参与判定）；results 不做阈值过滤
- `context>0` 时附带前后各 N 块（chunk_index 升序，跨命中全局去重但主命中保留）；默认 0 不输出 context 字段
- `kb_meta` 含 kb_id/name/source_doc/doc_version/imported_at/kb_updated_at
- embedding 失败直接报错（不降级到纯 FTS）

`topk` 默认 5，必须正整数；`context` 必须为 0–50 的整数。

## 7. 权限矩阵

| 操作 | CLI | MCP | WebUI / Web API |
|---|---|---|---|
| import（新建库） | ✅ | ✅ | ✅ |
| status / list / get | ✅ | ✅ | ✅ |
| find / query | ✅ | ✅ | 查询测试（仅 query） |
| 修改 name / summary | ❌ | ❌ | ✅（带鉴权） |
| 删除到回收站 / 查看回收站 / 恢复 / 彻底删除 | ❌ | ❌ | ✅（带鉴权） |

- MCP/CLI 的 `kb_query`/`kb_find` 不返回回收站和非 ready 库
- `web.auth` 只保护 Web API；stdio MCP 依赖本地进程信任

## 8. 错误类型与映射

`src/kb/errors.py`：

| 异常 | code | Web HTTP |
|---|---|---|
| `KBValidationError` | `INVALID` | 400 |
| `UnsupportedFileError`（`KBValidationError` 子类） | `UNSUPPORTED_FILE` | 415 |
| `NotFoundError` | `NOT_FOUND` | 404 |
| `StateError` | `KB_NOT_READY`（或其他状态冲突） | 409 |
| `ExtractionError` | `EXTRACTION_FAILED` | 422 |
| `EmbeddingError` | `EMBEDDING_FAILED` | 502 |
| `KBError` 其他 | `KB_ERROR` | 500 |

Web 业务错误响应：`{"error": {"code": "...", "message": "..."}}`；FastAPI 请求校验错误是默认 `{"detail": [...]}`（422）。
MCP 工具把业务错误转换为工具调用错误（消息含 `CODE: message`）。

## 9. 限制与后续

- worker 单线程（`worker.concurrency` 目前保持 1）；大文档导入时间取决于 embedding 速度
- `catalog.lance` 在并发查询时重建可能短暂返回空结果（读取失败被捕获为 `[]`）；对个人/小团队场景可接受
- 没有通用迁移框架；`doc_version` 列采用启动时 `PRAGMA table_info` 检测 + `ALTER TABLE` 的轻量迁移；升级前仍建议备份
- 独立图片文件（png/jpg 等）尚未作为知识库输入类型支持；PDF 扫描件 OCR 已通过 Indra OCR 支持（CPU，首次使用下载模型，默认不加载数学公式模型）
- PDF 提取质量取决于库与扫描件质量（pypdfium2 默认；Indra OCR 形近字可能有误差）
- 切块参数变更不会自动重建已有库
- `find` 仅 FTS，不保证召回同义词；可用 `list` 扫全部库名+摘要作为补充
- MCP/CLI 的 `import` 依赖 `kb-web` 的 worker 运行；若只使用 CLI/MCP，请确保 `kb-web` 常驻

## 10. 测试

`tests/`：

- `test_chunking.py`：切块规则（短句粘连、段落边界、超长硬切、首超窗口、重叠、参数）
- `test_core.py`：建库/ready、去重、空摘要→pending→ready、失败与重试、embedding 失败、回收站生命周期、中断恢复、keep_source
- `test_sources.py`：URL 导入与 staging 清理、不支持类型拒绝、PDF(pypdfium2) 导入
- `test_ocr.py`：OCR 回退触发条件、`mode=always`、禁用 OCR、worker 使用 OCR 的完整建库流程、配置加载
- `test_confidence.py`：confidence gate（向量/FTS 阈值）、results 不过滤、doc_version/元数据别名、context 去重与校验、配置加载
- `test_cli.py`：退出码 0/1/2、envelope、--json 错误输出到 stderr、doc_version 参数、skill 命令
- `test_embedding.py`：OpenAI-compatible embeddings 请求/响应、API key、批量/前缀、探针 health、维度校验、配置加载
- `test_webapp.py`：Web 上传/状态轮询/query/patch/删除恢复彻底删除/重复导入、鉴权

运行：`uv run pytest -q`（当前 48 passed）。
