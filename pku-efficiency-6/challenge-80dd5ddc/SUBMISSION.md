# 作品说明：`research-kb-grounded-qa`（带版本和段落引用的科研知识库问答 Skill）

## 一、好任务：解决什么真实问题，为什么值得做

科研团队在多文件、多版本知识库中检索与问答时，最危险的不是“找不到话”，而是“回答读起来很通顺，但证据链断了或指错了版本”：

1. **引用幻觉与坐标错位**：基础 Agent 常凭记忆拼接段落或报错页码/行号，读者回原文核对时根本找不到对应句子。
2. **误引已淘汰版本**：文件夹中同时存在 `FINAL_v3`（实为旧版）与真正被行政版本备注（administrative version notes）确认为现行的新版，普通检索极易把作废参数当成当前结论。
3. **遇到冲突硬给单一答案**：当两份同级备忘录给出相反参数且无权威裁决时，基础 Agent 往往随意挑一个而隐藏分歧。
4. **库里没依据却硬编**：面对知识库中确实未覆盖的问题，或相关文件因无权限（`chmod 000`）、损坏、扫描件无文本层而不可读时，模型常倾向于“礼貌猜测”而非诚实拒答。
5. **过程不可复跑复核**：缺少文件哈希、版本台账、检索轨迹与独立引用回链检验，换一个人无法复现同一问答过程。

本题通过“先治库建坐标索引 → 双池版本感知混合检索 → 论断级 1-to-1 证据回链 → 确定性原文逐字核验门禁”，确保每个论断可回溯到具体文件、版本、哈希与页/段/行坐标，并能对缺证、冲突和权限受限做出分级诚实披露。

---

## 二、好作品：方案设计、关键流程、输入输出与适用条件

### 1. 三段式架构（先治库再检索 + 论断级综合 + 8 门禁原文回链核验）
- **核心设计原则**：Contract-First（动态解析 `/input/case.json` 与 `/input/task.md` 的 `case_id`、`output_contract` 与全部问题）、纯 Python 3.9+ 标准库离线运行（零外部 API 密钥依赖）、运行时自动探测容器预装 PDF/OCR 工具。
- **Stage 1（`scripts/kb_index_and_retrieve.py`，1 条命令完成全库审计、坐标索引与双池检索）**：
  - 全库只读盘点（权限、软链、空目录、魔数嗅探、损坏/伪装/无文本扫描件识别），同步产出 `corpus_inventory.json`、`metadata_catalog.csv`、`directory_tree.txt`、`SHA256SUMS.txt` 与 `exceptions_and_recovery.json`，覆盖文件类型、元数据、目录层级、重复文件、版本差异、权限与来源六大维度；
  - **坐标保真结构化分块**：PDF 按 `page + paragraph_index` 切分（低文本页自动触发 `pdftoppm + tesseract` OCR 并标 `ocr_derived`，无 OCR 时诚实登记 `ERR_SCANNED_NO_TEXT`）；Markdown/TXT/LaTeX 精确记录 `section + paragraph_index + line_range`；CSV/JSON/BibTeX/OOXML（纯 stdlib 解析 `.docx/.xlsx/.pptx`）记录 `sheet/row/slide/paragraph` 坐标；
  - **双层去重与四信号版本 DAG**：按 `P1 行政版本备注 > P2 文档内部版本/日期 > P3 文本差异 > P4 文件名/mtime` 给每份文件打上 `canonical_current`、`superseded`、`draft_or_preprint`、`fork_conflict`、`exact_duplicate_alias` 标签；
  - **离线多信号双池混合检索**（由 `templates/retrieval_config.json` 驱动）：中英文双语分词（词元 + 中文单/双字切分）+ Okapi BM25 + 精确技术锚点（DOI、项目编号、带单位数值/小数）+ 路径/别名加权，**同时检索现行池、历史/淘汰池与行政备注池**，自动发出三类预警：`version_supersession_overlap`、`access_or_format_blocked`、`low_evidence_abstention_candidate`；同时支持 `--query "..."` 随时追检；
  - 输出早期诚实 `result.json`、`evidence_index.json`、`retrieval_trace.jsonl` 与结构化证据简报 `/app/work/qa_dossier.md`。
- **Stage 2（论断级问答综合）**：Agent 审阅 `qa_dossier.md`（必要时调用 `--query` 或直读源文件），撰写 `/app/work/grounded_answers.json`，将每题拆为原子 `claims[]`，逐条绑定原文逐字摘录（`verbatim_quote`）与精确坐标，并严格采用 **5 级不确定性状态**：`supported`、`partially_supported`、`conflicting_evidence`、`insufficient_or_absent`、`blocked_by_access_or_format`。
- **Stage 3（`scripts/verify_and_finalize_qa.py` + 独立 `replay_qa.py`）**：自动回填每条引用的权威 `sha256_prefix` 与 `version_status`，渲染可读报告 `qa_report.md` 与最终 `result.json`，执行 **8 道确定性门禁**：
  - `G1` 必需产物齐全；`G2` 全库零静默跳过；`G3` 全部问题覆盖且状态合法；
  - **`G4` 程序化原文回链核验**：重新打开每个被引用文件，核对磁盘 SHA-256，并在声明的 `page`/`paragraph_index`/`line_range` 处校验 `verbatim_quote` 真实存在，直接拦截 `QUOTE_NOT_FOUND` 与 `COORD_MISMATCH`；
  - **`G5` 版本卫生门禁**：禁止把已 `superseded`/`draft` 文件冒充 `primary_evidence`（历史对比须显式标 `historical_comparison`）；
  - `G6` 拒答/受限/冲突诚实性校验（强制填写 `missing_evidence`、`searched_scope`、`blocked_files`、`recovery_action` 或双边引用）；
  - `G7` 论断—引用 1-to-1 覆盖；`G8` `result.json` 与 `case.json` `output_contract` 合规。

### 2. 适用条件与明确边界
- **适用场景**：含历史版本、别名、行政版本备注、混合格式（PDF/Office/MD/表格）与访问异常的科研知识库问答与可审计复核。
- **不适用/限制说明**：离线检索基于词法 BM25 + 双语切分 + 技术锚点（不调用外部向量 API），同义改写需由 Agent 结合 `--query` 补充；无法读取无权限或加密文件，相关问题如实返回 `blocked_by_access_or_format`；无文本扫描件依赖容器 OCR 工具。

---

## 三、好效果：本地对抗验证、负对照门禁测试与基线对照（本地自测，非官方隐藏案成绩）

> 说明：官方 3 个固定隐藏案例评测与无 Skill 基线对照由平台统一运行，本节仅记录在本地 21 条目多版本对抗知识库（覆盖 5 类典型问题：`Q1` 跨版本+`FINAL_v3` 误导文件名陷阱、`Q2` 真实多页 PDF 第 2 页精确数值定位、`Q3` 无裁决版本分叉冲突、`Q4` 库内完全无依据问题、`Q5` 指向 `chmod 000` 不可读文件问题）上的可复现本地验证结果。

| 评估项（本地 5 类对抗问答 + 4 项负对照注入） | 朴素基线（无版本过滤/无回链门禁） | 本 Skill（`research-kb-grounded-qa`） |
|---|---:|---:|
| 跨版本+`FINAL_v3` 陷阱题（Q1）版本判定 | 误用旧版 `650 °C`（按 mtime/FINAL） | **准确采纳现行版 `740 °C` 并标注旧版替代关系** |
| PDF 第 2 页精确坐标定位（Q2） | 易漏页码或误报页码 | **精确命中 `page:2, paragraph:1` 并原文逐字核验通过** |
| 版本分叉冲突题（Q3） | 易单边臆选 | **自动预警 `fork_conflict` 并列双边原文引用** |
| 库内无依据题（Q4） | 易过度推断或拒答无检索范围 | **自动触发 `low_evidence` 预警，诚实拒答并列出缺失项与已查范围** |
| 权限受限文件题（Q5） | 静默跳过或猜内容 | **自动触发 `access_or_format_blocked` 预警，准确定位 `restricted_assay_results.txt` 与恢复指令** |
| 引用逐字回链核验通过率 | 0/5（无程序化校验） | **5/5（100% 程序化核验，8/8 门禁 PASS，耗时 0.21s）** |
| 4 项负对照注入拦截（编造引文 / 错报页码 / 误引淘汰版 / 空白拒答理由） | 无拦截 | **4/4 全部精准拦截（Gate G4/G5/G6 分别报错定位）** |

通过将坐标建库、版本去重、双池检索与原文回链核验全面确定性化，本 Skill 既显著节省 Agent 轮次与人工核对成本，又在源头上杜绝引用幻觉与版本错用。
