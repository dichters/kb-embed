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
  url: http://127.0.0.1:8000     # embedding 服务地址
  model: bge-small-zh-v1.5       # 记录/日志用模型名（实际以服务 /health 返回为准）
  dim: 512                       # 强制校验的向量维度
  timeout: 60                    # embedding 请求超时（秒）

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
```

### 字段说明

- **`data_dir`**：相对路径的 `~` 会展开；不存在时会自动创建。
- **`max_download_bytes`**：同时限制 URL 下载和 Web 上传大小，默认 `104857600`（100 MiB）。
- **`embedding.url`**：不应带末尾 `/`（代码会规范化）。服务必须提供：
  - `GET /health` → JSON 包含 `status: "ok"`、`dim`、`model`（可选）
  - `POST /embed` → 请求 `{"texts": [...], "type": "query"|"passage"}`，单次最多 64 条；响应 `{"embeddings": [[...]], "dim": 512}`
- **`embedding.model`**：构建时优先采用 `/health` 返回的 `model` 存入元数据；此配置值仅作为回退/参考。`embedding.dim` 会与 `/health`、实际向量长度校验，不匹配时报错。
- **`web.host` / `web.port`**：由 `kb-web` 使用；`127.0.0.1` 只允许本机（推荐搭配 SSH 隧道）；暴露局域网时务必打开 `web.auth`。
- **`web.auth.enabled` / `token`**：启用时所有 `/api/*` 需要 `X-KB-Token` 或 `Authorization: Bearer <token>`；`/healthz` 和静态页面不需要。`enabled=true` 且 token 为空会在启动时报错。
- **`worker.concurrency`**：当前实现只有一个 worker 线程，请保持为 `1`。
- **`worker.poll_interval`**：worker 没有待处理任务时的睡眠间隔。
- **`chunking.*`**：切块策略 `two-step-overlap-v2` 参数；详见 [切块策略](CHUNKING_STRATEGY.md)。
  - `first_max`（默认 20）：第一轮短块 ≤ 该值
  - `window`（默认 120）：第二轮累计**首次超过**该值后停止（块可能略大于 120）
  - `backoff`（默认 2）：下一块起点回退的短块数（0 表示不重叠）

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
- `allow source: keep_source=false` 时原始文件不会被拷贝到库目录；但 CLI 的源路径本身不会被知识库删除。

## Embedding 服务契约（现有 bge 服务）

默认复用本机 `bge-small-zh-v1.5` NPU 服务：

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok","model":"bge-small-zh-v1.5","dim":512,"backend":"rk3576-npu"}

curl -X POST http://127.0.0.1:8000/embed \
  -H 'Content-Type: application/json' \
  -d '{"texts":["洗衣机故障代码E1"],"type":"passage"}'
# {"embeddings":[[...512...]],"dim":512,"count":1,"latency_ms":...}
```

- 构建入库用 `type: "passage"`；查询用 `type: "query"`（服务端自动加 bge 查询前缀）
- 客户端自动按 64 条分批
- 服务不可用时：构建会失败（`failed`，错误写入元数据）；查询直接报错，不降级

> 若自行实现 embedding 服务，保持以上 HTTP 契约即可，不需要修改知识库代码。

## 环境变量

| 变量 | 用途 |
|---|---|
| `KB_CONFIG` | 指定配置文件路径（CLI/MCP/`kb-web` 均识别） |
| `KB_WEB_DIST` | 覆盖 WebUI 静态文件目录（默认仓库的 `web/dist`） |

> `KB_WEB_DIST` 仅供测试/特殊部署使用；正常按 README 构建即可。
