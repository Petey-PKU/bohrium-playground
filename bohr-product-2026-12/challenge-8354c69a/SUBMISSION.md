# 作品说明：`experiment-anomaly-attributor` v2.0（实验结果判读与异常归因 Skill）

## 一、好任务：解决什么真实问题，为什么值得做

实验完成后，科研人员面对的往往不是干净的单张小表，而是带多行仪器元信息头的上百条原始弯曲/力学曲线（如 197 条曲线 + 样品工作簿 + MATLAB 脚本）、含多行合并标题与单位行的多工作表原始实验 Excel（如 12-sheet 主实验表 + 论文全文）以及多划分/多估计器计算实验表（如 5-split × 2-estimator）。基础 Agent 的典型断链包括：

1. **多行仪器头与大批量曲线无法全量读入**：Instron/MTS 等仪器导出文件常含 5–30 行前置元信息头与独立单位行，且上百条曲线远超上下文窗口，易漏检平线掉线、量程削顶饱和、零点漂移、提前截断与极端峰值异常。
2. **多表头 Excel 工作簿错位或丢列**：真实主实验工作簿前几行常为实验标题与单位副表头，按首行硬解析会整表错位或丢单位。
3. **平衡双组/配对分裂缺少精确统计比较**：在 5-split × 2-estimator 对比中，全局 MAD 会被双峰分布掩盖，且缺少逐 split 配对差值、胜率与配对 $t/p$ 检验。
4. **单因臆测、编造湿实验结论与空泛复核步骤**：缺少“支持证据 vs 排除证据”对照、相关与因果风险警示，以及第二人可执行的精确文件/行级复核动作。

本 v2.0 作品构建了端到端确定性多模态信号与表格诊断引擎、配对分裂统计器、跨文件样品对账器与 8 门禁独立复跑体系。

---

## 二、好作品：v2.0 架构与关键能力

### 1. 三段式确定性优先架构（多模态引擎 + 切片/配对助手 + 8 门禁独立复跑）
- **Stage 1（`scripts/anomaly_diagnostic_engine.py` v2.0，1 条命令 <1 秒完成全量审计）**：
  - **自适应多行仪器头曲线解析器**：自动跳过 1–60 行仪器元信息头并抽取键值对（试样号、量程、速率）与独立单位行，精准解析 197+ 条原始弯曲曲线（含短截断曲线）；提取峰值、积分面积 `auc_trapz`、初始刚度斜率 `initial_slope`、峰后骤降比，自动检出平线零方差、上下限削顶饱和、零点漂移（`INITIAL_BASELINE_OFFSET`）、突变毛刺/断裂、非单调轴、提前截断与队列 Modified Z 离群。
  - **自适应多表头 `.xlsx/.xls` 解析器**：自动定位前 15 行中的真实列名行并融合紧随其后的单位副表头（如 `conc_measured (mg/L)`），全量索引全部工作表无截断，并自动将原始曲线文件名/试样号与工作簿 `sample_id` 交叉对账（`trace_workbook_linkage`）。
  - **配对 Split × Estimator 统计与组内标度漂移检测器**：自动计算逐 split 配对差值、胜率（如 5/5）、纯标准库精确配对 $t$ 检验 $p$ 值与单 split 离群，并用组内池化 MAD 标度检测系统性批次偏移。
  - **MATLAB `.m` 与论文 PDF 串联 + 预填模板**：抽取 `.m` 函数、阈值常数与文件引用；提取 PDF 正文摘要；容器含 `matplotlib` 时自动输出队列与配对对比 PNG 图；自动写出早期诚实 `result.json`、完整 `/app/work/anomaly_dossier.md` 及零摩擦预填模板 `/app/work/attribution_overrides_template.json`。
- **Stage 2（领域归因 + `scripts/slice_helper.py`）**：基于预填模板完成五段归因（趋势、异常点、竞品原因矩阵、可执行复核步骤、后续实验建议）与六类实验要素交叉回指，并用 `slice_helper.py --group-by / --pair-by / --exclude-rows` 做子组与剔除离群敏感性重算。
- **Stage 3（`scripts/finalize_and_verify.py` + 独立 `/app/output/replay_anomaly_audit.py`）**：输出 `result.json`、`trend_summary.json`、`anomaly_table.json/.csv`、`cause_matrix.json`、`verification_checklist.json`、`diagnostic_report.md`、`SHA256SUMS.txt` 并强制执行 8 道确定性门禁（`G1`–`G8`）。

### 2. 适用条件与明确边界
- 纯 Python 3.9+ 标准库核心（自动利用 `openpyxl`/`xlrd`/`scipy`/`matplotlib`/`fitz`）。绝不编造湿实验测量、未记录故障原因、缺失重复或未知单位，所有源表缺失单位与歧义如实保留于 `source_ambiguities[]`，损坏文件强制 `status: "partial"`。

---

## 三、好效果：v2.0 多模态复合对抗基准与 6 项负对照验证（本地自测，非官方隐藏案成绩）

> 说明：官方 3 个固定隐藏案例评测由平台统一运行生成，本节仅报告本地构造的「50 条带 6 行仪器头与独立单位行的弯曲曲线 + 多表头双工作表 `.xlsx`（Row 1–2 标题、Row 3 列名、Row 4 单位行）+ MATLAB `.m` 脚本 + 5-split × 2-estimator 计算表 + 伪装损坏日志 PDF」与 6 项负对照注入的可复现自测结果（`local_tests/test_8354c69a.py`，耗时 `0.65s`）。

| 评估项（本地 v2.0 多模态对抗套件 + 6 项负对照） | 朴素基线 / v1.0 局限 | 本 Skill v2.0（`experiment-anomaly-attributor`） |
|---|---:|---:|
| 50 条带 6 行仪器头 + 独立单位行曲线解析与 5 类异常检出（平线/削顶/短截断/5×峰值/零点漂移 +25 N） | 抽样漏检或被仪器头阻塞 | **50/50 全量解析（含 12 点短截断曲线），5/5 异常 100% 检出** |
| 多表头 `.xlsx`（Row 1–2 标题、Row 3 列名、Row 4 单位）与无单位列歧义保留 | 首行硬解析易错位丢列 | **自动定位 Row 3、融合单位 `conc_measured (mg/L)`，同时标记 `mystery_signal` 单位歧义** |
| 曲线试样与工作簿 `sample_id` 对账 + MATLAB `.m` 摘要 | 人工核对易遗漏 | **自动对账 `matched=12` 并抽取 `.m` 阈值与函数** |
| 5-split × 2-estimator 配对统计（`EstA` vs `EstB`） | 缺少逐 split 配对检验 | **精准输出 `wins=5:0`、配对差值与精确配对 $t/p$（$p<0.001$）** |
| 8 门禁校验 + 第三方 `replay_anomaly_audit.py` + 6 项负对照（幽灵文件/缺排除证据/空泛步骤/坏文件报 `completed`/孤儿 `cause_id`/篡改 CSV 1 字节） | 无拦截 | **8/8 PASS · `replay_pass: true` · 6/6 负对照全阻断（`G3`/`G5`/`G5`/`G6`/`G7`/`SHA256`）** |
