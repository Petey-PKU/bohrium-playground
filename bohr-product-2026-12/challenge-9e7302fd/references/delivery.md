# M5.1 原生交付与只读伴随导出

Harbor 使用 /skills/weekly-skill/ 中的 Python 3.9+ 标准库工具。原件来自 /input/，计算留在 /app/work/。随时直接编辑 /app/output/result.json 和指定附件。
Write and edit the native deliverables directly. Tool output is supporting evidence. If a tool misses a source, misreads a field, or cannot express the requested contract, inspect the original material, correct the affected result, and record the change.
直接按工单原生要求编写和修订最终交付件。发现工具漏读、错配或无法表达工单要求时，依据原始材料纠正受影响内容，并保留变更依据。

## Step 1　清点并提取证据

```sh
cat /input/case.json /input/task.md
python3 /skills/weekly-skill/scripts/source_reader.py inventory /input/
python3 /skills/weekly-skill/scripts/source_reader.py read /input/paper.pdf
```

换成实际文件名。对 PDF、XLSX、DOCX、CSV 和 YAML 按页、格、段或行核对坐标、版本与可靠性。具体状态见[定位与计算](tools.md)。有条件时尽早保存一份标明未完成范围的原生草稿。

```sh
python3 /skills/weekly-skill/scripts/scaffold.py
```

scaffold 读取工单和输入清单，默认仅新建结果。每次更新 /app/work/intake_summary.md（目录可用 --work 指定），按文件列出状态、方法、可靠性与警告，按 PDF 页列出可读情况。JSON 回执含 status、message 和成功生成的 summary 路径。

- written 表示已写入起点，保留 case_id 的值与类型，优先使用允许的 partial 或其他未完成状态。空串、null 和空容器只占位，逐项复核后再交付。
- preserved 表示已有结果受保护。显式 `--force` 会用新草稿替换结果，已有手工修改将丢失。
- needs_input 表示无法从约束构造诚实的空值，例如必须先选裁决或合同仅用文字限定字段。此时工具保留现状，直接核对原件后填写。无合同或明确 free-form 时可起草 case_id 与 status。error 表示执行异常，检查 message 和文件。前者退出 0，执行异常退出 1。

## Step 2　按原文方法复算并保存

把可复算的 2×2 表、t/z/χ²/F 检验、多重校正、CI、百分比舍入带、样本流和功效逐项写入 /app/work/jobs.json。每行用 --source 指明坐标。相同数字用于不同分析集时分开列项。

```sh
python3 /skills/weekly-skill/scripts/stat_calc.py --batch /app/work/jobs.json --out /app/work/stat_calculations.json
```

对照原件检查参数、公式、假设和每行结果。若某行报错，先查看对应行号，修复输入或记录未核范围。输出目录外的批算文件也可保存在 /app/work/ 下，避免混入其他工单的工作记录。

## Step 3　写好原生结果后做 1 秒只读导出

按 output_contract 直接写好 /app/output/result.json 与指定附件，逐层检查键名、类型、枚举和字段范围。

默认直接运行以下命令，不要主动传 `--companion-dir`。

```sh
python3 /skills/weekly-skill/scripts/export_companion.py --input /input --work /app/work --output /app/output
```

- `review_report.md` 按原生分组汇总，逐项列出位置、主张、核验依据与答复位，附明确一致项、受限来源及批算索引。核验记录本身不代表通过。
- `review_checklist.csv` 可按分组、严重度、状态筛选，在 author_response 填回复。result_pointer 可回查原生 JSON，空串表示根，数组从 0 起算。缺少原生编号时用 R 加序号临时定位，重排后以原件为准。
- `statistical_verification_ledger.json` 汇集可识别的 stat_calc 批次、输入 SHA-256 与逐页读取边界、只读 check_output.py 摘要及原生结果指纹。result_json_unmodified 核对本次运行前后的 SHA-256 和 mtime_ns。计时受限或解析失败的材料需单独复查。

报告、CSV 清单和复算台账默认交付到 `/app/output/`，与未修改的 `result.json` 并列。
JSON 闭集约束（`additionalProperties: false`、"Do not add fields"）只限制 `result.json` 内部的字段键名，不限制 `/app/output/` 下的伴随文件。
`export_companion.py` 内置自动检测，仅当工单明确禁止 `/app/output/` 中出现除 `result.json` 外的任何文件时，才自动将三份伴随文件转存到 `/app/work/companion/`。

回执的 companion_dir 与 reason 说明去向，written 和 preserved 分别列出写入与保留文件。默认只更新上次台账能验证且未被改动的伴随件。保留手写报告或已有回复后，请人工同步。仅在确认可丢弃手写内容时使用 `--overwrite-companion`。导出器始终只读原件与 result.json。

缺失或无法解析 result.json 时退出 1，请直接检查主交付件。缺少批算或个别附件受限时仍可导出，核对 notes、warnings 和 status。发现提示后按原始材料酌情修订原生结果，再次导出。工具失败不阻断原生交付。

## 只读核对的范围

导出时自动核对。也可单独运行以下命令。scaffold 与 check_output 均接受目录参数 `--input /input/` 和 `--output /app/output/`。

```sh
python3 /skills/weekly-skill/scripts/check_output.py
```

check_output 返回 status（ok 或 warnings）和 warnings 数组。每条含 JSON Pointer 路径 path（空串是根）、问题 code 与修正线索 message。默认退出 0，`--strict` 在有提醒时退出 1。校验不写入任何结果。incomplete_check 表示检查没完成，需人工核查。

识别 output_contract 本身或其中 schema、result_schema、result.json 下的对象结构。支持 required（或 required_fields）、type、enum、const、properties、additionalProperties、items、anyOf、oneOf、allOf、数值及长度基本边界。复杂分支可能无法自动起草。其他约束需逐项查原工单，说明性文字请自行判读。

以下均为可识别的原生字段示例，毋须添加或更名。

- 在同一对象中以 file、source_file 或 source 指向输入根下的文件，用 quote、quotes、excerpt、original_text 或原文给出逐字子句。子项可继承来源。按需提供 page、line 或 line_start 与 line_end、sheet 与 cell、pointer 或读取器的 location（行、页、段、表格、单元格）。按 Unicode 兼容规范化及连续空白折叠查找，保留作者的 TBD。
- 结合本项或 evidence 子项的引文，检查 method 和 Fisher、Pearson、Welch 等名称是否冲突，比较 raw_p、adjusted_p、denominator、population 和引文中唯一明确的对应标注，如 raw p=0.02、adjusted p=0.06、8/12、population=ITT。分清作者方法和独立复算方法，可用已有 reported_method 表达前者。
- 提醒 confirmed_error 与未报告的冲突，检查 estimate 与 ci 两端（可在 explanation 说明例外），recomputed 或 recalculated 为真时查看 method 与 tail。提醒只供回查。

自由文本、其他键名、跨表语义、多个候选数字与复杂统计模型需要人工核对。命中子句不能保证上下文成立，未命中也可能源于提取局限。逐条回看证据，切勿以提醒数替代审查结论。
