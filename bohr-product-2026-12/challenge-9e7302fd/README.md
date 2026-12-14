# `methods-stats-auditor` v3.1 — 研究方法与统计审查 Skill (`challenge-9e7302fd`)

面向完整科研稿件与附表的原生合同优先（Native-Contract-First）方法学与统计审查 Skill：通过纯 Python 全精度确定性统计核验工具、证据索引与只读输入绑定回放机制，产出有据可查、高精密抗误报、可独立复算的作者级审查单。

## 核心架构（v3.1）
1. **Step 1 — 轻量只读巡检与证据索引 (`scripts/inspect_and_index.py`)**：全量计算 `/input` SHA-256，解析原生 `output_contract`，构建按 ID 查询的证据索引 (`/app/work/evidence_index.jsonl`)，执行高精密统计候选初筛（含真实整数舍入包络、CI-交互 `p` 值防误绑、表列可加性与汇合百分比守卫），落盘完整可审计账本 `/app/output/statistical_verification_ledger.json`、紧凑简报 `/app/work/review_brief.md` 以及诚实早期 `partial` checkpoint（重复执行保留已编辑草稿与结果）。
2. **Step 2 — 原生结果直写与批量统计计算器 (`scripts/stat_verify_cli.py`)**：由 Agent 直接按原生 `output_contract` 编写 `/app/output/result.json`，按需用单条 `batch` 命令一次复算多个 `statcheck`（t/F/χ²/z/r）、CI、精确 `k/N`、量纲不变 Student/Welch t、精确 2×2 Fisher/χ²/OR/RR、GRIM、Bonferroni/Holm/BH FDR 及效能样本量，并支持按需检索证据卡片与可选渲染 `review_report.md` / `review_checklist.csv`。
3. **Step 3 — 只读 4 维核验与输入绑定回放 (`scripts/verify_and_seal.py` + `scripts/replay_stats_audit.py`)**：严格不改写 `/app/output/result.json`，通过精确 JSON Pointer 核验原生合同类型/闭合 schema/反 TODO、原文引文回链（保留负号）、严重度校准、全精度账本一致性，并签发绑定输入+输出双 SHA-256 的 `audit_manifest.json` 与 `SHA256SUMS.txt`。

## 文件清单
- `SKILL.md` — 精简执行协议与五问校准规范
- `scripts/contract_core.py` — 共享原生合同解析器与只读递归类型/闭合 schema 核验器
- `scripts/stat_math.py` — 纯 Python 全精度统计分布与检验核验引擎（零第三方数值依赖）
- `scripts/review_common.py` — 多模态文本/PDF/OOXML/CSV 解析、物理行号定位、证据索引与负号安全引文回链
- `scripts/inspect_and_index.py` — Step 1 巡检、证据索引、高精度初筛与诚实早期落盘
- `scripts/stat_verify_cli.py` — 批量统计计算、证据按需查询与可选伴生报告渲染 CLI
- `scripts/verify_and_seal.py` — Step 3 只读 4 维核验与输入绑定签章
- `scripts/replay_stats_audit.py` — 零依赖第三方输入绑定回放核验器
- `templates/methods_stats_checklist.yaml` — 五大审查面与六类学术审查维度词表
- `schemas/result_schema.json` — 开放合同默认参考 Schema（原生 `output_contract` 优先）
- `references/` — 统计公式、4 维核验说明与异常校准手册
- `examples/minimal_example.md` — 最小完整调用示例（明确标明为示意输出）
