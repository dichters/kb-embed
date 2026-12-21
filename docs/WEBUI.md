# WebUI 与 Web API

WebUI 是知识库的**管理入口**，也是唯一可以修改 `name`/`summary`/`doc_version`、删除/恢复库的地方。后端同时托管后台 worker。

- 后端：FastAPI（`kb-web`）
- 前端：Vue 3 + Vite（`web/`，构建产物 `web/dist`，由 FastAPI 托管）
- 默认监听：`127.0.0.1:8080`（由配置文件决定）

## 启动与访问

```bash
# 1) 构建前端（只需一次；改动前端后重新执行）
cd web && npm install && npm run build && cd ..

# 2) 启动 WebUI + worker
uv run kb-web
```

然后打开 `http://127.0.0.1:8080/`。如果是远程/无头机器，可通过 SSH 端口转发访问，或按需修改 `web.host`。

如果 `web.auth.enabled: true`，页面右上角的「令牌」按钮用于填写访问令牌（保存在浏览器 localStorage）；之后的 API 请求会携带 `X-KB-Token`。

开发模式（前端热更新）：

```bash
# 后端（默认 127.0.0.1:8080）
uv run kb-web

# 另一个终端
cd web && npm run dev   # Vite 默认 5173，/api 代理到 127.0.0.1:8080
```

## WebUI 功能

| 页面/区域 | 功能 |
|---|---|
| 知识库列表 | 展示全部未删除库（`building`/`pending_summary`/`ready`/`failed`）、名称、摘要、id；自动每 4 秒刷新状态 |
| 新建库 | 上传文件（PDF/HTML/MD/TXT）或填写可下载 URL；填 `name`、`summary`（可空）、`doc_version`（可选）、`keep_source`；提交后异步构建 |
| 详情 | 查看 id、状态、来源、版本、块数、时间、错误信息；编辑 `name`/`summary`/`doc_version`；检索测试（输入 query + topk，显示 confidence/kb_meta/vector_similarity）；删除（移入回收站） |
| 回收站 | 查看已删除库；恢复；彻底删除（不可恢复） |

关键交互规则：

- `summary` 为空时库状态为 `pending_summary`，不可检索；在详情里补上摘要并保存后变 `ready`
- 把 `ready` 库的摘要清空会回退为 `pending_summary` 并从 `find` 中移除
- 删除会把库移入回收站（目录移动到 `.trash/<kb_id>`）；回收站中的库不参与去重、`find`、`query`
- `building` 状态的库被删除时，构建会被标记为失败并移入回收站；恢复后需要重新导入

---

## Web API 参考

Base URL：`http://<web.host>:<web.port>`（默认 `http://127.0.0.1:8080`）。

### 鉴权

当 `web.auth.enabled: true` 时，所有 `/api/*` 请求都需要令牌：

- `X-KB-Token: <token>` 或 `Authorization: Bearer <token>`
- 缺少/错误返回 `401 {"detail": "unauthorized"}`
- `/healthz` 不需要鉴权（可用于 systemd 探活/监控）
- `/` 静态前端不需要鉴权（但 API 需要）

### 错误格式

业务错误（`KBError`）返回：

```json
{"error": {"code": "KB_NOT_READY", "message": "知识库尚未就绪（当前状态: pending_summary）"}}
```

| HTTP 状态 | 场景 |
|---|---|
| 400 | `INVALID`（参数/输入校验失败） |
| 401 | 鉴权失败 |
| 404 | `NOT_FOUND`（id 不存在或在回收站） |
| 409 | `KB_NOT_READY`（库不是 `ready`）或状态冲突（如恢复时目标目录已存在） |
| 415 | `UNSUPPORTED_FILE` |
| 422 | `EXTRACTION_FAILED`（请求处理中的提取错误）或 FastAPI 表单/JSON 校验错误（格式为 `{"detail": [...]}`） |
| 502 | `EMBEDDING_FAILED`（embedding 服务不可用/维度异常） |
| 500 | 其他内部错误 |

---

### `GET /healthz`

无需鉴权。返回 `{"status":"ok","version":"0.1.0"}`。用于部署探活。

### `GET /api/health`

需要鉴权（如开启）。返回 `{"status":"ok","version":"..."}`。

### `GET /api/kbs`

返回所有**未删除**库（含各状态）的基本信息：

```json
[
  {"kb_id": "20261218_095651_98ebafc7", "name": "测试说明书",
   "summary": "涵盖故障代码E1和清洁保养", "status": "ready",
   "chunk_count": 3, "source_doc": "manual.pdf", "doc_version": "v1.2",
   "updated_at": "2026-12-18T09:56:51+08:00"}
]
```

### `POST /api/kbs/import`

`multipart/form-data`，表单字段：

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | 知识库名称 |
| `summary` | 是 | 摘要（可为空字符串） |
| `keep_source` | 否 | `true`/`false`，默认 false |
| `doc_version` | 否 | 文档版本；可选，空串归一为 null，超过 200 字符截断 |
| `file` | 二选一 | 上传的文件（PDF/HTML/MD/TXT；PDF 扫描件会自动 OCR） |
| `url` | 二选一 | 可下载的 http/https URL |

`file` 和 `url` 必须且只能提供一个；上传文件大小受 `max_download_bytes` 限制。

响应（异步提交）：

```json
{"kb_id": "20261218_100203_a1b2c3d4", "status": "building", "duplicate": false}
```

如果同类型+md5 已存在，返回 `duplicate: true` 和已有 `kb_id`。

`curl` 示例：

```bash
# 鉴权头（如启用）
TOKEN=secret

# 上传文件
curl -X POST http://127.0.0.1:8080/api/kbs/import \
  -H "X-KB-Token: $TOKEN" \
  -F "name=XX洗衣机说明书" \
  -F "summary=涵盖安装、故障代码E1-E8" \
  -F "keep_source=false" \
  -F "file=@/abs/path/manual.pdf"

# URL
curl -X POST http://127.0.0.1:8080/api/kbs/import \
  -H "X-KB-Token: $TOKEN" \
  -F "name=XX说明书" \
  -F "summary=" \
  -F "url=https://example.com/manual.pdf"
```

### `GET /api/kbs/{kb_id}`

返回知识库详情（字段同 MCP `kb_get`）：`kb_id`、`name`、`summary`、`status`、`source_type`、`source_ref`、`source_name`、`file_type`、`file_size`、`chunk_count`、`keep_source`、`created_at`、`updated_at`、`completed_at`、`error`，以及 `doc_version`、`source_doc`、`imported_at`、`kb_updated_at` 等别名。

回收站中的 id 返回 404。

### `PATCH /api/kbs/{kb_id}`

修改 `name`、`summary` 和/或 `doc_version`（JSON body，至少提供一个）：

```bash
curl -X PATCH http://127.0.0.1:8080/api/kbs/<kb_id> \
  -H "X-KB-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"新名称","summary":"新的摘要","doc_version":"v2"}'
```

状态规则：

- `pending_summary` + 非空 summary → `ready`（写入 catalog，可被 `find`/`query`）
- `ready` + 清空 summary → `pending_summary`（从 catalog 移除）
- 其他状态（`building`/`failed`）只修改字段，不改状态（`building` 期间提前填的 summary 会在构建收尾时生效）
- 名称/摘要变化会同步刷新 catalog FTS
- `doc_version` 可编辑，空串/`null` 表示清空；它不触发状态变化也不影响 catalog

返回更新后的详情对象。

### `DELETE /api/kbs/{kb_id}`

移入回收站（不物理删除）：

```json
{"kb_id": "...", "trashed": true}
```

`building` 库被删除时会立即标记为 `failed`（error 说明在构建期间被移入回收站）。返回 404 如果库不存在或已在回收站。

### `GET /api/trash`

回收站列表（字段：`kb_id`、`name`、`summary`、`status`、`trashed_at`）。

### `POST /api/trash/{kb_id}/restore`

从回收站恢复，返回恢复后的详情对象。恢复 `ready` 库会重新加入 catalog；`failed` 库恢复后仍是 `failed`（需要重新导入才能可用）。目录不存在/已在目标位置会返回相应错误。

### `DELETE /api/trash/{kb_id}`

彻底删除：删除回收站目录、staging/tmp 残留和 SQLite 记录：

```json
{"kb_id": "...", "purged": true}
```

不可恢复。只对回收站中的库有效。

### `POST /api/query`

在指定 ready 库内执行混合检索。JSON body：

```json
{"kb_id": "20261218_095651_98ebafc7", "query": "故障代码 E1 怎么解决", "topk": 5, "context": 0}
```

返回与 MCP `kb_query` 相同的 envelope：

```json
{
  "results": [
    {"text": "...", "chunk_index": 0, "score": 0.0328,
     "kb_id": "20261218_095651_98ebafc7", "name": "测试说明书",
     "vector_similarity": 0.5522}
  ],
  "confidence": "high",
  "reason": null,
  "kb_meta": {
    "kb_id": "20261218_095651_98ebafc7", "name": "测试说明书",
    "source_doc": "manual.pdf", "doc_version": "v1.2",
    "imported_at": "...", "kb_updated_at": "..."
  }
}
```

- `topk` 默认 5，必须为正整数
- `context` 默认 0（0–50）；>0 时每条 result 带 `context_before`/`context_after`
- results 不做阈值过滤；`confidence=none` 时可能仍返回低分结果；WebUI 会显示 confidence 并在 none 时提示“未找到高置信内容”
- 库不是 `ready` → 409 `KB_NOT_READY`
- embedding 服务不可用 → 502 `EMBEDDING_FAILED`（不降级）

```bash
curl -X POST http://127.0.0.1:8080/api/query \
  -H "X-KB-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"kb_id":"20261218_095651_98ebafc7","query":"故障代码E1","topk":3}'
```

---

## 注意事项

- Web API 是 WebUI 的后端；开启 `web.auth` 时只持有 token 的人才能调用；如暴露到局域网，请使用强 token 或做反向代理/HTTPS。
- 所有修改/删除操作只在这里提供；CLI/MCP 不暴露这些能力（见 [MCP.md](MCP.md)、[CLI.md](CLI.md)）。
- 构建是异步的：`POST /api/kbs/import` 返回后需要轮询 `GET /api/kbs/{kb_id}` 看状态变化；worker 由 `kb-web` 进程托管。
- 前端构建产物位置可用 `KB_WEB_DIST` 覆盖；默认使用仓库的 `web/dist`。
