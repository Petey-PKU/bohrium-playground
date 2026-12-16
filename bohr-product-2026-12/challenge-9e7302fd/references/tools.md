# 定位与计算工具

在 /skills/weekly-skill/ 安装整包。只需要 Python 3.9+ 标准库。先读工单，以下均为示例。按实际输入替换文件名、检验与数值。脚本 stdout 默认为 JSON。参数说明用脚本或子命令的 `--help` 查看。

## 查找可回溯的证据

```sh
python3 /skills/weekly-skill/scripts/source_reader.py inventory /input/ --format markdown
python3 /skills/weekly-skill/scripts/source_reader.py search 'confidence interval' /input/
python3 /skills/weekly-skill/scripts/source_reader.py read /input/results.xlsx
python3 /skills/weekly-skill/scripts/source_reader.py extract-all /input/ > /app/work/sources.json
```

输入根目录默认 /input/。各命令可用 `--root` 指定，read 接受其下绝对或相对文件名。inventory 返回文件数组和记录数 record_count，不展开正文。search 不区分大小写，逐条匹配 text 子串，保留所有文件、总记录数与命中数 match_count，只展开命中记录。read 返回一个文件对象，extract-all 返回全部对象。四者均可追加 `--format markdown`。

每个对象含相对路径 path、读取方式 method、可靠性 reliability、警告 warnings、错误 error。status 为 ok、带警告或不全的 partial、不支持的 unsupported、路径受限的 blocked 或不可读的 unreadable_corrupt。逐文件看状态。记录 records 含位置 location 和文本 text。页、行、表、段、格从 1 起算。

| 来源 | 怎样解释记录 |
|---|---|
| 文本 | decoded_text 表示已解码，encoding 为实际编码。回退编码需核对乱码。TXT、MD、YAML 保留物理行 line。YAML 优先安全载入，否则仅解析常用缩进块与简单标量到 data。raw_only 只供核查原文。 |
| CSV、TSV | header 与 values 按列对应，原始字符串保留前导零。is_header 标识首条。line_start 到 line_end 均包含，跨行引文需写完整范围。 |
| JSON | pointer 定位叶值，根为空串，数组从 0 起，键中 ~ 与 / 分别写 ~0、~1。value_type 区分数值与字符串，数值 value 为原始数值串。 |
| XLSX | xml_values 为 XML 中保存的值。sheets 按工作簿顺序给出 name、合并范围 merged_cells 和候选表头行 header_candidates。sheet、cell 定位稀疏单元。value 保留存储值，公式 formula 无等号，cached_value 可能过期。needs_formula_verification 提示缺缓存，不能当零。 |
| DOCX | xml_values 只覆盖正文。paragraph 为段号，table、row、column 定位表格，paragraphs 分开保存格内各段。复杂合并和浮动对象请看原件。 |
| PDF | 依次尝试 pdftotext -layout（25 秒）、fitz、pypdf、PyPDF2，有效提取标 extracted_text。标准库仅解析基础页树与未压缩或 Flate 文本流，标 stdlib_stream_unverified。按 page 和 lines 复核原页。page_status 为 text 或 no_text_or_image_only。无 OCR，字体编码、对象流和图表可能失真或缺失。 |
| 未读内容 | unknown 表示没有可信提取，查 error 与 warnings。只限制依赖该来源的判断。 |

## 从比较对象选择计算

```sh
python3 /skills/weekly-skill/scripts/stat_calc.py two-by-two 8 4 3 9 --source 'paper.pdf Table 1'
python3 /skills/weekly-skill/scripts/stat_calc.py test-stat F 3.35413 --df 2 --df2 27
python3 /skills/weekly-skill/scripts/stat_calc.py adjust 0.02144822 0.4 0.7
python3 /skills/weekly-skill/scripts/stat_calc.py ci-check 1.42 1.51 2.18 --scale log
python3 /skills/weekly-skill/scripts/stat_calc.py prop-check 617 50000 1.23 --digits 2
python3 /skills/weekly-skill/scripts/stat_calc.py flow-check --screened 123 --enrolled 100 --excluded 5 --lost 4 --analyzed 91 --groups 45 46 --design pooled --df 89
python3 /skills/weekly-skill/scripts/stat_calc.py power means --effect .5 --n 64 --target .8
python3 /skills/weekly-skill/scripts/stat_calc.py power proportions --p1 .3 --p2 .5
python3 /skills/weekly-skill/scripts/stat_calc.py power paired --effect .5 --approx t
```

单项均返回 inputs（含默认值，可用 --source 记录出处）、formula 和 assumptions。无定义、无界或未算的数值可为 null。先读假设，再选取与原文相同的量。复算记录放在工作区，结论和修订依据按工单直接写入 /app/output/result.json。

- **two-by-two** 两行各为事件数及非事件数，第一行相对第二行。fisher_less、fisher_greater 为左、右含端点尾，fisher_two_sided 按概率排序，fisher_double_min 为较小单尾加倍并截在 1。pearson_chi2 与 pearson_p 未校正，yates_chi2 与 yates_p 作连续性校正。odds_ratio 配 woolf_ci95 大样本区间和 exact_or_ci95 条件等尾区间。rd、rr 为风险差与风险比。示例 Fisher 双侧约 0.09953，未校正 Pearson 约 0.04052。
- **test-stat** z 无自由度，t 与 chi2 用 --df，F 再加 --df2 表分母自由度。lower、upper、two_sided 为下尾、上尾与双倍较小尾。χ² 和 F 总体检验通常取上尾。极小尾可能受浮点精度限制。
- **adjust** 给出同一完整家族的所有原始 p，按原序返回 bonferroni、holm、bh。前两者控制家族错误率，后者控制 FDR，须核对依赖条件。
- **ci-check** 输入原尺度点值、上下界。inside 检查包含，null_value 为参照值。midpoint_offset 和 relative_asymmetry 为所选尺度偏离中点的量与相对半宽之比。se_approx、z_approx、p_two_sided_approx 仅按对称 Wald 区间近似。点值在外不反推 z 和 p。
- **prop-check** 分子、分母和报告百分数。percent 为实际百分数，interval 给出舍入边界，compatible 含两端平局，rounding_tie 时核对舍入法。
- **flow-check** screened_not_enrolled 是筛查减入组，entry_ok 检查非负。入组后互斥排除和失访推得 analyzed_expected，flow_ok 与报告值比较。group_sum、groups_ok 检查互斥亚组。df_expected、df_ok 只按指定的配对或合并方差模型复核，未知设计不推断。
- **power** 均值效应用共同 SD 标准化，配对用差值 SD，两比例给预期概率。unit 区分每组人数与配对数。n_required 为满足目标的最小整数（至少 2），power_required_n 为此时功效，power_at_n 为给定 n 的功效。默认双侧、α=0.05、目标 0.8。t 选项仅更换临界值，备择仍按正态近似。

## 批量复算

将如下参数数组存入 /app/work/jobs.json。每行是一个完整子命令的参数列表。精度敏感输入可用字符串。

```json
[["test-stat","z",2.3,"--source","Table 3"],["adjust","0.02144822","0.4","0.7"]]
```

```sh
python3 /skills/weekly-skill/scripts/stat_calc.py --batch /app/work/jobs.json --out /app/work/stat_calculations.json
```

`batch` 与 `--batch` 等效，文件名用 `-` 可读标准输入。结果数组按输入顺序返回，--out 另存一份。坏行有 row（从 1 起）与 error，其他行继续计算。正常退出 0，有错误退出 1。
