# 作品说明：`experiment-feasibility-auditor` v2.0（实验方案资源与风险可行性审查 Skill）

> **v2.0 升级亮点**：新增模式无关的深层递归合同发现（同时自动解析嵌套 JSON、YAML、CSV/XLSX 与 Markdown 管道表格中的价格/资源/预约/有限参数域合同）；升级为**真 CPM 有向无环图（DAG）关键路径求解器**（结合 `depends_on` 串并行依赖与采购/伦理前置货期计算精确完工期，并自动拦截循环依赖）；新增 PDF 连字与换行容错的原文逐字回链校验、Stage 2 预填模板 `/app/work/audit_findings_template.json` 及受控 `replace_blockers` 机制，显著降低多轮运行方差。

## 一、好任务：解决什么真实问题，为什么值得做

科研实验方案在纸面上往往“技术路线通顺”，但真正决定实验能否开工的，是分散在多版本候选方案、设备与耗材清单、价格表、仪器排期日历、样本库存、有限参数域以及伦理/安全规范中的硬约束。现有基础 Agent 在执行实验方案可行性审查时存在五个高频失效点：

1. **只评技术合理性，不核资源与算术硬约束**：面对多版本候选方案（如 `v1` / `v2` / `v3`）及显式资源/价格/预约合同时，心算预算加总、单位换算（`K ↔ °C`、`MPa ↔ kPa`、`µL ↔ mL`）、样本损耗公式与预约时段冲突极易出错，甚至漏掉方案自身的算术矛盾。
2. **把“方案没写”默许为“已经满足”**：设备型号/精度缺失、耗材未列单价、对照组未计入样本总量、伦理审批状态未说明时，基础 Agent 常默许通过，留下真实开工阻塞。
3. **结论停留在“建议进一步确认”，无法直接决策**：没有把候选方案明确分流为「可推进 / 有条件可行（附具体门禁条件、责任人与核验方式）/ 需改设计 / 须转人工审查」，也没有定位具体阻塞章节与版本演化差异。
4. **混淆规划假设与现实事实**：将组织方前瞻性规划合同误述为真实实验室报价、已获批安全审批或已测实验结果。
5. **过程不可复核、跨版本容易误判**：缺少原文逐字定位、计算公式证据链与独立复跑校验脚本，换一个人无法复核判断依据。

本题将“多格式材料盘点 → 多版本方案对齐 → 确定性 `Decimal` 算术与资源/排期/样本/参数域求解 → 七大约束域逐项审查 → 8 道门禁与第三方独立复跑核验”沉淀为可复用 Agent Skill，把实验开工前自查变成可审计的工程闭环。

---

## 二、好作品：方案设计、关键流程、输入输出与适用条件

### 1. 三段式确定性优先架构（`Decimal` 引擎 + 语义精修 + 8 门禁独立核验）
- **核心设计原则**：Contract-First（动态解析 `/input/case.json` 与 `/input/task.md` 的 `case_id` 及全部 `output_contract` 字段，Stage 1 立即写出早期诚实 `result.json` 骨架）、纯 Python 3.9+ 标准库零外部硬依赖离线运行、运行时自动探测 PDF/OCR 工具。
- **Stage 1（`scripts/feasibility_audit_engine.py`，1 条命令 <1 秒完成底层重活）**：
  - 只读盘点 `/input`（绝不修改原输入），执行 SHA-256 哈希、魔数嗅探（精准拦截伪装 `.pdf` 的 HTML、截断/加密/无文本扫描 PDF、权限拒绝与空文件）以及多格式解析（JSON/CSV/TSV/MD/PDF/纯 stdlib OOXML `.docx/.xlsx/.pptx`）；
  - 自动发现多版本候选方案（`v1`/`v2`/`v3` 或任意多方案）并汇聚资源、价格、预约日历、样本供给、有限参数域与合规合同；
  - 运行 **6 个确定性求解器**（全程 `Decimal` 精确运算零浮点漂移）：
    1. **预算与单价对账器**：逐行核算 `qty * unit_price` 与管理费，比对方案自报总价（拦截内部算术矛盾 `PLAN_TOTAL_ARITHMETIC_MISMATCH`）与预算上限（`BUDGET_EXCEEDED`），缺失单价绝不按 0 处理，跨币种无汇率直接阻断；
    2. **排期、预约冲突与前置货期关键路径求解器**：拆解设备占用/人工/等待/检测周转工时，检测仪器预约区间重叠（`BOOKING_CONFLICT_OVERLAP`）、未等采购货期或审批完成即开工的前置违规（`LEAD_TIME_GATING_VIOLATION`）与总工期超期（`DEADLINE_EXCEEDED`）；
    3. **单位感知样本守恒求解器**：按 `groups * conditions * replicates * timepoints * per_sample * (1 + attrition)` 核算并在统一单位（如 `µL -> mL`）下与可用库存比对；
    4. **有限参数域与单位一致性审计器**：自动执行物理量纲换算（温度 `K/°C/°F`、压力 `Pa/kPa/MPa/bar/atm`、质量/体积/浓度/时间/长度/功率等）并校验区间 `[min, max]` 或离散允许集，显式拦截缺失单位（`MISSING_PARAMETER_UNIT`）与量纲不匹配；
    5. **四态设备材料匹配器**：严格标注 `available`（已具备）/ `outsourceable`（可外协）/ `procurement_needed`（需采购）/ `unavailable`（不具备）/ `unverified_missing_spec`（信息不明）；
    6. **合规触发扫描器与跨版本差异对比器**：自动识别人体（IRB）、动物（IACUC）、生物安全（IBC/BSL）、危化品/物理危害（EHS）与个人数据（DPO）触发词及审批状态，并追踪 `v1 -> v2 -> v3` 解决的阻塞项与新引入的回归项。
- **Stage 2（语义精修 + `scripts/calc_helper.py` 确定性计算助手）**：
  - Agent 审阅真实科研原文与 `/app/work/audit_dossier.md`，用 `calc_helper.py` 复核任何纯文本形态的算式与单位换算（杜绝心算），补齐自然语言假设、对照组、风险降级、伦理细节及自定义 `output_contract` 字段，写入 `/app/work/audit_findings.json`。
- **Stage 3（`scripts/finalize_and_verify.py` + 独立 `/app/output/replay_audit.py`）**：
  - 输出 `result.json`、`feasibility_checklist.json/.csv`、`resource_budget_schedule.json`、`version_comparison.json`、`confirmation_and_escalation.json`、`feasibility_report.md`、`audit_log.jsonl`、`SHA256SUMS.txt` 与 `verification_report.json`，强制执行 **8 道确定性门禁**：
    - `G1` 产物齐备；`G2` 全部候选方案 100% 覆盖七大约束域；`G3` **防默许门禁（Absent ≠ Satisfied）**；`G4` **程序化原文逐字回链核验**；`G5` **`Decimal` 算术复核零漂移**；`G6` **结论与硬阻塞/缺损诚实一致**；`G7` **前瞻规划边界与来源规范**；`G8` **`result.json` 与 `output_contract` 全字段合规**。

### 2. 适用条件与明确边界
- **适用场景**：单版本或多版本实验方案开工前资源、预算、排期、样本、参数域、风险与伦理安全可行性审查。
- **不适用/限制说明**：不负责实验执行、原始数据分析或论文撰写；不连接外部真实实验室预约系统或采购 ERP，所有资源/价格/排期合同均显式标注为前瞻性规划约束；无法解密带密码 PDF 或绕过 OS 权限拒绝，异常如实登记并将任务状态诚实置为 `partial`。

---

## 三、好效果：本地对抗基准与 6 项负对照门禁测试（本地自测，非官方隐藏案成绩）

> 说明：官方 3 个固定隐藏案例的正式评分与基础 Agent 白板对照由平台统一运行生成，本节仅报告在本地合成的「3 版本候选方案（`plan_v1` / `plan_v2` / `plan_v3`）+ 真实科研文献 + 显式资源/价格/预约/参数域合同 + 伪装 HTML 的损坏 PDF」对抗基准与 6 项负对照故障注入上的可复现自测结果（运行脚本：`local_tests/test_2e2c5820.py`，总耗时 `0.83s`）。

| 评估项（本地 3 版本对抗套件 + 6 项负对照注入） | 朴素基线（纯提示词无算术/回链门禁） | 本 Skill（`experiment-feasibility-auditor`） |
|---|---:|---:|
| `plan_v1` 8 类复合硬阻塞检出（自报总价算术错 12000 vs 15600、超预算、仪器预约重叠、超 25 天工期、Day 4 早于 10 天采购货期、33.12 mL > 25000 µL 样本短缺、95 °C 超域、Cryo-TEM 不可用） | 易漏算术错、单位换算或前置货期冲突 | **8/8 硬阻塞 100% 精准检出**，准确判 `infeasible` |
| `plan_v2` 跨版本回归与隐蔽缺陷检出（`338.15 K -> 65 °C` 跨单位通过、但漏写 `pressure` 单位且引入未批 `mice` IACUC 触发） | 易误以为新版本全面更优或漏单位/伦理 | **精准换算 `338.15 K = 65 °C`，同时拦截 `MISSING_PARAMETER_UNIT` 与 `ETHICS_ANIMAL_IACUC`** |
| `plan_v3` 跨单位校验与可执行条件裁决（`0.5 MPa -> 500 kPa`、`21.6 mL <= 25 mL`、`10600 <= 14000 CNY`、仅剩采购到货条件） | 常笼统回复“建议进一步确认” | **准确排位第 1，判 `conditionally_feasible` 并列出可核验门禁条件** |
| 伪装 `.pdf`（HTML 404）识别与诚实状态 | 易静默忽略并报 `completed` | **拦截 `ERR_DISGUISED_EXTENSION`，诚实保持 `status: "partial"`** |
| 8 门禁校验 + 第三方 `replay_audit.py` + 幂等复跑 | 无独立复核 | **8/8 PASS · `replay_pass: true` · 重复运行 CSV 字节一致** |
| 6 项负对照故障注入（编造引文 / 无证据标 `pass` / 对阻塞方案标 `feasible` / 存在坏文件仍标 `completed` / 缺 `output_contract` 字段 / 篡改输出 1 字节） | 无拦截 | **6/6 全部精准阻断（分别触发 `G4`/`G3`/`G6`/`G6`/`G8`/`SHA256`）** |

通过将多版本对比、精确 `Decimal` 资源/算术/单位求解与 8 道程序化诚实门禁全部前置到确定性脚本中，本 Skill 把 Agent 推理预算聚焦于高价值的语义与科研依据复核，确保结果高度准确、可复跑且跨 3 次重复评测低方差。
