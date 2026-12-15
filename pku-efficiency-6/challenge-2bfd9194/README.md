# 科研资料交接 · Research Library Steward v6.0

将只读科研资料库整理成可移交的真实文件、副本索引、元数据和审计记录。输入包括 case.json、task.md 与实际材料。可追溯每个来源的处置、哈希、权限、版本和异常。仅处理当前授权的本地文件，不能恢复缺失且没有可验证副本的数据。

## 开始使用

保留脚本的相对位置。POSIX 系统需要 Python 3.9 或更高版本。离线基础流程只用标准库。完整操作见 [SKILL.md](SKILL.md)。从包目录运行[最小示例](examples/minimal_example.md)或提供三个独立目录。

```sh
python3 -B scripts/run.py --input /input --work /app/work --output /app/output
python3 -B scripts/run.py --input /input --work /app/work --output /app/output --patch /app/work/patch.json
```

第一条命令可单独使用。确认控制文件中的授权和交付要求后再运行。工作目录应保密，交付目录只允许预定接收人访问。保持单写入者。将技能目录、工作目录和输出放在输入之外。控制文件或材料变化时保留旧交付并另建工作和交付目录。

## 固定落点的自定义清单

已有 operations 和按源逐项的 inventory 契约时，首次运行即按指定路径操作。业务列通过 [短编号补丁](SKILL.md) 加入清单。人工确认关联、局部更正的范围和实际采用的来源。检索对象数组的 src 可用短编号，脚本核对落点、权限与主件，保留原生数值类型。摘要、落点、动作直接取自实测与已核验操作。未经核对的业务字段可能使首次审计失败，沿用相同目录补全。

## 自定义目录与归档索引

命名规则含业务变量时，先运行盘点，按 [列映射补丁](SKILL.md) 填写短编号。布局替换只接受单个文本或整数分量，禁止越界，重名时校验修订后缀。主件与复用件须实测哈希相同并共享一个落点。交付的 `library_index.json` 含 `by_value` 检索表，键为业务字段值，值为已入库主件源路径数组。主件身份、分类与直接前版需要人工依据原件和公告决定，脚本检查路径、字节、授权和版本环，不能验证任意自然语言结论。禁止访问和预期哈希不符的内容不建立公开索引。

## 使用结果

| 位置 | 如何复核 |
|---|---|
| `result.json`、`handover_report.md` | 核对原生字段和实际文件。报告保留路径、差异、来源、未完成事项和恢复步骤。 |
| `library_manifest.json`、`metadata_catalog.csv` | 按输入路径和内容哈希关联六维记录，区分原始字段、人工复核与未知值。 |
| `version_lineage.json`、`exceptions_and_recovery.json` | 比较历史、现行和待裁决关系。单独复核有争议的证据。 |
| `operations_log.json`、`operations-log.json` | 同一份操作事实的两种兼容文件名。按状态、请求路径、实际路径和双哈希复核。 |
| `search_results.json`、`library_index.json`、`search_library.py` | 在交付目录运行 `python3 -B search_library.py --query "检索词"`，抽查匹配副本及证据。索引最多每份 1000 单元、每单元 1800 字符、全库 120 万字符。 |
| `audit_report.json`、`SHA256SUMS.txt`、`replay_verify.py` | 运行 `python3 -B replay_verify.py --input-dir /input`。不提供输入时只核对交付。更改文件后应重新复核。 |

默认目录位于 `library/` 内，按有证据的现行、历史、公告、待审、普通材料和别名分层，保留源子路径。损坏文件归入 `quarantine/`。控制文件指定的安全目标优先。目标不同内容重名时追加哈希前八位，已有同字节与同权限副本可复用。旧交付中另存的副本不会被删除。

## 风险与维护

程序识别常见中英文路径与结构化指令。复杂语句、主语省略、同名文件和多项相反授权需要人工复核。路径含空格时用反引号完整标出。不要以匹配关键词代替权限判断或科学推理。对敏感内容、未知格式、扫描件和压缩包保留复核步骤。PDF 文字、OCR 和预览可用主机上的 Poppler、PyMuPDF、pypdf、PyPDF2、Tesseract、LibreOffice 或 librsvg，缺少工具时标明差距。详见[字段和方法](references/6dim_audit_and_version_rules.md)。

`python3 -B eval_kit/evaluate.py` 在独立临时目录运行离线单测。维护时重点回归中文路径、纯文本禁令、错误证据坐标、操作阻塞、别名方向和交付篡改。高级用户可参考[操作表](references/exception_and_recovery_playbook.md)和[模板](templates/ops_plan_template.json)。单独调用 `lib_ops.py apply-plan` 会整批预检，适用于已审阅的计划。常规交付使用能隔离单条错误的 `run.py`，避免在同一目录混用两个入口。
