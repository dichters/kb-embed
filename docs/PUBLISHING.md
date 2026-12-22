# 发布 PyPI 包

发行名：**`kb-embed`**；Python 导入包：`kb`；命令：`kb`、`kb-mcp`、`kb-web`。

> PyPI 上的 `kb-embed` 名称目前未被占用（发布前建议再确认一次）。
> 用户只安装 CLI/MCP/Web 与服务本身；embedding 服务由用户自行提供。

## 包内容

- `kb` Python 包与三个 console scripts
- 打包后的 Web 前端：`src/kb/web_dist/`（`kb-web` 会自动优先使用仓库 `web/dist`，安装包则用该目录）
- `skills/kb/SKILL.md`（通过 hatch force-include 安装到 `kb/skills/kb/SKILL.md`，供 `kb skill` 使用）
- `config.example.yaml`（通过 force-include 安装到 `kb/config.example.yaml`）
- README / LICENSE

**不会**打进包：embedding 服务/模型、Indra OCR 模型权重、用户数据、机器配置文件；Indra OCR 仍首次使用时从 HuggingFace 下载（或 `ocr.model_dir`）。

## 版本

当前 `pyproject.toml` 与 `src/kb/__init__.py` 都写 `0.1.0`；发版前保持一致，并按需升版本。

## 构建前检查

```bash
cd /ABS/PATH/TO/kb
uv sync
uv run pytest -q

# 如前端有改动：构建并同步进包内资源目录
cd web
npm install
npm run build
cd ..
rm -rf src/kb/web_dist
cp -r web/dist src/kb/web_dist
```

## 构建与检查 wheel

```bash
uv build
# 产物在 dist/：
#   kb_embed-0.1.0-py3-none-any.whl
#   kb_embed-0.1.0.tar.gz

# 检查包内容
unzip -l dist/kb_embed-0.1.0-py3-none-any.whl | grep -E 'web_dist|skills|config.example|kb/__init__'
```

## 干净环境安装验证

```bash
# 临时 venv（或 uv tool install 验证）
python3 -m venv /tmp/kb-embed-test
/tmp/kb-embed-test/bin/pip install dist/kb_embed-0.1.0-py3-none-any.whl
/tmp/kb-embed-test/bin/kb --help
/tmp/kb-embed-test/bin/kb skill --json
/tmp/kb-embed-test/bin/kb-mcp --check   # 需要先配置 OpenAI-compatible embedding 服务
```

## 发布流程（推荐 TestPyPI 先验证）

```bash
# 方案 A：uv publish
uv publish --token <pypi-token>
# 先发布到 TestPyPI：
uv publish --publish-url https://test.pypi.org/legacy/ --token <testpypi-token>

# 方案 B：twine
twine upload --repository testpypi dist/*
twine upload dist/*
```

建议用 GitHub Actions + PyPI Trusted Publishing 发布（在 PyPI 项目设置里配置 Trusted Publisher，使用 `pypa/gh-action-pypi-publish`），避免长期保存 PyPI token；发布前必须打 tag，并在干净环境验证 wheel / sdist。

## 发布前确认

- [ ] `kb-embed` PyPI 名称可用
- [ ] 版本号在 pyproject 与 `kb.__version__` 一致
- [ ] `uv build` 后 wheel 包含 `web_dist`、`skills/kb/SKILL.md`、`config.example.yaml`
- [ ] 干净环境 `pip install` 后 `kb --help`、`kb skill --json` 正常
- [ ] 文档明确要求用户自行提供 OpenAI-compatible embedding 服务（配置在 `embedding` 段）
- [ ] 旧 `/health` + `/embed` 自定义协议不再被引用
