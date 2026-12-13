# 作品说明：`research-kb-grounded-qa`（带版本和段落引用的科研知识库问答 Skill，v2.0.1）

## 一、好任务：解决什么真实问题，为什么值得做

科研团队在多文件、多版本知识库中检索与问答时，最隐蔽且高危的失败模式并不是“完全答不上来”，而是“表述流畅却悄然断链、错版或篡改数值”：

1. **手工抄录坐标导致的引用错位与幻觉**：传统问答流程让模型手抄 `page`、`line_range`、`version_label` 与长段引文，极易出现差 1 行、错页码、漏版本标签或拼凑原文片段。
2. **误把淘汰版本当现行答案、或历史引文掩盖错误主结论**：目录里同时存在误导命名的 `FINAL_v3`、行政版本备注（administrative version notes）指定的现行版以及同级分叉文档；缺乏偏序建模与角色隔离核验时，旧版数值极易混入主结论。
3. **跨语言与别名改名导致的检索漏召**：问题用中文或简称提问，而真正包含答案的 PDF/表格以英文全称或别名表中的映射文件名存放，纯关键词检索会误判“无依据”或漏掉 PDF 证据。
4. **数值自相矛盾、虚假冲突与“空壳部分支持”**：模型可能改错数值或量纲、裁掉负号/前导数字、对同一段文本切两个子串冒充 `conflicting_evidence`、或在 `partially_supported` 中不提供任何实证引用。
5. **权限边界、编码兼容与重跑脏状态**：容器以 root 运行时普通 `open()` 无法识别 `chmod 000` 禁用文件；GB18030/UTF-16 文本与稀疏 CSV/XLSX 表格常导致校验错行；草稿字段类型异常或自定义字段覆盖可能导致裸异常或残留旧版 `completed` 状态。

本 Skill v2.0.1 通过“**稳定 `evidence_id` 程序化引文装配 + 5 池去重/别名转发混合检索 + 严格 8 门禁（类型强坐标/角色隔离/数值量纲校验）+ 5 级诚实不确定性披露**”，将科研问答转化为可审计、可第三方复跑验证的确定性证据链。

---

## 二、好作品：v2.0.1 架构设计、关键流程、输入输出与边界

### 1. 四阶段确定性优先架构
- **核心设计原则**：Contract-First（统一解析 `/input/case.json` 与 `/input/task.md` 全部问题与中英文祈使检索指令，生成碰撞安全的全局唯一 `question_id` 并落盘 `kb_contract_snapshot.json` 供独立重放复核）、纯 Python 3.9+ 标准库离线运行（零外部 API 依赖）、动态探测容器预装 PDF/OCR 工具且受统一单调时钟 120s `OCRBudget` 约束。
- **Stage 1（通读工单与契约）**：完整审阅 `/input/case.json` 与 `/input/task.md`，锁定 `case_id`、`output_contract` 必填字段与类型、必交文件、全部提问/检索项与版本权限口径。
- **Stage 2（`scripts/kb_index_and_retrieve.py`，单命令完成全库审计、坐标建库与 5 池检索）**：
  - **只读盘点与安全防线**：4 元组权限模型（root 下仍拦截 `chmod 000`）、`/input` 软链越界隔离、魔数嗅探、严格 PDF `%%EOF` 截断检测、按 `(sha256, detected_kind, is_corrupt, is_empty)` 隔离的解析缓存与 120s 全局 OCR 预算；同步产出 `corpus_inventory.json`、`metadata_catalog.csv`、`directory_tree.txt`、`SHA256SUMS.txt` 与 `exceptions_and_recovery.json`。
  - **双文本坐标保真索引（`E0001...`）**：每个证据单元将真实原始记录保存在 `raw_text`（绝不向 CSV/XLSX `raw_text` 前置表头破坏物理行号），表头上下文仅放入检索用 `normalized_search_text`；PDF 优先调用容器解析器，纯 Python 降级路径解析 `/Type /Page` → `/Contents` 对象映射（无法确定物理页映射时显式标记 `approximate_page_mapping` 并禁止冒充严格核验页码）；CSV/TSV 使用标准 `csv.reader` 精确映射物理行号；XLSX 解析真实工作表名、XML `<row r="N">` 与 `c@r` 稀疏列坐标。
  - **偏序版本与别名 DAG**：解析 Markdown 列表/表格、CSV/TSV、多数组 JSON 与 XLSX 行政版本备注和别名表（含否定语境过滤、显式 `mark_canonical` 优先于 P2、同字节行政替代优先存储代表、成环自动降级为 `fork_conflict` 且不伪造边）。
  - **去重 5 池混合检索（由 `templates/retrieval_config.json` 驱动）**：精确副本与不可读/损坏文件不进入 BM25 词频统计；结合双语桥接词元、精确技术锚点与别名转发，分别检索 **`current` / `historical` / `conflicting` / `administrative` / `blocked`** 五个独立池（含 `no_text` 与 `partial_scanned_no_text`）；生成保留真实换行的 `qa_dossier.md`（带显式截断提示）、早期 `partial` 检查点 `result.json`，并提供 `--query` 与支持 `--offset`/`--limit`/`--max-chars` 分页的 `--read-doc`。
- **Stage 3（基于 `evidence_id` 的论断级综合）**：Agent 审阅 `qa_dossier.md` 并撰写 `/app/work/grounded_answers.json`，将每题拆解为原子 `claims[]`，引用 `evidence_id + citation_role + quote_anchor`，并严格采用 5 级支持状态（`supported`、`partially_supported`、`conflicting_evidence`、`insufficient_or_absent`、`blocked_by_access_or_format`）。
- **Stage 4（`scripts/verify_and_finalize_qa.py` + 独立 `replay_qa.py`）**：
  - 由脚本根据 `evidence_id` 与 `quote_anchor` 程序化装配完整权威引文（保持 XLSX `sheet+row+cell_range` 不被文本行逻辑改写、拦截截断数字或负号的锚点、归一化匹配时按字符映射还原真实原始子串）；
  - 保护核心系统字段（`case_id`、`status`、`answers`、`summary`、`artifacts`、`verification`）不被 `contract_field_values` 覆盖；先以 `status="partial"` 落盘临时结果，再执行 **8 道严格确定性门禁**：
    - `G1` 必需产物与必交文件齐全；`G2` 全库零静默跳过、`SHA256SUMS` 完整、`version_lineage` 覆盖与 DAG 无环；`G3` 全部工单问题覆盖且结构合法；
    - **`G4` 类型强坐标 + 统一解码（UTF-8/GB18030/UTF-16）+ 精确版本标签 + 12 位哈希前缀 + 原文逐字回链核验**；
    - **`G5` 合法引用角色枚举 + 版本卫生门禁**（禁止 `superseded`/`draft`/`obsolete`/`fork_conflict` 冒充 `primary_evidence`；非历史问题 `supported` 必须含现行主证据）；
    - **`G6` 类型安全 5 级状态与独立冲突诚实性门禁**（`conflicting_evidence` 强制 ≥2 条独立证据，拦截同 ID 子串切片伪冲突；`blocked_files` 强制校验真实存在且未索引）；
    - **`G7` 角色隔离的科学数值/量纲核验**（支持千分位、科学记数法、`±` 误差、数值区间、复合单位及大小写敏感 `mM`/`mm`；现行论断仅由现行主引文背书，绝不混入 `historical_comparison` 数值；拦截纯文字引文支撑数值论断及同单位矛盾）；
    - **`G8` `result.json` 与 `qa_answers.json` 一致性、`kb_contract_snapshot.json` 契约合规及诚实终态**（存在任何阻塞、零索引块、零问题或门禁失败时强制保持 `"partial"`）。

### 2. 适用条件与明确边界
- **适用场景**：含多版本演化、重命名/跨语言别名、行政版本备注、混合文档（PDF/XLSX/DOCX/MD/CSV/GB18030）与访问故障的科研知识库问答与可审计复核。
- **已知限制**：
  - 离线检索基于去重词法 BM25 + 轻量双语桥接 + 技术锚点 + 别名转发（不依赖外部向量 API），跨学科同义改写需结合 `--query` 与 `--read-doc`；
  - 无法解密加密 PDF 或绕过操作系统权限拒绝，相关问题诚实返回 `blocked_by_access_or_format`；
  - 无文本层扫描 PDF 依赖容器预装 `pdftoppm + tesseract`（受 120s 预算保护）；
  - Gate G7 对显式数值与同量纲/复合单位矛盾提供确定性拦截，跨单位复杂换算仍需 Agent 审慎核对并注明 `unit_conversion_note`。

---

## 三、好效果：自包含离线验证包（`eval_kit/`）实测结果（本地合成夹具，非官方隐藏案成绩）

> 说明：本地合成夹具用于验证确定性解析、检索、产物生成和指定门禁规则。答案草稿由测试代码构造，未包含真实 Agent 推理过程。检索与验证指标由 `PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py` 从运行产物实算，未在朴素基线中实现的能力单独标注为 `not_implemented_in_naive_baseline`。正式质量增益与效率增益以平台 Harbor 对照评测为准。

### 1. 同夹具局部指标对照（朴素脚本 vs. 本 Skill v2.0.1）

| 实测维度（由 `eval_kit/evaluate.py` 从运行产物实算；合成夹具含预期受限文件，最终业务状态诚实为 `partial` + `8/8` 门禁） | 朴素基线（无版本过滤/无别名转发/无门禁） | 本 Skill v2.0.1（`research-kb-grounded-qa`） |
|---|---:|---:|
| 跨版本 + `FINAL_v3` 命名陷阱题（Q1）采纳正确现行版 | `false` | **`true`** |
| 跨语言 + 别名表转发命中 PDF 证据（`B08`） | `false` | **`true`** |
| XLSX 稀疏表格解析真实 XML `<row r="20">` 与 `locator`（`B09`/`B12`） | `not_implemented_in_naive_baseline` | **`true`（`sheet:CatalystRuns, row:20 (A20:C20)`）** |
| 版本分叉冲突独立成池、不污染现行池 | `not_implemented_in_naive_baseline` | **`true`** |
| 程序化原文回链核验通过率 | `not_implemented_in_naive_baseline` | **`7/7`（8/8 门禁 PASS）** |
| 科学数值/量纲矛盾自动拦截（`B01`/`B13`/`B14`） | `not_implemented_in_naive_baseline` | **`true`** |
| 全部 5 级不确定性状态端到端验证 | 未覆盖 | **5/5 全部通过** |
| 3 次干净目录连续运行核心答案/引文确定性校验 | 未保证 | **`true`（3/3 完全一致；本地确定性脚本链路耗时 ~0.33s，不含真实 LLM 推理）** |

### 2. 16 项负对照与边界回归（`B01–B16`，16/16 全部 PASS）
- **核心门禁回归（`B01–B10`）**：`B01` 数值矛盾拦截；`B02` 错误 `version_label` 报 `VERSION_LABEL_MISMATCH`；`B03` 正确版本下 PDF 缺 `page`/`paragraph_index` 精准拦截；`B04` 文本行号差 1 行（`L8→L7`）严格原始行拦截；`B05` 同 `evidence_id` 重复/子串切片伪冲突拦截；`B06` `partially_supported` 零引用拦截；`B07` 多数组同名 `Q1` 唯一化与全覆盖；`B08` 中文别名召回英文 PDF；`B09` XLSX 真实 `<row r="20">`；`B10` 重跑零残留字段与失败降级 `partial`。
- **发布前新增深度回归（`B11–B16`）**：`B11` CSV 第 2 行与 GB18030 中文文件经推荐 `evidence_id` 接口 8/8 直通；`B12` XLSX 第 20 行终态 `sheet/row/cell_range/locator` 完全一致且空白第 1 页 PDF 精确映射第 2 页并保留 `°C`；`B13` 角色隔离 G7 拦截现行答案篡改为旧版 `650 °C`、拦截截断负号 `−740 °C → 740 °C` 及纯文字引文支撑 `999 °C`；`B14` 科学记数法（`1.2e-2 mV` ↔ `0.012 mV`）、千分位（`1,200 mg` ↔ `1200 mg`）、`±`（`20 ± 1 °C`）与区间（`25–30 °C`）零误杀，同时拦截 `mg/mL → mg` 量纲错误与指数矛盾；`B15` 混合工单（JSON + 中英文祈使句 + 短问句）完整登记且独立 `replay_qa.py` 与 Stage 4 一致拦截缺失定制字段；`B16` 保护系统键不被覆盖、列表型 `missing_evidence` 零崩溃、虚构 `blocked_files` 拦截、零索引块语料诚实保持 `partial`。
