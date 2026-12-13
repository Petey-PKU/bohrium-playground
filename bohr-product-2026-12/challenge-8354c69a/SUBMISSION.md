# 作品说明：`experiment-anomaly-attributor`（实验结果判读与异常归因 Skill）

## 一、好任务：解决什么真实问题，为什么值得做

实验完成后，科研人员面对的往往不是干净的单张小表，而是几十至数百条原始力学/仪器曲线（如 197 条弯曲曲线 + MATLAB 处理脚本）、多工作表原始实验 Excel 工作簿（如 12 个工作表 + 论文全文）以及多划分/多估计器计算实验结果。现有基础 Agent 在该场景下存在五个核心痛点：

1. **大批量原始曲线无法全量审阅**：上下文放不下上百条原始曲线文件，抽样几条极易漏检传感器掉线（平线）、量程饱和削顶、提前中断截断与极端峰值异常。
2. **趋势复述与异常阈值黑箱化**：缺乏明确区间、稳健基线（中位数/IQR/MAD）与可复算阈值，把正常波动当异常或遗漏真实异常。
3. **平衡分组漂移被整体方差掩盖**：在 5-split × 2-estimator 或多批次对照中，若只用全局 MAD，两组等大样本的显著系统偏移会抬高全局 MAD 从而漏检组间漂移。
4. **单因臆测与混淆相关/因果**：缺乏竞品假说的“支持证据 vs 排除证据”对照，且容易在缺少实验日志时凭空编造湿实验根因或补造重复。
5. **复核建议空泛不可执行**：只写“检查数据质量”，没有把动作落到具体文件、工作表、行号与可复算指标上。

本题将“多模态实验数据全量入库 → 趋势/曲线形态/行级离群/组内标度组间漂移确定性求解 → 竞品假说支持与排除矩阵 → 第二人可执行复核清单与后续实验建议 → 8 门禁独立复跑核验”固化为可复用 Agent Skill。

---

## 二、好作品：方案设计、关键流程、输入输出与适用条件

### 1. 三段式确定性优先架构（多模态信号诊断引擎 + 敏感性切片精修 + 8 门禁独立复跑）
- **Stage 1（`scripts/anomaly_diagnostic_engine.py`，1 条命令 <1 秒完成全量信号审计）**：
  - 只读盘点 `/input`（支持多文件原始曲线 CSV/TSV/TXT、多工作表 `.xlsx` [支持 `openpyxl` 及纯 stdlib OOXML 真实工作表名与稀疏列对齐解析]、MATLAB `.m`/`.mat`、JSON 与论文 PDF）；
  - **多维度确定性检测器**：
    1. **曲线形态与队列异常器**：对每条原始曲线计算 `n_points`、峰值位置/幅值、梯形积分面积 `auc_trapz` 与 `y_sd`，自动检出平线零方差（`FLATLINE_ZERO_VARIANCE`）、上下限削顶饱和（`UPPER/LOWER_SATURATION_CLIPPING`）、一阶差分 MAD 突变毛刺/断裂（`ABRUPT_SPIKE_OR_FRACTURE_DROP`）、非单调自变量轴、相对队列中位长度的提前截断（`truncated_trace`）及跨队列峰值/面积 Modified Z 离群；
    2. **多表趋势与行级异常器**：计算 OLS 斜率/$R^2$、Spearman $\rho$、峰值与尾部平台期，联合 Iglewicz–Hoaglin Modified Z（$|M_i|\ge 3.5$ / $\ge 5.0$）与 Tukey $1.5/3.0\times\text{IQR}$ 定位精确 `source_file@sheet:row`；
    3. **组内稳健标度组间漂移检测器**：使用**组内中位 MAD 池化标度**（而非会被双峰分布放大的全局 MAD），精准检出多批次漂移与 5-split × 2-estimator 平衡双组系统偏移；
    4. **源歧义自动保真**：对缺失单位的表头自动登记至 `source_ambiguities[]`，对 `NA/BLQ/ULOQ/ND` 标记排除均值而不误转为 0；容器含 `matplotlib` 时自动在 `/app/output/figures/` 渲染队列诊断图 PNG 预览；
  - 立即写出早期诚实 `result.json` 与 `/app/work/anomaly_dossier.md`。
- **Stage 2（领域归因精修 + `scripts/slice_helper.py` 敏感性重算助手）**：
  - Agent 结合伴随论文/MATLAB 脚本与 `anomaly_dossier.md`，用 `slice_helper.py` 做任意子组汇总与剔除离群行前后的敏感性对照，完善五段结构（趋势、异常点、竞品原因矩阵、可执行复核步骤、后续实验建议）与六类实验要素交叉回指，写入 `/app/work/attribution_overrides.json`。
- **Stage 3（`scripts/finalize_and_verify.py` + 独立 `/app/output/replay_anomaly_audit.py`）**：
  - 产出 `result.json`、`trend_summary.json`、`anomaly_table.json/.csv`、`cause_matrix.json`、`verification_checklist.json`、`diagnostic_report.md`、`audit_log.jsonl`、`SHA256SUMS.txt` 与 `verification_report.json`，强制执行 **8 道确定性门禁**：
    - `G1` 产物齐备；`G2` 五段结论与六类实验要素全覆盖；`G3` **异常行/文件存在性与阈值溯源**；`G4` **Modified Z 统计量复算零漂移**；`G5` **竞品假说支持/排除/因果风险与可执行复核动作纪律（自动拦截“检查数据质量”等空泛步骤）**；`G6` **源歧义保留与坏文件诚实 `partial` 状态**；`G7` **复核步骤与后续实验与 `cause_id` 强关联**；`G8` **`result.json` 与 `output_contract` 全字段合规**。

### 2. 适用条件与明确边界
- **适用场景**：大批量原始曲线队列、多 Sheet 原始实验工作簿、多划分/多估计器计算实验表及含损坏日志的混合科研结果判读与异常归因。
- **不适用/限制说明**：绝不编造未测量的湿实验结果、未记录的设备故障日志或缺失的重复实验；源表缺失单位或阈值时如实登记至 `source_ambiguities[]`；遇到损坏或伪装 PDF 时诚实保持 `status: "partial"`。

---

## 三、好效果：本地三模态复合对抗基准与 6 项负对照门禁测试（本地自测，非官方隐藏案成绩）

> 说明：官方 3 个固定隐藏案例的正式评测与白板对照由平台统一运行生成，本节仅报告本地构造的「50 条原始弯曲曲线队列 + 2 工作表 `.xlsx` 原始工作簿 + 5-split × 2-estimator 计算表 + 伪装损坏日志 PDF」三模态复合对抗基准与 6 项负对照故障注入测试结果（运行脚本：`local_tests/test_8354c69a.py`，总耗时 `0.60s`）。

| 评估项（本地三模态复合对抗套件 + 6 项负对照注入） | 朴素基线（抽样/无组内标度/无门禁） | 本 Skill（`experiment-anomaly-attributor`） |
|---|---:|---:|
| 50 条原始弯曲曲线全量形态与离群检出（平线 `trace_014`、100 N 削顶饱和 `trace_021`、提前截断 `trace_027`、5 倍峰值异常 `trace_039`） | 上下文受限仅抽样，易漏 2–4 条 | **50/50 全量扫描，4/4 异常曲线 100% 精准定型与定位** |
| 2 工作表 `.xlsx` 审计（`Assay_Primary` S07 单点离群 + 无单位表头歧义；`Batch_QC` `Batch_C` 漂移） | 易漏第二工作表或私自猜测单位 | **双工作表全解析，精准捕获 `S07`、`Batch_C`（`modZ=-32.1`）并保留 `conc_response` 单位歧义** |
| 平衡 5-split × 2-estimator 组间偏移（`EstA ~96.1%` vs `EstB ~81.0%`） | 全局 MAD 被双峰放大导致漏检 | **组内稳健标度精准捕获系统偏移** |
| 剔除离群行敏感性重算（`slice_helper.py`） | 心算易错 | **精确对比全量 `max=95.0` vs 剔除后 `max=28.3`** |
| 伪装损坏日志 PDF（HTML 502）处置 | 易静默忽略并报 `completed` | **拦截 `ERR_DISGUISED_EXTENSION`，诚实保持 `status: "partial"`** |
| 8 门禁校验 + 第三方 `replay_anomaly_audit.py` + 6 项负对照注入（幽灵异常文件 / 缺排除证据 / 空泛“检查数据质量”步骤 / 坏文件报 `completed` / 孤儿 `cause_id` / 篡改 CSV 1 字节） | 无拦截 | **8/8 PASS · `replay_pass: true` · 6/6 负对照精准阻断（`G3`/`G5`/`G5`/`G6`/`G7`/`SHA256`）** |

通过将多模态信号与多表统计全量确定性化，并把竞品假说排除、源歧义保真与可执行复核动作写入程序化门禁，本 Skill 在真实批量实验数据上兼具高召回、高可复算性与低方差。
