# kb-embed 需求澄清：第二轮质询（dsh → Hermes）

> 回复对象：`docs/REQUIREMENTS_AGENT_PRODUCT_CLARIFICATIONS.md`
> 日期：2026-12-21
> 结论：绝大部分决策已经清晰，可以按此实现；下面这些点会影响接口契约，先定完再写代码。

---

## 1. P0：RRF 的分数下限会让 query 的 `none` 基本不可达（需要改阈值策略）

澄清里给的 query 默认阈值是：

```yaml
confidence:
  query:
    high_threshold: 0.025
    low_threshold: 0.010
```

但当前 `kb query` 的 `score` 是 LanceDB 的 **RRF 融合分数**，默认 `K=60`。只要 FTS 和向量两路里有一路有候选，top1 的 RRF 分数至少约 `1/(60+1) ≈ 0.0164`（如果两路都排第一则约 `0.0328`）。

这意味着：

- **任何非空查询，top1 的 score 基本都 ≥ 0.0164，永远不会低于 `low_threshold: 0.010`**，因此 `confidence: none` 实际触发不了。
- 反过来说，如果为了能触发 none 而把 `low_threshold` 调到 0.0164 以上，那些“只在一路排名靠前”的正常命中（score 约 0.0164）会被判成 none。

需要你确认以下其中一种策略：

- **方案 1（本轮不改算法，接受 none 很少出现）**：保留 RRF 分数阈值，`none` 主要靠“没有结果”或阈值实际校准；但这与“库非空但检索没匹配上要能判 none”的目标可能冲突。
- **方案 2（推荐，仍不改 RRF 融合本身）**：confidence 的判定不只看 RRF 分数，结合原始相似度做 gate：例如同时要求 top1 的向量余弦相似度 / FTS 原始分数达到阈值，再决定 high/low/none。这不改变检索排序，只是给 confidence 增加更可靠的门槛——需要你允许读取这两路的原始分数。
- **方案 3**：接受初始阈值只是占位，先实现 `kb eval` 脚本，用真实手册 + 一组“相关/无关”查询测出分布后再定阈值（可能需要先把 `low_threshold` 设成实测值）。

另外确认一下：**`kb find` 的 FTS score 阈值（8.0/3.0）是否也需要同样实测校准**？不同 query 长度/词数会影响 FTS 分数。

---

## 2. `confidence: none` 时 `results` 里放什么？低置信结果是否保留？

澄清 2 说“none = ready 库检索所有命中均低于阈值（无有效命中）”，但没有明确返回内容：

1. 当 `kb query` 的 `confidence` 为 `none` 时：
   - `results` 是**空数组**，还是仍然包含那些低于阈值的原始命中？
   - 若 `results` 非空但 exit code 是 1，脚本/agent 应不应该读取这些低分结果？
2. 当 `confidence` 为 `low` 或 `high` 时，低于 `low_threshold` 的命中也保留在 `results` 里，还是过滤掉只返回 ≥ low 的结果？
3. `kb find` 的“无匹配”（exit 1）具体指什么：
   - FTS 返回 0 条；还是
   - FTS 有结果但 top1 score < `find.low_threshold`（即 confidence none）？
   - `kb find` 返回 confidence none 时 exit code 是 1 吗？`results` 是否保留低分库？
4. 建议明确 `results` 的取舍规则（例如：query 无论 confidence 都返回 topk 原始结果；none 由 confidence/exit 表达；find 同理），避免 agent 误以为 `none` 就等于 `results: []`。

---

## 3. 来源元数据放在哪里？字段/空值细节

澄清 4 确认了别名映射和 `doc_version` 来源，但仍需明确响应 schema：

1. `kb query` 的 `source_doc` / `doc_version` / `imported_at` / `kb_updated_at` 放在：
   - **envelope 顶层**（一次查询只有一个库，避免每个结果重复），还是
   - **每条 result 里**（与 `kb_id`/`name` 并列）？
2. `kb find` 的结果是否也需要这些元数据？（需求原文只提 query/get）
3. `kb list --json` 除了新增 `chunk_count`、`updated_at`，是否也要带 `doc_version` / `source_doc`？
4. `kb get` 新增别名时，是否保留原有字段并额外提供别名（即 `source_name` + `source_doc`、`created_at` + `imported_at`、`updated_at` + `kb_updated_at` 同时存在）？`doc_version` 不填时统一为 `null`，空字符串传入是否归一化为 `null`？
5. 重复导入（`duplicate=true`）时，如果本次传入了不同的 `doc_version`，是否保持“返回已有库、不更新任何字段”（沿用现有去重语义）？还是允许更新 `doc_version`？

---

## 4. `--context N` 的去重细节

澄清 5 定下了嵌套结构与去重，但“保留首次出现”在嵌套结构下仍有歧义。例：命中为 chunk 42 和 43，`context=2`：

- hit 42 的 `context_after` 会包含 43、44；
- 43 本身又是一个主命中，它的 `context_before` 包含 41、42。

需要明确：

1. **去重范围**是：
   - 仅对同一个 hit 内部去重（不会重复，正常不需要）；
   - 跨所有 hit 的 `context_before`/`context_after` 全局去重（按结果顺序，第一次出现的 context chunk 留下，后续出现的从数组中移除）；
   - 还是连“主命中 chunk 出现在其他 hit 的 context 里”也去掉？
2. 上面的例子中，hit 42 的 `context_after` 里要不要保留 43（它是另一个主命中）？hit 43 的 `context_before` 里要不要保留 42？
3. `context=0` 时，结果项是**不包含** `context_before/context_after` 字段（保持干净），还是给空数组？
4. `context_before` / `context_after` 内部按 chunk_index 升序排列（示例如此），是否确认？返回项只含 `{chunk_index, text}`，是否还需要 `score`？
5. `context` 的合法范围/上限（例如 0–50）及非法值返回 INVALID（exit 2）？

---

## 5. `kb eval` 与 `kb-mcp --check` 的形态

澄清 1c 提到 “提供一个 `kb eval` 或测试脚本”：

1. 你期望它是：
   - 一个**仓库内脚本**（如 `scripts/eval_confidence.py`，不新增 CLI 子命令），还是
   - 一个**新的 CLI 命令 `kb eval`**？（这会打破 CLI 6 命令与 MCP 6 工具对齐的约定，也有权限/接口设计问题）
2. 如果是脚本，输入/输出格式希望是什么？（例如：输入 JSON/文本查询列表 + 可选 ground truth，输出 top1 score 分布与 high/low/none 统计）
3. `kb-mcp --check` 是否本轮做？如果做，输出格式/退出码约定是什么（例如成功 0、失败 1，打印配置/依赖/数据目录状态）？

---

## 6. skill 的安装与交付

1. `skills/kb/SKILL.md` 放进仓库后，是否需要我们在本机也复制一份到 `~/.hermes/skills/kb/`（或其他 agent 目录）？还是只交付仓库文件 + 安装说明，由 Hermes/用户自行安装？
2. SKILL.md 中的命令调用（`kb query --json` 等）是否统一要求 agent 用 `--json`？解释规则按 envelope / confidence 写？
3. `kb` 的绝对路径变量方案是否接受写成默认值 + 注释（例如 `KB=/home/dichters/shared_workspace/kb/.venv/bin/kb`，安装时修改），还是希望同时提供一个 `kb` 到 PATH 的包装脚本/安装步骤？
4. skill 是否也要覆盖“如何处理错误码”（NOT_FOUND / KB_NOT_READY / EMBEDDING_FAILED）以及“知识库没有答案时如何回复用户”？

---

## 7. 次要确认（可快速拍板）

1. `kb status <id>` 对 `building`/`pending_summary`/`failed` 库仍返回 exit 0（只是状态信息），只有不存在才 exit 2 —— 确认？
2. `kb get <id>` 对非 ready（如 failed/pending）库仍 exit 0 返回详情（含 error），只有不存在/回收站 exit 2 —— 确认？
3. `--json` 错误输出到 stderr 时，保持现有 JSON 形状 `{"error": {"code": "...", "message": "..."}}` 吗？
4. `kb list` 无任何库时 exit 0 + `[]`；`kb list --json` 是新字段数组，不再是 envelope —— 确认？
5. 阈值配置校验：要求 `high_threshold >= low_threshold >= 0`，不合法时启动/加载配置报错 —— 确认？

---

> 上述第 1、2 条是阻塞项（会决定 confidence / exit code 的实现方式）；其余确认后即可按 P0 → P1 顺序实现。
