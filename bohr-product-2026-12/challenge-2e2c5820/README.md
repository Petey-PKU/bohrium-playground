# Experiment Feasibility Auditor · 4.1

供组内立项复核、送审自查和版本比较使用。脚本从原始材料复算费用、工期、占机、样本和离散参数，评审人核实科学判断及放行范围。所有示例均为虚构规划。审查结果不能证明已获审批、已完成预约或已取得实验效果。

## 快速运行

Python 3.9 以上。内置示例和原生合同校验只用标准库。在包根目录执行 `python3 -B eval_kit/evaluate.py`，验证完整示例、双策略选版、评审合并与离线重放。开发仓库可加 `--full` 运行独立回归。详见 [光学读数示例](examples/minimal_example.md)。

处理实际工单时，将原件放入 `input/`，为每份工单使用独立工作区。先运行

```bash
python3 -B scripts/audit.py inspect --input input --work work --output output
```

对照 `task.md`、`case.json` 和 `work/review_brief.md`，核实 `work/facts.json`、原文及版本。按 [SKILL.md](SKILL.md) 建立 `work/agent_review.json`。无需补充时可使用 `templates/agent_review.json` 的空对象结构。用 `plan_updates` 写分版判断，工单专属字段放在 `native`。随后运行

```bash
python3 -B scripts/audit.py finish --work work --output output --review work/agent_review.json
python3 -B scripts/audit.py replay --input input --output output
```

有 `must_fix` 时按提示修正评审输入并重跑 finish。保留输出目录和初稿，交付件由 finish 一并生成。重放核对原件、四份产物和 `replay_manifest.json` 中的散列。清单与原件若同时被改写，散列无法证明来源真实性。

## 复核顺序

1. 在 `result.json` 查原版裁决。默认 `latest_nonblocked` 选无硬阻塞的最新可行或有条件可行版本。仅工单明确要求 `feasible_before_conditional` 时才先比较等级。无合格原版则推荐为空。`completed` 表示审查已完成，开工另需核对放行条件。`partial` 提示仍有工作或证据缺口。
2. 在 `feasibility_report.md` 核对硬阻塞、时间交集、准备起点、最早结束、修订和未决事项。在 `feasibility_checklist.csv` 按责任人分派七域复核。逐版签署时查看合规行的版本备注、条件和限制。按纯文本导入，禁用公式计算。
3. 在 `calculation_ledger.json` 用 `calculation_index[calculation_id]` 的 JSON 指针查评审、计算或合同依据。按 `evidence_id` 核对原文位置与原值。`conflict_evidence` 分列保留和舍弃的来源。闭合的原生合同仅输出声明的字段，账本保留全部判断。
4. 查看每版 `counterfactual.trials`。原始组合数包含重复选项。单位等价的组合只计一个状态。并列最优时 `tied_optimal_alternatives` 包含所选代表。未穷举或仍有计算缺口时不宣称最小。原版通过时 `revision` 为空。

## 适用范围与维护

详见 [输入与计算约定](references/input_and_math.md)。带明确对应关系的预约给出依赖路径的日历边界，跨设备排程、人员冲突、科学充分性和审批适用性仍需人工确认。缺少 PDF 工具、图像页、错位表格或相互矛盾的合同可能影响判断。原生合同校验覆盖文档列出的递归规则，外部引用及复杂组合需另查。扩展规则时同步修改 `schemas/`、模板、示例及回归，并在发布前逐文件核对冻结版本。
