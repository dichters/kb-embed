# 配置参考

## 配置文件位置与优先级

配置来源（高 → 低）：

1. CLI `--config PATH`（仅 CLI）
2. 环境变量 `KB_CONFIG`
3. 默认路径 `~/.config/kb/config.yaml`

文件不存在时使用内置默认值。MCP 客户端/`kb-web` 服务也要能被同样地指向配置：对于 MCP，在客户端配置的 `env` 中设置 `KB_CONFIG`；对于 systemd 服务，在 unit 中设置 `Environment=KB_CONFIG=...`。

示例：复制 [`config.example.yaml`](../config.example.yaml) 到 `~/.config/kb/config.yaml`。

## 配置项全表

```yaml
data_dir: ~/kb_data              # 数据目录（SQLite / LanceDB / 回收站 / 临时区）
max_download_bytes: 104857600    # URL 下载与 Web 上传的大小上限（字节，默认 100MB）

embedding:
  protocol: openai               # 目前仅支持 openai（OpenAI-compatible embeddings API）
  url: http://127.0.0.1:8000/v1  # OpenAI-compatible base URL（通常包含 /v1）
  model: bge-small-zh-v1.5       # 请求中的 model 字段
  dim: 512                       # 强制校验的向量维度
  api_key: ""                    # 可选；发送为 Authorization: Bearer
  timeout: 60                    # embedding 请求超时（秒）
  batch_size: 64                 # 单次请求最多文本条数（1-2048）
  query_prefix: ""               # 可选：查询文本前缀（部分 BGE 模型需要）
  passage_prefix: ""             # 可选：文档块前缀

web:
  host: 127.0.0.1                # WebUI 监听地址（决定是否暴露到局域网）
  port: 8080
  auth:
    enabled: false               # 是否启用 API 令牌认证
    token: ""                    # enabled=true 时必须非空

worker:
  concurrency: 1                 # 当前 worker 为单线程；保持 1
  poll_interval: 1.0             # worker 空队列轮询间隔（秒）

chunking:
  first_max: 20                  # 第一轮短块上限（字符）
  window: 120                    # 第二轮窗口（累计首次超过后停止）
  backoff: 2                     # 第二轮回退的短块数（重叠）

ocr:                             # PDF 扫描件/无文字层 OCR（CPU，Indra OCR）
  enabled: true
  mode: fallback                 # fallback | always
  threads: 2                     # Indra/ONNX Runtime 线程数
  dpi: 200                       # PDF 渲染 DPI
  math: false                    # 是否加载/使用数学公式模型（会增加下载与耗时）
  model_dir: ""                  # 本地 Indra 模型目录；为空则用 HF 缓存/自动下载
  min_text_chars: 1              # 文本层少于该字符数时触发 OCR（mode=fallback）

confidence:                      # 检索置信度阈值（初始估计，需用 eval 脚本校准）
  query:
    vector_high_threshold: 0.45  # top1 向量余弦 >= 此值 → high
    vector_low_threshold: 0.30   # >= 此值但 < high → low；< 此值 → none
    fts_enabled: false           # 预留字段，本期 FTS gate 不生效
  find:
    high_threshold: 8.0          # top1 FTS 分数 >= 此值 → high
    low_threshold: 3.0           # >= 此值但 < high → low；< 此值 → none
```

### 字段说明

- **`data_dir`**：相对路径的 `~` 会展开；不存在时会自动创建。
- **`max_download_bytes`**：同时限制 URL 下载和 Web 上传大小，默认 `104857600`（100 MiB）。
- **`embedding.*`**：用户自行提供的 **OpenAI-compatible embeddings** 服务；本包不内置 embedding 模型或服务。目前仅支持 `protocol: openai`。
  - `url`：OpenAI 兼容 base URL（通常包含 `/v1`；也接受完整 `.../embeddings` URL）
  - `model`：请求 `model` 字段，同时作为库元数据的 embedding_model
  - `dim`：必须与实际返回向量维度一致，不一致会报 `EMBEDDING_FAILED`
  - `api_key`：可选，非空时发送 `Authorization: Bearer <api_key>`
  - `batch_size`：单次最多提交文本条数，默认 64（1–2048）
  - `query_prefix` / `passage_prefix`：客户端可选前缀；例如 `bge-small-zh-v1.5` 需要查询指令前缀时，可设 `query_prefix: "为这个句子生成表示以用于检索相关文章："`（具体以所选模型/服务端约定为准）
  - `protocol`：目前校验只接受 `openai`；旧自定义 `/embed` 协议已移除
- **`web.host` / `web.port`**：由 `kb-web` 使用；`127.0.0.1` 只允许本机（推荐搭配 SSH 隧道）；暴露局域网时务必打开 `web.auth`。
- **`web.auth.enabled` / `token`**：启用时所有 `/api/*` 需要 `X-KB-Token` 或 `Authorization: Bearer <token>`；`/healthz` 和静态页面不需要。`enabled=true` 且 token 为空会在启动时报错。
- **`worker.concurrency`**：当前实现只有一个 worker 线程，请保持为 `1`。
- **`worker.poll_interval`**：worker 没有待处理任务时的睡眠间隔。
- **`chunking.*`**：切块策略 `two-step-overlap-v2` 参数；详见 [切块策略](CHUNKING_STRATEGY.md)。
  - `first_max`（默认 20）：第一轮短块 ≤ 该值
  - `window`（默认 120）：第二轮累计**首次超过**该值后停止（块可能略大于 120）
  - `backoff`（默认 2）：下一块起点回退的短块数（0 表示不重叠）
- **`ocr.*`**：PDF 扫描件 OCR（基于 CPU 的 Indra OCR；`indra-ocr` 已列为项目依赖）。
  - `enabled`（默认 `true`）：是否启用 OCR 回退；`false` 时扫描件 PDF 会失败（保持旧行为）
  - `mode`：`fallback`（默认）先用 pypdfium2/pdftotext/pypdf 读文本层，文本为空或长度 < `min_text_chars` 时再用 Indra OCR；`always` 所有 PDF 交给 Indra（其 `auto` 模式：文本层可用则读文本层，否则 OCR）
  - `threads`（默认 2）：Indra / ONNX Runtime 线程数（CPU，不占 NPU）
  - `dpi`（默认 200）：PDF 渲染 DPI；越高越准但越慢
  - `math`（默认 `false`）：是否启用数学公式模型（会额外下载/耗时；普通说明书建议保持关闭）
  - `model_dir`（默认空）：指向本地 Indra 模型目录（离线/内网部署时使用）；为空时使用 HuggingFace 缓存并在首次使用时自动下载（约 110MB，受 `HF_ENDPOINT` 等 HF 环境变量影响）
  - `min_text_chars`（默认 1）：`mode=fallback` 下文本层少于该长度时触发 OCR（默认仅在文本层为空时 OCR）
  - OCR 相关环境变量（可选）：`HF_ENDPOINT` 可换下载源；`INDRA_OCR_MODEL_DIR` 为 Indra 自带的模型目录回退环境变量（优先使用配置里的 `model_dir`）
- **`confidence.*`**：检索结果的置信度阈值（`high/low/none` 分类）。
  - `confidence.query.vector_high_threshold` / `vector_low_threshold`：`kb query` 基于 **top1 的向量余弦相似度** 判定；默认 `0.45 / 0.30` 是初始经验值，**必须用实测校准**
  - `confidence.query.fts_enabled`（默认 `false`）：**预留字段**，本期不生效；未来 FTS gate 待有实测阈值后再实现
  - `confidence.find.high_threshold` / `low_threshold`：`kb find` 基于 **top1 的 FTS 分数** 判定；默认 `8.0 / 3.0` 为初始值，需实测校准
  - 校验：要求 `high >= low >= 0`，否则加载配置时报错
  - 校准工具：`.venv/bin/python scripts/eval_confidence.py --input queries.json`，输出 top1 分数分布与阈值建议（见脚本头部注释）

## 数据目录结构

```
<data_dir>/
├── meta.db               # SQLite：kb 元数据/状态/去重（唯一数据源）
├── catalog.lance/        # 第一步 find 的 FTS 目录索引（表 catalog）
├── .trash/<kb_id>/       # 回收站中的库目录
├── .staging/             # URL 下载 / Web 上传临时文件（构建完成后清理）
├── .tmp/<kb_id>/         # 构建中的临时索引（成功后原子移动）
└── <kb_id>/
    ├── index.lance/      # LanceDB 库，表 chunks（chunk_index/vector/text + ngram FTS）
    └── source.<ext>      # 可选：keep_source=true 时保存的原始文件
```

- `meta.db` 保持 SQLite WAL；写操作跨进程用 `<data_dir>/.write.lock` 串行化。
- `catalog.lance` 只收录 `status='ready'` 且未进回收站的库；它是**可重建的派生索引**（任何变更会从 SQLite 重建）。
- `keep_source=false` 时原始文件不会被拷贝到库目录；但 CLI 的源路径本身不会被知识库删除。

## Embedding 服务契约（OpenAI-compatible）

用户自行运行任意兼容 OpenAI embeddings API 的服务（例如 Ollama、vLLM、LM Studio、Xinference、TEI 或自建服务）。目标端点：

```bash
curl -X POST http://127.0.0.1:8000/v1/embeddings \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <api_key>' \
  -d '{"model":"bge-m3","input":["洗衣机故障代码E1"]}'
# {"data":[{"object":"embedding","index":0,"embedding":[...]}],"model":"bge-m3","usage":{...}}
```

- 客户端自动按 `embedding.batch_size`（默认 64）分批请求，并按响应 `data[].index` 排序
- OpenAI API **没有标准 `/health`**；`kb-mcp --check` 和建库前的健康检查会用一条极小的 embeddings 探针请求验证服务可达及维度
- `query`/`passage` 类型在标准 OpenAI API 中不存在；如需模型特定的查询前缀，用 `embedding.query_prefix` / `embedding.passage_prefix` 配置（或由服务端按其模型约定处理）
- 服务不可用时：构建会失败（`failed`，错误写入元数据）；查询直接报错（`EMBEDDING_FAILED`），不降级

> 旧的 `GET /health` + `POST /embed` 自定义协议已在本版本移除。当前机器上旧 bge 服务若只提供 `/embed`，需要升级为 OpenAI-compatible 端点（或更换为兼容服务）后再升级 kb-embed。

## 环境变量

| 变量 | 用途 |
|---|---|
| `KB_CONFIG` | 指定配置文件路径（CLI/MCP/`kb-web` 均识别） |
| `KB_WEB_DIST` | 覆盖 WebUI 静态文件目录（默认仓库的 `web/dist`） |

> `KB_WEB_DIST` 仅供测试/特殊部署使用；正常按 README 构建即可。
