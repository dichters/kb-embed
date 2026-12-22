# 部署指南

本文面向把 KB 部署到一台 Linux 机器（本机或服务器）的读者；示例中 `/ABS/PATH/TO/kb` 替换为实际仓库路径，`YOUR_USER` 替换为运行服务的系统用户。

## 1. 前置条件

- Python 3.10+ 和 [`uv`](https://docs.astral.sh/uv/)
- Node.js 18+（只构建前端时需要；构建产物需同步到包内 `src/kb/web_dist` 再打包）
- 自行提供的 OpenAI-compatible embedding 服务（配置见 [CONFIG.md](CONFIG.md#embedding-服务契约openai-compatible)）
- 扫描件 PDF 的 OCR 使用 CPU 的 Indra OCR（`uv sync` 已安装）。首次 OCR 需下载约 110MB 模型到 HuggingFace 缓存；离线部署可预先准备模型目录并在配置里设置 `ocr.model_dir`（受 `HF_ENDPOINT` 影响下载源）
- 可选：`systemd`（用户服务）用于常驻 `kb-web`
- 数据库/索引都在本地磁盘；建议数据目录所在盘有足够空间并纳入备份

> 目前 `kb-web` 与 worker 是同一个进程。MCP/CLI 的 `import` 需要 `kb-web` 在运行（构建任务由它处理）。

## 2. 安装

### 方式 A：从 PyPI 安装（推荐给使用者）

```bash
uv tool install kb-embed
# 或 pip install kb-embed

kb --help
kb skill --install ~/.hermes/skills/kb   # 按目标 agent 调整目录
```

用户需自行提供 OpenAI-compatible embedding 服务并在配置中填写（见 [CONFIG.md](CONFIG.md)）。`kb-web` 自动使用包内的 `web_dist`。

### 方式 B：从源码安装（开发/部署机）

```bash
cd /ABS/PATH/TO/kb
uv sync

cd web
npm install
npm run build
cd ..

# 打包/发布用：把构建后的前端同步进包内
rm -rf src/kb/web_dist && cp -r web/dist src/kb/web_dist
```

如果环境不允许写 `~/.cache` / npm 缓存，可设置：

```bash
export UV_CACHE_DIR="$PWD/.cache/uv"
export npm_config_cache="$PWD/.npm"
```

验证命令入口：

```bash
.venv/bin/kb --help
.venv/bin/kb-mcp --help
.venv/bin/kb-web --help || true
```

## 3. 配置

```bash
mkdir -p ~/.config/kb
cp config.example.yaml ~/.config/kb/config.yaml
```

按环境修改：

- `data_dir`：建议放在 SSD/有备份的磁盘（默认 `~/kb_data`）
- `embedding.url`
- `web.host` / `web.port`：默认 `127.0.0.1:8080`
- 如需局域网访问：设置 `web.host: 0.0.0.0`（或具体网卡地址）并设置 `web.auth.enabled: true` + 强随机 `web.auth.token`

`KB_CONFIG` 可指定其他配置文件路径（见 [CONFIG.md](CONFIG.md)）。

## 4. 运行 `kb-web`

方式一：手动前台运行（开发/调试）

```bash
cd /ABS/PATH/TO/kb
uv run kb-web
```

方式二：systemd 用户服务（推荐常驻）

仓库提供示例 [`deploy/kb-web.service`](../deploy/kb-web.service)；复制后按你的路径修改 `WorkingDirectory`、`Environment` 和 `ExecStart`：

```bash
cp /ABS/PATH/TO/kb/deploy/kb-web.service ~/.config/systemd/user/kb-web.service
# 编辑 ~/.config/systemd/user/kb-web.service，把 WorkingDirectory / ExecStart / Environment 改成实际路径和配置路径
systemctl --user daemon-reload
systemctl --user enable --now kb-web.service
systemctl --user status kb-web.service --no-pager
journalctl --user -u kb-web.service -f
```

示例 unit 做了两件事：

- `Environment=KB_CONFIG=...`：与 CLI/MCP 使用同一配置（如果使用默认配置，可去掉这行）
- `After/Wants=network-online.target`；如果你的 embedding 服务是独立 systemd 服务，可自行追加 `After=`；示例 unit 不绑定具体 embedding 实现

验证健康检查：

```bash
curl -fsS http://127.0.0.1:8080/healthz
# {"status":"ok","version":"0.1.0"}
```

若启用了认证，访问 WebUI 时点击右上角「令牌」填入 token（或让 API 请求带 `X-KB-Token`）。如不启用认证，**不要**把端口暴露到不可信网络。

### 可选：反向代理 / SSH 隧道

- 最安全：`web.host: 127.0.0.1`，本地通过 `ssh -L 8080:127.0.0.1:8080 user@host` 访问
- 暴露局域网/公网时：用 Nginx/Caddy 做 TLS 和访问控制，同时开启 `web.auth`

## 5. 配置 MCP / CLI

- CLI：直接 `uv run kb ...` 或 `.venv/bin/kb ...`；确保使用同一份配置（`KB_CONFIG` 或默认路径）
- MCP：按 [MCP.md](MCP.md) 给客户端配置 `.venv/bin/kb-mcp` 绝对路径；**务必让 MCP 子进程的配置指向同一个 `data_dir`**
- Agent skill：把 `skills/kb/` 复制到目标 agent 的 skill 目录（Hermes 为 `~/.hermes/skills/`），按 [SKILL.md](../skills/kb/SKILL.md) 调整 `KB` 变量/可选 PATH；推荐优先用 CLI + skill 接入
- 自检：
  ```bash
  .venv/bin/python scripts/mcp_smoke.py --config ~/.config/kb/config.yaml
  .venv/bin/kb-mcp --check
  ```

## 6. 备份与恢复

需要备份的内容都在 `data_dir`（默认 `~/kb_data`）：

- `meta.db`（SQLite，状态与元数据）
- `<kb_id>/index.lance/`（每个库的向量+FTS 索引）
- `.trash/`（回收站）
- `<kb_id>/source.<ext>`（若 `keep_source=true`）
- `catalog.lance/` 可由 `meta.db` 重建；但建议一起备份

建议停 `kb-web` 后拷贝；或使用 SQLite 在线备份。示例：

```bash
systemctl --user stop kb-web.service
tar -czf kb_data-$(date +%F).tgz -C "$HOME" kb_data
systemctl --user start kb-web.service
```

恢复时停服务、解压回 `data_dir`、启动服务。`catalog.lance` 若缺失或不一致，服务启动/后续写操作会重建或可手动重建（见 [ARCHITECTURE.md](ARCHITECTURE.md)）。

## 7. 升级

```bash
cd /ABS/PATH/TO/kb
git pull
uv sync
cd web && npm install && npm run build && cd ..
systemctl --user restart kb-web.service
```

说明：

- 没有通用迁移框架；`doc_version` 列会在启动时自动检测并用 `ALTER TABLE` 轻量迁移；其他 schema 变更仍以发布说明为准，升级前先备份
- 升级 pypdfium2 或切块参数后：已建库不会自动按新切块策略重建；需要重新导入（或保留旧索引）
- 前提仍是备份 `data_dir`

## 8. 故障排查

### 服务启动失败

```bash
journalctl --user -u kb-web.service -n 100 --no-pager
# 或前台运行查看错误：
cd /ABS/PATH/TO/kb && uv run kb-web
```

常见原因：

- 配置文件 YAML 语法错误，`web.auth.enabled=true` 但 token 为空，embedding 配置非法
- 端口被占用（`ss -ltnp | grep 8080`）
- 前端 `web/dist` 未构建：页面会提示构建命令；执行 `cd web && npm install && npm run build`
- 数据目录无写权限（检查 `data_dir` 的属主/权限，建议 `0700`）

### WebUI 打不开 / 401

- 确认访问的是配置中的 host/port
- 如果开启了 `web.auth`，在页面右上角填写令牌；或 curl 带 `X-KB-Token`
- 远程访问需要 SSH 隧道或把 `web.host` 设为对应地址

### 导入一直 `building`

- `kb-web` 未运行或使用了不同配置/数据目录
- 查看 `kb_status` 的 `error`；检查 worker 日志
- 服务重启时遗留的 `building` 任务会被标记为 `failed`（需要重新导入）

### `pending_summary` 无法查询

- 这是设计行为：`summary` 为空不算完成。请在 WebUI 详情里补 summary 并保存，状态变 `ready` 后再查询

### 查询报 `EMBEDDING_FAILED`

- 运行 `kb-mcp --check`（或 curl `POST {embedding.url}/embeddings`）检查 OpenAI-compatible embedding 服务
- 确认 `embedding.url`（base URL，通常包含 `/v1`）、`embedding.model`、`embedding.dim`（默认 512）
- 旧 `/health` + `/embed` 协议已移除；服务需提供标准 `/embeddings` 端点
- 当前不做纯 FTS 降级

### 扫描件 PDF 构建失败 / OCR 报错

- 检查 `ocr.enabled` 和 `ocr.mode`（默认 `fallback`：仅文本层为空/过短时 OCR）
- 首次 OCR 需要下载 Indra 模型：确认可访问 HuggingFace（可设置 `HF_ENDPOINT`）或通过 `ocr.model_dir` 指定本地模型目录
- 查看 `kb_status` 的 `error` 与 worker 日志；`EXTRACTION_FAILED` 一般表示文本层与 OCR 都未提取到文字
- OCR 走 CPU，与 embedding 服务不冲突；多页大文档会明显更慢

### 回收站/删除相关

- 删除只能在 WebUI（或带 token 的 Web API）；CLI/MCP 不暴露
- 彻底删除不可恢复；误删可尝试从备份恢复

### 其他

- 运行全部测试：`uv run pytest -q`
- MCP 自检：`.venv/bin/python scripts/mcp_smoke.py --config ...`
- 完整自检：`.venv/bin/kb-mcp --check`
- confidence 阈值校准：`.venv/bin/python scripts/eval_confidence.py --input queries.json`
- 详细接口/配置/架构文档见 [README](../README.md) 的文档索引
