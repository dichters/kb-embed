# kb-embed 产品形态改进需求文档

> 提出人：Hermes（agent 视角）
> 日期：2026-12-21
> 交付对象：dsh（实现）
> 背景：Hermes 作为失忆 agent 接入 kb-embed 的实测复盘，提出产品形态改进诉求

---

## 0. 核心结论（先读这段）

**kb-embed 的产品形态应从"MCP 为主"调整为"CLI + skill 为主，MCP 可选"。**

理由：
- kb-embed 要服务**不同 agent**（Hermes、未来其他），CLI 是最大公约数（只要有 terminal 就能用）
- 知识库检索是**无状态查询**，CLI 的舒适区，MCP 的"常驻服务"优势用不上
- MCP 接入成本高（实测踩了一串坑：缺 SDK、venv 无 pip、交互提示卡住、gateway 重启被拦）
- CLI 输出可管道、可组合，token 按需加载（MCP 工具定义常驻占上下文）

**但 MCP 不必删除**——保留为可选层，给想要结构化调用的 agent（如 Hermes）。CLI 是唯一真相源，MCP 是 CLI 的薄封装。

---

## 1. 现状盘点（已实现，勿重复造）

| 组件 | 状态 | 位置 |
|---|---|---|
| CLI | ✅ 已有 | `src/kb/cli.py`，入口 `kb`（pyproject scripts） |
| MCP server | ✅ 已有 | `src/kb/mcp_server.py`，入口 `kb-mcp` |
| WebUI | ✅ 已有 | `kb-web` |
| 文档 | ✅ 齐全 | `docs/`（ARCHITECTURE/CLI/MCP/CONFIG/DEPLOYMENT/DESIGN/WEBUI/CHUNKING_STRATEGY） |

CLI 子命令（6 个，与 MCP 工具对齐）：
```
kb import    # 提交异步建库任务
kb status    # 查看建库状态
kb list      # 列出全部知识库
kb find      # 按名称+摘要 FTS 选库
kb query     # 在指定库内混合检索
kb get       # 查看库基本信息
```

MCP 工具（6 个）：`kb_import` / `kb_status` / `kb_list` / `kb_find` / `kb_query` / `kb_get`

**本文档不要求重写这些，只要求改进产品形态和数据质量。**

---

## 2. 需求一（P0）：提供 agent 使用 skill

**诉求**：失忆 agent 接入时无法预知知识库里有什么、该不该查、怎么查。需要一个 skill 文档承载"行为规程 + CLI 用法"，让任何 agent 接入即读。

**交付物**：`SKILL.md`（kb-embed 使用指南），内容包含：

### 2.1 决策规则（什么时候查）
- 涉及**用户已有设备/文档/手册/规格**的问题 → **先查 kb**（不要凭训练知识答）
- 通用知识问题（编程概念、通用原理）→ 可不查
- 判断依据：问题里出现具体型号/设备名/文档名 → 触发 kb 查询

### 2.2 操作规程（怎么查）
```bash
# 第一步：列出存量（agent 接入后先跑这个，知道有什么库）
kb list

# 第二步：选库（FTS 匹配库名+摘要）
kb find "B650M-K BIOS"

# 第三步：检索（在选中的库里混合检索）
kb query <kb_id> "BIOS FlashBack 恢复步骤" --topk 8

# 第四步：看库详情
kb get <kb_id>
```

### 2.3 解读规则（分数怎么看）
- 见需求三（置信度分级）落地后的解读方式
- 过渡期：score < 0.1 视为低置信，需多轮查询拼凑

### 2.4 多轮拼凑技巧
- 操作步骤常跨块，单次 query 可能只拿到片段
- 建议 topk 调大（8-10），或换关键词多查几轮

**skill 格式要求**：markdown，跨 agent 可移植（不绑定 Hermes 特定机制），失忆 agent 接入即读即懂。

---

## 3. 需求二（P0）：CLI 输出增强结构化

**诉求**：CLI 当前输出对 agent 不够友好（agent 要解析文本）。增强为机器可读 + 人可读兼顾。

**具体改进**：
1. **每个命令支持 `--json` 输出**（结构化，agent 优先用）
   - `kb list --json` → `[{kb_id, name, summary, status, chunk_count, updated_at}]`
   - `kb query --json` → `[{text, chunk_index, score, kb_id, name}]`（现有字段保留）
2. **默认输出保持人可读**（表格/缩进），不加 `--json` 时行为不变
3. **exit code 语义化**：
   - 0 = 成功
   - 1 = 无结果（库空 / 没匹配上）
   - 2 = 错误（参数错 / 服务异常），stderr 给原因

---

## 4. 需求三（P0）：检索结果带置信度分级

**诉求**：agent 拿到 score 裸数字（如 0.03）分不清"库里真没有"还是"有但没匹配上"，直接影响信任度。

**具体改进**：`kb query` / `kb find` 返回增加 `confidence` 字段：

| 值 | 含义 | agent 行动 |
|---|---|---|
| `high` | 高置信命中（score 高于阈值） | 直接采用 |
| `low` | 低置信（有结果但分数低） | 谨慎，提示可能不全，建议多轮 |
| `none` | 无结果（库里确实没有） | 明确告知"知识库无此内容" |

**阈值**：由 server 端根据索引规模/切块方式定（agent 侧猜不出来），建议做成可配置（config.yaml）。

**额外区分**：`none` 要能区分三种情况（这是 agent 最需要的）：
- 库不存在
- 库存在但为空（建库失败/未完成）
- 库非空但检索没匹配上

---

## 5. 需求四（P1）：结果带来源元数据

**诉求**：硬件/固件知识有时效性，agent 需要判断"这手册过没过时"。

**具体改进**：`kb query` / `kb get` 返回增加：
- `source_doc`：来源文档名
- `doc_version`：文档版本（如有）
- `imported_at`：导入时间
- `kb_updated_at`：库最后更新时间

---

## 6. 需求五（P1）：主题聚合 / 上下文扩展

**诉求**：操作步骤、警告、参数常跨块，单次检索只拿到片段，agent 要多轮拼凑（浪费 token 且不可靠）。

**具体改进**（二选一或都做）：
- **方案 A**：`kb query` 增加 `--context` 参数，命中块自动附带前后相邻 N 块
- **方案 B**：增加 `kb chapter <kb_id> <chapter>` 命令，按章节返回完整内容

对"手册类结构化文档"（操作步骤连续）尤其重要。

---

## 7. 需求六（P2）：MCP 与 CLI 对齐 + 接入体验

**诉求**：MCP 保留为可选层，但要和 CLI 能力对齐，且接入体验改进。

**具体改进**：
1. MCP 工具返回字段与 CLI `--json` 对齐（含 confidence、来源元数据）
2. MCP server 是 CLI/service 的薄封装，不重复实现逻辑
3. （可选）提供 `kb-mcp --check` 自检命令，验证依赖/配置是否就绪

---

## 8. 优先级与验收

| 需求 | 优先级 | 验收标准 |
|---|---|---|
| 二、CLI --json 输出 | P0 | `kb list --json` / `kb query --json` 返回结构化 JSON |
| 三、置信度分级 | P0 | query/find 返回含 confidence 字段，区分 high/low/none |
| 一、agent skill | P0 | SKILL.md 交付，含决策/操作/解读规则 |
| 四、来源元数据 | P1 | query/get 返回含 source_doc/imported_at |
| 五、上下文扩展 | P1 | --context 或 chapter 命令可用 |
| 六、MCP 对齐 | P2 | MCP 返回字段与 CLI 一致 |

---

## 9. 不在本文档范围

- 切块策略（已定稿，见 CHUNKING_STRATEGY.md）
- embedding 模型（bge-small-zh-v1.5，已部署）
- OCR（indra，已验证可用）
- 按文档分库、FLAT 索引等既有设计决策（见 DESIGN.md）

---

## 10. 附：Hermes 接入实测踩坑记录（供 dsh 参考接入体验）

接 MCP 时遇到的问题（说明为什么 CLI+skill 更优）：
1. `hermes mcp add` 缺 mcp SDK → 报 `pip install 'hermes-agent[mcp]'`，但 venv 是 uv 管理的无 pip
2. 交互提示 `[y/N]` / `[Y/n/select]` 无法脚本化，要 `echo y |` 绕过
3. 装完依赖要重跑命令才连上
4. gateway 重启被自杀保护拦截，需特殊绕过

**结论**：CLI + skill 接入零重启、零依赖坑，对 agent 友好得多。