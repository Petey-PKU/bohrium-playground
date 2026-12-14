# 作品说明：`research-kb-grounded-qa`（带版本和段落引用的科研知识库问答 Skill，v3.0）

## 一、好任务：解决什么真实问题，为什么值得做

科研知识库问答的核心痛点不是“找不到一段相关文字”，而是**“回答听起来合理，但引用的文件、版本或段落坐标准确性经不起回原文核对，或在无依据/权限受限时硬编答案”**：

1. **手工抄录坐标导致的错行、错页与引用幻觉**：模型手工抄写 `page`、`line_range`、`version_label` 与原文片段极易出错，导致第三方复核失败。
2. **版本混乱与冲突隐藏**：同一知识库里混有被行政备注废止的 `FINAL_v3`、现行权威版以及同级分叉文档，普通检索易把旧版数据当现行结论，或隐藏冲突。
3. **跨语言与别名改名漏召 vs 假命中压制拒答**：问题使用中文或别名，而证据在英文 PDF/表格中；同时若别名加权处理不当，又容易让提到文件名的无关问题误以为“证据充分”而漏报拒答。
4. **过重协议与误杀门禁反噬推理质量**：强迫模型写冗长嵌套草稿、用私有字段覆盖题目原生 `output_contract`、或把普通流程指令误当必填问答题、用单字母单位正则误杀跨版本对比与表头单位，都会打断正常推理并降低完成度与效率。

本 Skill（v3.0）通过**“坐标保真 `evidence_id` 索引 + 去重精简证据池 + 容错简写草稿与程序化引文装配 + 原生 `output_contract` 第一公民 + 严格区分硬阻断与可行动告警”**，既保障 100% 原文可回链，又显著降低 Agent 轮次与上下文摩擦。

---

## 二、好作品：v3.0 架构、关键流程、输入输出与适用条件

### 1. 极简 2 命令架构（高召回、低摩擦、原生契约优先）
- **零强制三方依赖**：纯 Python 3.9+ 标准库离线可运行，自动探测容器预装 PDF/OCR 工具（120s 全局 OCR 预算），轻度缺少 `%%EOF` 的 PDF 允许只读抢救提取，内置 OOXML XML 解析精准还原 XLSX 真实 `<row r>` 与稀疏列、CSV 物理行号。
- **Command 1（`scripts/kb_index_and_retrieve.py` — 全库审计、坐标索引与去重 5 池检索）**：
  - 全库只读盘点（4 元组权限检测 `chmod 000`、`/input` 软链隔离、严格机密隔离：`authorized_for_disclosure=false` 文件不向 `evidence_index.json` 与 CSV 泄露正文）。
  - 证据驱动的身份与偏序行政版本 DAG（支持 CSV/TSV/JSON/XLSX 别名表，中等文本相似度仅作为候选提示不强行误并）。
  - **去重 5 池检索与解耦拒答预警**：分池呈现 `Current`、`Conflicting`、`Admin`、`Historical` 与 `Blocked`；别名转发仅提升路由召回，不再掩盖无关提问的 `low_evidence_abstention_candidate` 预警。
  - 生成**去重精简版 `qa_dossier.md`**（每个被召回的 `evidence_id` 在 Evidence Bank 中仅展示一次原文，大幅压缩上下文体积）；同时提供支持字符偏移的 `--read-doc` 与 `--query` 按需查询工具。
  - 精准区分 `case.json`/`questions.json` 显式问题、真实问句与 `task.md` 流程建议，不再把 `- Report exceptions` 等普通操作步骤强塞进必填问答题单。
- **语义作答（写入 `/app/work/grounded_answers.json`）**：
  - 极简容错草稿接口：同时兼容 `evidence: ["E0012"]` 字符串简写、`{"id": "E0008", "role": "historical"}`、按题号映射的字典或完整 `claims[]`；缺省 `quote_anchor` 自动引用整块 `evidence_id`，自动补齐 `claim_id` 与无歧义 `support_status`。
  - 支持在草稿中用 `version_decisions` 基于工单/行政说明裁决 `fork_conflict`。
  - 通过 `contract_field_values` 自由提供任意原生 `output_contract` 字段（含 `summary`、`responses`、`answers`、`sources`、`verification`），或用 `native_result` 直接输出定制/闭合 schema。
- **Command 2（`scripts/verify_and_finalize_qa.py` — 程序化引文装配、原生投影与集成 8 门禁校验）**：
  - 自动解析 `evidence_id` 为完整权威引文（含 `file_path`、12 位 `sha256_prefix`、`version_label`、类型专属坐标与 `verbatim_quote`），输出 `qa_answers.json`、`qa_report.md`、`citation_verification.json` 与严格遵循原生 `output_contract`（支持 `nullable` 与 `additionalProperties: false` 闭合投影）的 `result.json`。
  - **验证分级**：
    - **硬阻断门禁**：缺失必填文件/字段、哈希不符、编造或错位引用/截断负号、泄露禁公开正文、将淘汰版当 `primary_evidence`、空壳拒答或同块切片伪造冲突、闭合 schema 越界；
    - **可行动告警（`warnings[]`）**：启发式科学数值/单位核查（修正单字母缩写误匹配，支持中文单位、表头单位与跨版本对比）与非常规历史问句措辞，提示复核而不误杀正确答案。

### 2. 适用条件与边界
- **适用**：多文件/多版本科研知识库问答、跨版本参数对比、表格/PDF 精确坐标回链、证据冲突并列、无依据拒答与权限/格式受限披露。
- **不适用 / 边界**：不编造受限/损坏/无文本扫描件内容；仅当必答问题因权限或格式真实受阻、无可用索引块或硬门禁失败时才标记 `partial`，不以无关异常误降级已完整完成的问答任务；若工单要求可编辑 Office/幻灯片/图表产物，按契约同步产出真实 PDF/PNG 预览。

---

## 三、好效果：自包含离线验证（`eval_kit/evaluate.py`，`B01–B20`）

所有数值均由 [eval_kit/evaluate.py](eval_kit/evaluate.py) 在干净临时目录动态运行并从真实产物实算得出（合成夹具仅用于工程自测，不冒充平台正式案例成绩）：

| 实测维度（合成夹具实时动态计算） | 朴素基线（无版本过滤/无回链） | 本 Skill v3.0（`research-kb-grounded-qa`） |
|---|---:|---:|
| 跨版本 + `FINAL_v3` 命名陷阱题（Q1）采纳正确现行版 | `false` | **`true`** |
| 跨语言 + 别名表转发命中 PDF 证据（`B08`） | `false` | **`true`** |
| XLSX 稀疏表格真实 XML `<row r="20">` 定位（`B09`/`B12`） | 未实现 | **`true`（`sheet:CatalystRuns, row:20 (A20:C20)`）** |
| 版本分叉冲突独立成池 + `version_decisions` 裁决（`B19`） | 未实现 | **`true`** |
| 程序化原文回链核验通过率 | 未实现 | **`7/7`（8/8 门禁 PASS）** |
| 全部 5 级不确定性状态端到端验证 | 未覆盖 | **`5/5` 全部通过** |
| 原生闭合契约 + 无幽灵流程题（`B17`） | 未实现 | **`true`**（`summary:string` + `responses:object` + `nullable` + `additionalProperties:false`，`completed 8/8`） |
| 简写草稿 + 跨版本对比 + `初稿` + CSV 表头单位 + `Figure 2A/1990s/15毫克` 零误杀（`B18`） | 未实现 | **`true`**（`8/8 PASS`，`0` 误告警） |
| 机密正文隔离 + 别名路由解耦拒答预警（`B20`） | 未实现 | **`true`**（零正文泄露、无关提问保持 `low_evidence=true`） |
| 3 次干净目录连续运行确定性校验 | 未保证 | **`true`**（3/3 完全一致，本地确定性链路 ~0.26s） |

完整 20 项回归覆盖 `B01–B20`（含数值矛盾告警、错版本标签拦截、PDF 缺页段拦截、文本差 1 行拦截、同块切片伪冲突拦截、空引用部分支持拦截、同名数组唯一化、CSV/GB18030/XLSX/空白首页 PDF 映射、截断负号拦截、以及 v3.0 新增 `B17–B20` 真实工单与脏草稿验证）。
