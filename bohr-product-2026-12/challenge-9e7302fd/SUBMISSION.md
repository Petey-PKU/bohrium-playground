# 作品说明：`methods-stats-auditor` v3.1（研究方法与统计审查 Skill）

> **v3.1 核心架构升级**：重构为**「原生合同优先（Native-Contract-First）+ 全精度确定性统计引擎 + 批量计算与证据索引 + 只读输入绑定核验」**三步高速工作流。彻底移除预填覆盖模板与专有 schema 覆盖冲突，修复整数舍入包络、科学计数法截断、CI-交互/后缀 `p` 值误绑、单双尾分句隔离、Welch $t$ 检验量纲不变性、非加性均值表与汇合百分比误求和、跨行负号与不等号边界以及混合扫描 PDF 识别等关键缺陷，并将第三方回放升级为校验输入/输出双 SHA-256 与核验结果一致性的真可复现回放。

## 一、好任务：解决什么真实问题，为什么值得做

科研稿件送审前的方法学与统计审查，需要的不是泛泛的“读后感”，而是一份可直接交给作者逐条回应、可供第三方按原文与公式独立复算的审查单。现有基础 Agent 在完整科学全文审查中存在五大高频痛点：

1. **笼统批评、无法回链原文**：泛泛指出“统计方法不当”或“建议补充样本量”，却缺少文件、章节、页/行号与逐字原文定位。
2. **心算统计量与分布检验易出错**：面对全文中的 `t(df)`、`F(df1, df2)`、`χ²(df)`、`z`、`r(df)`、置信区间（CI）、`k/N (%)`、2×2 列联表、汇总统计双样本检验与多重校正，基础模型难以稳定复算精确 $p$ 值与舍入包络，容易漏检改变显著性结论的硬伤或产生假阳性。
3. **混淆“未报告”与“已证明错误”**：将缺报样本量估算、随机化细节或缺失值处理直接判成“错误”，而非诚实标注为 `unreported_or_missing_evidence`。
4. **强行挑刺与误报噪音**：即使原稿统计严谨，也容易强行捏造缺陷、把交互检验 `p` 值误绑到主效应 CI，或把均值/汇合率表格行当成求和项报错。
5. **输出与任务合同脱节且不可复跑**：无法严格遵守多样化的 `output_contract` 字段类型与闭合 schema，且缺少绑定输入源文件的独立复算验证。

本 Skill 将「原生合同解析与证据索引 → 纯标准库全精度批量统计核验 → 五问校准审查 → 只读 4 维核验与输入绑定回放」封装为可复用的高效 Agent 工作流，同时兼顾高检出率、低误报与低轮次高速执行。

---

## 二、好作品：方案设计、关键流程、输入输出与适用条件

### 1. 三步高速低摩擦架构（Native-Contract-First）

- **Step 1 — 轻量只读巡检、证据索引与候选统计初筛 (`scripts/inspect_and_index.py`)**：
  - 全量盘点 `/input`（PDF 逐页检测 / DOCX / XLSX 物理行号 / CSV-GB18030&UTF-8 / TSV / MD / JSON / TXT）并记录每个输入文件的 SHA-256，支持识别整本扫描件（`ERR_SCANNED_NO_TEXT`）、混合文本/扫描页 PDF（`ERR_PDF_SCANNED_PAGES`）及零字节缺损稿件；
  - 通过 `scripts/contract_core.py` 解析常见原生 `output_contract` 形态（支持字符串列表、descriptor 列表、直接字段映射含 `items`、JSON Schema 嵌套对象/数组/枚举/nullable、`additionalProperties: false` 与原生必交文件），不强塞专有字段，也不生成含 `TODO` 的预填覆盖模板；
  - 构建可按 ID/正则查询的证据索引 `/app/work/evidence_index.jsonl`，运行高精密统计候选初筛（常规通过项沉淀至 `/app/output/statistical_verification_ledger.json`，不淹没主审查意见；所有筛查结果均明确作为候选供 Agent 结合上下文确认），产出紧凑简报 `/app/work/review_brief.md` 并落盘诚实早期 `partial` checkpoint（重复执行默认不覆写已编写结果）。
- **Step 2 — 原生结果直写 + 批量确定性计算器 (`scripts/stat_verify_cli.py` + `scripts/stat_math.py`)**：
  - 纯 Python 标准库解析数学引擎：Lentz 连分式不完全 Beta $I_x(a,b)$ 与上不完全 Gamma $Q(a,x)$、**真整数半末位舍入包络**（且严格区分普通整数如 `100` 与科学计数法 `10^-4`）、极小 $p$ 值相对误差容限、**量纲不变 Student/Welch 双样本 $t$ 检验**（$10^{-12}\sim 10^{6}$ 缩放稳定，双零标准差诚实标记 `inferential_valid: false`）、对数空间精确双尾 Fisher 检验与 OR/RR 95% CI、精确 `Decimal` `k/N (%)`、GRIM、Bonferroni/Holm/BH 多重校正（拒绝非法方法名）与效能样本量估算；
  - 支持 **`batch` 单命令批量复算**与 **`evidence` 按需检索**；Agent 覆盖五大核心面与六类学术审查维度，按“五问标准”（位置/主张/复算或设计依据/主结论影响/最小修改）直接编写原生 `/app/output/result.json`，并可选用 `render-report` 只读渲染 `review_report.md` 与 `review_checklist.csv`。
- **Step 3 — 只读 4 维核验与输入绑定回放 (`scripts/verify_and_seal.py` + `scripts/replay_stats_audit.py`)**：
  - 严格**只读不改写** `/app/output/result.json`，按精确 JSON Pointer 输出阻塞性 `hard_errors` 与非阻塞 `warnings`：
    - `C1` 原生合同类型/嵌套/闭合 schema/必交文件/权威 `case_id`/反 `TODO` 与未改 checkpoint/坏文件诚实 `partial` 核验；
    - `C2` 递归原文逐字回链（限定 `/input` 清单边界防路径穿越、严格保留数字负号与 `<=`/`>=`/`<`/`>` 边界、拦截空白/无意义引文、要求每条确认错误至少含 1 条实证通过引文）与严重度校准；
    - `C3` 统计账本全量复验（`statcheck` 选定尾精度与分级、CI、百分比及表格合计）；
    - `C4` 签发绑定 `/input` 与 `/app/output` 双 SHA-256 及核验通过状态的 `audit_manifest.json`、`SHA256SUMS.txt` 与零依赖 `replay_stats_audit.py`（输入增删改、输出篡改、空/截断校验和或核验失败签章均立即阻断）。

### 2. 适用条件与明确边界
- **适用场景**：中英文完整科研稿件及附表（PDF/Markdown/DOCX/XLSX/CSV）的方法学与统计报告同行评审、投稿前自查与数字一致性复核。
- **不适用/限制说明**：不负责文献检索与综述、全文翻译、语言润色或代写录用/拒稿决定；不编造未提供的补充表格或原始数据；对加密 PDF、空白/混合扫描页或零字节缺损稿件诚实标注异常并保持 `status: "partial"`。

---

## 三、好效果：本地独立金标准、28 项合同安全测试与双 24 页 PDF 对抗验证（本地自测，非官方隐藏案成绩）

> 说明：官方 3 个固定隐藏案例的正式评测与基础 Agent 白板对照由平台 Harbor 统一运行生成；本节仅报告本地独立验证脚本 `local_tests/test_9e7302fd_v3.py`（不以生产函数充当答案）的实测结果，供工程确定性与回归核验参考。

| 本地独立验收维度 | 验证规模与方法 | v3.1 实测结果 |
|---|---|---|
| **28 项原生合同与安全可靠性测试** | 覆盖字符串/descriptor 列表、直接字段映射（含 `items` 正反测）、嵌套 schema、枚举、`summary:string` 冲突、`additionalProperties:false`、原生必交/可选文件、路径穿越、合法 `0/false/[]/null`、裸 `TODO`、错 `case_id`、未改 checkpoint（含 `["completed","blocked"]` 枚举）、坏文件诚实 `partial`、只读 SHA-256 不变性、Step 1 重跑不覆写、空白引文/绝对路径拦截、GB18030 中文 CSV  parity、账本篡改/缺失、混合扫描 PDF、零字节稿件、输入增改与空校验和回放必败 | **28 / 28 全部通过**（核验前后 `result.json` 逐字节一致；全部非法样本在核验与回放双端 100% 阻断） |
| **118 组独立统计金标准校验** | 使用完全独立于 `stat_math.py` 的复合 Simpson 数值积分（正态/$t$/$F$/$\chi^2$/$r$）与 `Fraction(math.comb)` 精确组合数（Fisher 2×2），并验证 `100` 整数解析、`z=8, p=1e-30` 相对容限、单尾精度保存、双零 SD 防伪造、非法校正方法拒收及 $10^{-12}\sim 10^6$ Welch 缩放不变性 | **118 / 118 通过，最大绝对误差 `4.56e-7`（$<10^{-6}$）** |
| **三套 24 页真实文本层 PDF 抗误报压测** | 变体 A（整数 `z=2, p=.060` + 方括号 `interaction p=.70`）、变体 B（`chi2(1)=100, p<0.001` + 括号后缀 `p=.70 for interaction`）与变体 C（`z=3.891, p=1.0 x 10^(-4)` + `p=.70 for the interaction` + PDF 引文回放一致性） | **三套变体均 0 个误报 `critical`，且真实 PDF 原文引文在核验与回放双端均通过** |
| **扫描器边界 + 3 篇多章节仿真长文** | 覆盖 `1.0 × 10^-4` / `1.0e-4`、`z=2, p=2e0` 无崩、分句单双尾隔离、`5/0 (100%)` 零分母、汇合百分比 `40%,60%→50%`、舍入 `33%+33%+33%→100%`、引文数值与不等号边界（`0.27` vs `-0.27`、`p=.01` vs `p=.019`、`HR>=1.0` vs `HR<=1.0`）及干净 RCT / 多错误队列 / 含扫描附表部分稿件 | **干净稿件 0 误报、真实矛盾 5/5 (100%) 召回、含扫描附表稿件诚实检出 `unreadable=1` + `ambiguous=1`** |
| **提交包规范合规** | UTF-8 纯文本、无符号链接、无缓存、无密钥、合规 YAML frontmatter、无跨轮 `$SKILL_DIR` 依赖 | **16 文件，总计 214 KB（`SKILL.md` 7.8 KB）** |
