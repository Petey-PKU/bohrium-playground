# 作品说明：`research-library-steward`（科研资料入库、版本管理与归档 Skill）

## 一、好任务：解决什么真实问题，为什么值得做

科研课题结题、论文复现与团队交接中，资料库往往混杂着原始仪器数据、真实 PDF 论文/报告、Office 表格与文档、扫描件、伴随元数据表、行政版本备注、跨目录改名副本以及历史修订稿。现实痛点与现有基础 Agent 的典型断链集中在五处：

1. **只给建议不动手或静默跳过**：面对无权限目录（`chmod 000`）、坏软链、截断/损坏 PDF、伪装扩展名（HTML 改名 `.pdf`）、中文与特殊字符文件名、含路径穿越成员的压缩包时，基础 Agent 常静默跳过却报告“全部完成”。
2. **按文件名覆盖导致版本链断裂**：不同目录下的同名文件直接覆盖，或者仅凭文件名中的 `FINAL_v3` 或文件系统 `mtime` 判定最新版本，忽略真实的行政版本备注与文档内部修订号。
3. **重复与别名识别失真**：只按文件名去重，无法识别字节相同但已改名的 SHA-256 精确副本，也无法区分文本等价但格式/排版不同的内容别名。
4. **元数据靠文件名臆造**：作者、年份、标题、DOI 或项目号凭文件名猜测，甚至盲从错误的伴随标签而无视真实 PDF/原文件正文。
5. **过程不可复跑核验**：移动文件后不保留入库前后双向 SHA-256 校验、操作日志与独立复核脚本，半年后接手者无法确认资料完整性与现行版本。

本题将“盘点—入库—去重—版本图构建—元数据出处登记—归档交接—独立复跑核验”固化为可复用、确定性优先的 Agent Skill，直接把最易出错且不可审计的科研杂活变成可验证工程闭环。

---

## 二、好作品：方案设计、关键流程、输入输出与适用条件

### 1. 三段式架构（确定性引擎 + LLM 语义精修 + 8 门禁独立核验）
- **核心设计原则**：Contract-First（动态解析 `/input/case.json` 与 `/input/task.md` 的 `case_id` 和全部 `output_contract` 字段，先写早期诚实骨架）、纯 Python 3.9+ 标准库核心零外部硬依赖、运行时自动探测容器预装工具（`fitz`/`pypdf`/`pdftotext`、`pdftoppm+tesseract` OCR、内置纯 stdlib OOXML 解析器）。
- **Stage 1（`scripts/steward_engine.py`，1 条命令 <1 秒完成底层重活）**：
  - 只读 `lstat` 全量盘点（绝不修改 `/input`），记录权限、坏/环软链、空目录、真实魔数与扩展名不符、带 zip-slip 与体积上限防护的压缩包安全展开；
  - 真实内容与嵌入式元数据抽取，并与伴随 CSV/JSON/BibTeX 交叉核对：**每个非空字段强制附带 `{value, source_file, source_locator, method, confidence}`，正文事实优先于错误标签，缺失留 `null` 并注明 `missing_reason`**；
  - **双层内容身份去重**：区分 SHA-256 精确副本（写入 `.alias.json` 指针避免冗余）与 NFKC 规范化文本等价别名；
  - **四信号融合版本有向图（DAG）**：严格按 `P1 行政版本备注/清单 > P2 文档内部版本/日期/草稿标记 > P3 结构化 diff > P4 文件名/mtime` 裁决，显式标注 `canonical_current`、`superseded`、`draft_or_preprint`、`fork_conflict`，文件名与内容/备注冲突时触发 `WARN_FILENAME_CONTRADICTS_CONTENT`；
  - 无损物化目录树至 `/app/output/library/`（同名冲突以 `__{sha256[:8]}` 消歧绝不覆盖），对每个落盘文件做**入库前后双向 SHA-256 校验**，生成 `SHA256SUMS.txt`、`manifest.json`、`metadata_catalog.json/.csv`、`version_lineage.json`、`directory_tree.txt`、`exceptions_and_recovery.json`、`archive_handover_card.json`、`operation_log.jsonl`、早期 `result.json` 以及供 Agent 语义复核的 `/app/work/llm_review_digest.md`。
- **Stage 2（Agent 语义精修）**：Agent 阅读 `/input/case.json`、`/input/task.md` 与 `llm_review_digest.md`，聚焦自然语言行政备注裁决、复杂别名/元数据修正与定制 `output_contract` 字段，按标准格式写入 `/app/work/llm_overrides.json`。
- **Stage 3（`scripts/finalize_and_verify.py` + 独立 `replay_verify.py`）**：合并经核实的覆盖项，生成 `handover_report.md` 与最终 `result.json`，执行 **8 道确定性门禁**：`G1` 必需产物齐全、`G2` **100% 文件守恒（零静默跳过）**、`G3` 磁盘 SHA-256 逐一重验、`G4` 版本 DAG 无环校验、`G5` 元数据出处完整性、`G6` 异常诚实性（存在未解错误或分叉冲突时诚实报 `partial`）、`G7/G8` `result.json` 与 `case.json` `output_contract` 全字段合规。

### 2. 适用条件与明确边界
- **适用场景**：多格式科研资料库修复、课题结题归档、含别名/重复副本/行政版本备注/权限与损坏异常的批量文件治理。
- **不适用/限制说明**：无法解密带密码 PDF（`ERR_PDF_ENCRYPTED`）或绕过操作系统权限拒绝（`ERR_PERMISSION_DENIED`），均如实记录并给出恢复步骤；无文本层扫描件依赖容器预装 `pdftoppm+tesseract`，缺失时诚实标记 `ERR_SCANNED_NO_TEXT`；压缩包安全展开限定单层与 100 MB 解压上限；不访问任何外部私有账号或云盘。

---

## 三、好效果：本地对抗验证与朴素基线对照（均标注为本地自测，非官方隐藏案成绩）

> 说明：官方 3 个固定隐藏案例的正式评测与基础 Agent 白板对照由平台统一运行生成，本节仅报告本地合成 16 类对抗资料库（共发现 21 个托管条目，覆盖真实多页 PDF、扫描无文本 PDF、截断/伪装 PDF、OOXML `.docx/.xlsx`、中文特殊字符文件名、跨目录同名冲突、改名精确重复、排版重排内容别名、行政备注反驳 `FINAL_v3` 文件名+更新 mtime 陷阱、真实版本分叉冲突、错误伴随 CSV 标签、`chmod 000` 文件与目录、坏软链、空目录、含 `../../evil` 路径穿越成员的 ZIP）上的可复现本地自测结果。

| 评估项（本地 21 条目对抗套件） | 朴素基线（按文件名/mtime 整理） | 本 Skill（`research-library-steward`） |
|---|---:|---:|
| 跨目录同名文件覆盖次数 | 1 次（静默覆盖） | **0 次**（哈希后缀消歧，双份保留） |
| 无权限/坏软链静默跳过数 | 2 个（静默丢失） | **0 个**（100% 文件守恒，11 条异常/10 类错误码全记录） |
| 改名精确副本 / 内容等价别名检出 | 0 / 0 | **1 / 1**（精确副本 `.alias.json` 指针去重） |
| `FINAL_v3`+新 mtime 陷阱下现行版本判定 | 错误（误选旧版） | **正确**（行政备注与内部版本胜出，触发 `WARN_FILENAME_CONTRADICTS_CONTENT`） |
| 版本分叉冲突识别 | 未检出 | **准确检出**（归入 `conflicts_review/`） |
| 损坏/伪装/空文件隔离与 zip-slip 拦截 | 0 个隔离 / 未拦截 | **3 个隔离 + zip-slip 阻断**（安全成员正常展开） |
| 错误伴随 CSV 标签与真实 PDF 正文冲突 | 盲信错误标签（2019） | **保留真实 PDF 元数据（2025）并记录冲突** |
| 独立 8 门禁校验 + 1 字节篡改检测 + 幂等复跑 | 无校验 | **8/8 PASS · 篡改 100% 检出 · 重复运行 SHA256SUMS 完全一致 · 耗时 0.17s** |

该设计将繁重的文件系统审计、哈希校验、去重与版本图构建压缩至 1 条确定性命令完成，把 Agent 预算集中于语义复核，预期在平台 3 案例 × 3 重复评测中显著提升完成度、正确性、稳定性与使用增益。
