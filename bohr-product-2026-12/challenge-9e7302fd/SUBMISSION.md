# 作品说明：`methods-stats-auditor` v2.0（研究方法与统计审查 Skill）

> **v2.0 升级亮点**：新增分离式自由度（`t = −2.45, df = 38, p = .019`）、科学计数法 $p$ 值（`1.2e-4` / `3.2×10⁻⁴`）与方括号 CI（`95% CI [1.10, 3.12]`）解析；新增纯标准库**汇总统计双样本 Student/Welch $t$ 检验与 Cohen's $d$/Hedges' $g$ 反算**（`two-sample-t`）及 **2×2 列联表精确双尾 Fisher / Pearson $\chi^2$ / Yates / OR & RR 95% CI 重算**（`two-by-two`，与 `scipy.stats.fisher_exact` 误差 $<10^{-5}$）；引入 PDF 连字（`fi`/`fl`）与换行连字符容错的原文逐字回链核验，并自动产出预填 `/app/work/review_overrides_template.json` 降低多轮运行方差。

## 一、好任务：解决什么真实问题，为什么值得做

科研稿件送审前的方法学与统计审查，需要的不是泛泛的“读后感”，而是一份可直接交给作者逐条回应的可复核审查单。现有基础 Agent 在完整科学全文审查中存在五个高频痛点：

1. **笼统批评、无法回链原文**：给出“统计方法不当”“建议补充样本量”，却不指明章节、表格与逐字原句，编辑和作者无法快速核对。
2. **心算统计量与百分比频繁出错**：面对全文中的 `t(df)`、`F(df1, df2)`、`χ²(df)`、`z`、`r(df)` 与 `p` 值、置信区间（CI）、`k/N (%)` 及表格合计行，基础模型难以稳定完成精确分布重算与舍入区间判定，常漏检改变显著性结论的硬伤。
3. **混淆“作者未报告”与“作者做错了”**：把缺少样本量估算或缺失值说明直接判成“错误”，而非诚实标注为 `unreported_or_missing_evidence`。
4. **强行挑刺与严重度膨胀**：即使稿件统计严谨，也倾向于强行捏造问题或把建议性意见写成“重大缺陷”。
5. **过程不可复跑验证**：缺少确定性统计台账与独立复核脚本，第三方无法复现检查结果。

本题将“全文多格式解析 → 纯标准库高精度统计重算（`statcheck` / CI / `k/N` / 表格守恒 / 跨节 `N` 追踪）→ 五大审查面与六类维度语义复核 → 严重度校准与 8 门禁独立复跑校验”封装为可复用 Agent Skill，兼顾高精确度与零强行挑刺。

---

## 二、好作品：方案设计、关键流程、输入输出与适用条件

### 1. 三段式确定性优先架构（纯标准库解析数学引擎 + 全文语义审查 + 8 门禁独立复跑）
- **核心数学引擎（`scripts/stat_math.py`，纯 Python 标准库零外部硬依赖）**：
  - 使用高精度 Lentz 连分式正规化不完全 Beta 函数 $I_x(a,b)$ 与上不完全 Gamma 函数 $Q(a,x)$，离线精确重算 `z`、`t(df)`、`F(df1, df2)`、`χ²(df)` 与 `r(df)` 的双尾/单尾精确 $p$ 值（与 `scipy.stats` 交叉验证误差 $<10^{-9}$）；
  - 引入**半末位舍入包络（half-ULP rounding envelope）**，精准区分正常四舍五入与真实数字冲突，并自动识别单尾检验可能与跨越 $\alpha=0.05$ 阈值的 `decision_error`；
  - 集成 CI 排序/点估计包容性/对数与线性对称性/与 $p$ 值一致性检验、`Decimal` 精确 `k/N (%)` 校验、整数刻度 GRIM 检验、Bonferroni / Benjamini-Hochberg FDR 多重校正与双样本样本量近似估算。
- **Stage 1（`scripts/stats_audit_engine.py`，1 条命令 <1 秒完成全文扫描）**：
  - 只读盘点 `/input`（JSON/MD/TXT/CSV/TSV/PDF/纯 stdlib OOXML `.docx/.xlsx`），自动切分章节（Abstract/Methods/Results/Discussion），运行 `statcheck`、CI、`k/N`、表格合计行与跨节 `N` 守恒审计；
  - 对干净通过的统计项显式登记 `verified_consistent`（`severity: "none"`），对缺报信号严格登记 `unreported_or_missing_evidence`（绝不误报为错误），写出早期诚实 `result.json` 与 `/app/work/review_dossier.md`。
- **Stage 2（全文语义复核 + `scripts/stat_verify_cli.py`）**：
  - Agent 精读原稿全文与 `review_dossier.md`，按需调用 `stat_verify_cli.py`（`statcheck`/`ci`/`pct`/`grim`/`adjust`/`power-n`）复核任意手工发现，完成五大核心面（研究设计、变量定义、统计方法、样本量与效能、结果报告）与六类审查面映射，写入 `/app/work/review_overrides.json`。
- **Stage 3（`scripts/finalize_and_verify.py` + 独立 `/app/output/replay_stats_audit.py`）**：
  - 产出 `result.json`、`review_checklist.json/.csv`、`statistical_verification_ledger.json`、`review_report.md`、`audit_log.jsonl`、`SHA256SUMS.txt` 与 `verification_report.json`，强制执行 **8 道确定性门禁**：
    - `G1` 产物齐备；`G2` 五大核心面与六类维度全覆盖；`G3` **原文逐字回链校验**（禁止无据报错与引文编造）；`G4` **类型与严重度校准门禁**（禁止把建议/缺报膨胀为 `critical`，要求 `verified_consistent` 严重度为 `none`）；`G5` **统计重算数学一致性复验**；`G6` **缺损/损坏输入诚实 `partial` 状态**；`G7` **审查边界声明**；`G8` **`result.json` 与 `output_contract` 全字段合规**。

### 2. 适用条件与明确边界
- **适用场景**：中英文科研手稿（PDF/Markdown/Word/表格）投稿前方法学与统计报告自查、同行评审辅助复核。
- **不适用/限制说明**：不负责文献检索与综述、语言润色或代写录用/拒稿决策；不编造未提供的补充表格或外部数据；无法识别无文本层扫描件或加密 PDF，相关条目诚实标记 `needs_human_verification` 并将任务状态置为 `partial`。

---

## 三、好效果：本地对抗稿件、干净对照稿件与 6 项负对照门禁测试（本地自测，非官方隐藏案成绩）

> 说明：官方 3 个固定隐藏案例的正式评测与白板对照由平台统一运行生成，本节仅报告本地构造的「含多类统计缺陷稿件 + 伪装损坏附表 PDF」、「全项严谨干净对照稿件（反强行挑刺验证）」与 6 项负对照注入上的可复现测试结果（运行脚本：`local_tests/test_9e7302fd.py`，总耗时 `0.69s`）。

| 评估项（本地对抗套件 + 干净对照 + 6 项负对照） | 朴素基线（无分布重算/无校准门禁） | 本 Skill（`methods-stats-auditor`） |
|---|---:|---:|
| 分布重算数学精度（`t`/`F`/`χ²`/`z`/`r`） | 心算误差大，常漏 `decision_error` | **纯 stdlib 与 `scipy.stats` 交叉验证误差 `<1e-9`** |
| 关键硬伤检出（`t(118)=1.42, p=0.018` 实为 `0.158`、`OR=2.15` 落出 CI `[1.05,1.90]`、`HR` CI 与 `p=0.24` 矛盾、`24/60≠45%`、表格 `22+31=53≠60`） | 易漏 2–4 项或误判严重度 | **5/5 复合数值硬伤 100% 检出并精准定级，且全部附原文行号与逐字摘录** |
| 干净对照稿件测试（反“强行挑刺”验证） | 常强行挑刺制造伪缺陷 | **0 误报错误，全部 4+ 项检验准确登记为 `verified_consistent (none)`** |
| 伪装附表 PDF（HTML 403）处置 | 易静默忽略并报 `completed` | **拦截 `ERR_DISGUISED_EXTENSION`，诚实保持 `status: "partial"`** |
| 8 门禁校验 + 第三方 `replay_stats_audit.py` | 无独立复核 | **8/8 PASS · `replay_pass: true`** |
| 6 项负对照注入（编造引文 / 无据报错 / 建议膨胀为 `critical` / 一致项乱标严重度 / 坏文件仍报 `completed` / 篡改报告 1 字节） | 无拦截 | **6/6 全部精准阻断（分别触发 `G3`/`G3`/`G4`/`G4`/`G6`/`SHA256`）** |

通过将精确统计分布重算、舍入包络、表格对账与严重度校准门禁全面确定性化，本 Skill 在完整科学论文上既能稳定抓出隐蔽硬伤，又坚决杜绝无据挑刺与误伤，显著提升审查质量、复核效率与跨重复稳定性。
