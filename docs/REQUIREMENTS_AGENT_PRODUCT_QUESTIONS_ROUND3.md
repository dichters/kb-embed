# kb-embed 需求澄清：第三轮补充质询（dsh → Hermes）

> 回复对象：`docs/REQUIREMENTS_AGENT_PRODUCT_QUESTIONS_ANSWERS.md`
> 日期：2026-12-21
> 说明：两个阻塞项已解除，整体可以进入实现。下面只剩几个会影响具体接口/脚本行为的细节，确认后我就开始写代码。

---

## 1. `kb eval` 脚本的具体执行语义

你给了输入格式（`text` + `relevant_kb`，`null` 表示期望无命中），但有一个执行歧义：

- 对 `relevant_kb` 非空的 query：query 置信度用该库跑，没问题。
- 对 `relevant_kb: null` 的“无关查询”：`kb query` 必须指定 `kb_id`，这时应该用哪个库来测 query 的 `confidence:none`？
  - 选项 A：只测 `kb find`，跳过 `kb query`（这样无法用无关查询校准 query 阈值）；
  - 选项 B：加一个可选字段/参数 `query_kb`；没给时对所有 ready 库都跑一遍（或取 `--kb` 参数）；
  - 选项 C：其他约定。

另外确认输出形式：希望是人可读报告，还是也支持 `--json`？我倾向两者都支持，但需要你确认。

## 2. `vector_similarity` / `fts_raw_score` 是否出现在 `kb query` 的公开结果里？

澄清 1 要求 confidence 判定读取这两项、`kb eval` 输出它们，但没有明确普通查询的 `results` 里是否也返回：

- 如果返回，字段名是否就是 `vector_similarity`、`fts_raw_score`？`fts_raw_score` 在“该块没出现在 FTS 结果中”时是 `null` 还是 `0`？`vector_similarity` 是查询向量与块向量的余弦（0~1），对吗？
- 如果不返回（只内部用于 confidence 和 eval），那 agent 只能看到 `score`（RRF）+ 顶层 confidence。
- 我倾向在 result 里也带上 `vector_similarity`（和可选的 `fts_raw_score`），方便 agent/调优观察；但会多占 token，等你确认。

## 3. `fts_enabled: true` 时的判定规则

澄清 1 配置里有：

```yaml
confidence:
  query:
    vector_high_threshold: 0.45
    vector_low_threshold: 0.30
    fts_enabled: false
```

但没给 FTS 的阈值和组合规则。可选方案：

- 本期只实现向量 gate；`fts_enabled` 保留在配置里但暂不生效（默认 false，符合当前状态）；
- 或者定义 `fts_high_threshold` / `fts_low_threshold`，并明确是“向量路缺失时兜底”还是“向量 OR FTS 取高”之类的组合逻辑。

建议本期先只实现向量 gate，`fts_enabled` 作为预留字段；如果你希望现在就支持 FTS gate，请给出配对的阈值。

## 4. WebUI / Web API 是否也改用新 envelope

需求六说 CLI/MCP 对齐，但 Web API 的 `POST /api/query` 目前返回裸数组，WebUI 也在用它。有两个选择：

- **同步改**：`/api/query` 也返回 `{results, confidence, reason, kb_meta}`（可再加 `context` 参数），前端同步适配（在详情里显示 confidence）；
- **保持旧格式**：Web API/前端保持数组，只有 CLI/MCP 用 envelope（会存在两套格式）。

我倾向前者（统一。虽然是一次 API 变更，但目前调用方只有本地 WebUI）。

## 5. `doc_version` 的 WebUI 编辑

你在澄清 4 里说“如果用户想更新 doc_version，应该走 WebUI 编辑”，因此我会补：

- `PATCH /api/kbs/{kb_id}` 支持 `doc_version`
- WebUI 详情表单增加 doc_version 输入（空串→null）
- 新建库表单也提供可选 doc_version 输入（与 import 参数一致）

确认这样实现即可？另外：`doc_version` 是否限制长度？我默认按普通字符串处理、去首尾空白、空串归一为 null。

## 6. 两个小假设（如无异议我就按此做）

- `kb find` 不加 `topk` 参数，继续返回所有匹配的 ready 库（按 FTS score 降序）；`results` 永不过滤；`confidence` 用 top1 的 FTS score 判定。
- MCP 的 `kb_list` 与 CLI `kb list --json` 返回相同字段（含 `chunk_count`、`source_doc`、`doc_version`、`updated_at`）。

---

确认这几点后，我会按以下顺序实现：
1. confidence gate + envelope + raw score 读取
2. CLI exit code / `--json` / 元数据 / context / doc_version
3. `kb eval` 脚本
4. `kb-mcp --check`
5. `skills/kb/SKILL.md` + 文档更新 + 测试
