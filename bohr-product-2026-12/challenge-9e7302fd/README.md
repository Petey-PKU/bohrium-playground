# 研究方法与统计审查 · M5.1

在 Harbor 将整包放入 /skills/weekly-skill/，加载根目录 SKILL.md。只需 Python 3.9+ 标准库。按 /input/ 的工单审查具体主张，在 /app/work/ 复算，直接编辑 /app/output/result.json 和指定附件。
Write and edit the native deliverables directly. Tool output is supporting evidence. If a tool misses a source, misreads a field, or cannot express the requested contract, inspect the original material, correct the affected result, and record the change.
直接按工单原生要求编写和修订最终交付件。发现工具漏读、错配或无法表达工单要求时，依据原始材料纠正受影响内容，并保留变更依据。

## Step 1　读工单、清点和定位

用实际文件名替换示例，逐份核对 PDF、XLSX、DOCX、CSV、YAML 等原件的坐标、版本和读取可靠性。

```sh
cat /input/case.json /input/task.md
python3 /skills/weekly-skill/scripts/source_reader.py inventory /input/
python3 /skills/weekly-skill/scripts/source_reader.py read /input/paper.pdf
```

可用 `python3 /skills/weekly-skill/scripts/scaffold.py` 尽早保留合同允许的 partial 草稿。依据[审查方法](references/review_method.md)，从主要结论追溯到方法和数据。某页无法读清时记录受影响判断，继续核对其余部分。

## Step 2　一次批算并保存复核记录

参照[统计判断](references/statistical_decisions.md)，将全文和表格中全部可复算的 2×2 表、t/z/χ²/F 检验、多重校正、CI 包含性、百分比舍入带、样本流和功效写入 /app/work/jobs.json。用 --source 附上原件坐标，参数数组示例见[工具用法](references/tools.md)。

```sh
python3 /skills/weekly-skill/scripts/stat_calc.py --batch /app/work/jobs.json --out /app/work/stat_calculations.json
```

## Step 3　原生直出与 1 秒只读伴随导出

参照[证据与分级](references/severity_and_evidence.md)，按 output_contract 直接编写和修订 /app/output/result.json 及工单指定附件。保留原始标识、状态、出处、限制与变更依据。

```sh
python3 /skills/weekly-skill/scripts/export_companion.py --input /input --work /app/work --output /app/output
```

导出器自动运行只读 check_output.py，核对 result.json 前后哈希及修改时间。作者可逐项阅读 review_report.md，在 review_checklist.csv 中回复。复核人可用 statistical_verification_ledger.json 查找批算、输入指纹与受限页。

若工单禁止额外输出文件，伴随件进入 /app/work/companion/。默认保留同名手写文件。查看回执中的 companion_dir、preserved 与 warnings，按原件酌情修订主结果并再导出。见[交付检查](references/delivery.md)。

## 最小调用示意

给 Agent 的任务可以是“审查方法第 2 段与表 1 的检验是否一致，按原工单交付”。若方法明确写明双侧 Fisher 概率排序，表 1 两组分别为 8/12、3/12 且报告 p=0.041，可回复“表 1 的双侧 Fisher 复算为 0.09953，所列值接近未校正 Pearson 结果。请核对原始输出及表注，再同步更新结论”。这段仅为示意，完整输入、算式和示例输出见 [教学示例](examples/worked_example.md)。

规则和示例用于学习判断条件。请用每次实际工单重新核验，缺少原始数据时，汇总数复算无法证明个体层模型或分析代码正确。

仅在本地沙箱中，将 /skills/weekly-skill/、/input/、/app/work/、/app/output/ 替换为对应的安装、输入、工作和输出目录。
