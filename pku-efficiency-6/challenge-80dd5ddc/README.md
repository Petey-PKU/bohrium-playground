# 科研知识库问答 · v6

按[两次调用指南](SKILL.md)建立可复查的局部知识库。输入为两个控制文件与实际资料，原件只读。适合多版本、分散表格、跨文件参数比较、缺证问答及有明确来源和目标的修复。不能替代人工裁决、对外发布审批或复杂图表解读。

## 快速验证

在本目录运行[完整示例](examples/minimal_example.md)。离线自测使用 `python3 -B -S eval_kit/evaluate.py`，测试在临时目录建立合成材料并检查真实输出。POSIX 系统 Python 3.9+ 无必装第三方包。保留 scripts 同级文件。镜像只用于问答时，可仅交接输出中的 search_kb.py 和 kb_index.json 到空目录。所有文件仅供获准查看库内容的接收者使用。索引包含获准的原文。

```sh
python3 -B -S search_kb.py search --query 'exposure' --version historical
python3 -B -S search_kb.py read --doc old.md --locator L2
python3 -B -S search_kb.py cite --chunk D02:L2
```

导出的程序只读，默认查同目录索引。检索结果支持 --path、--ext、--top-k 和 --version canonical/historical/all。对修复路径查索引可重现当时的指向。核对当前磁盘上的指针、原件、权限与哈希须在完整输出目录运行 `python3 -B -S replay_verify.py --input-dir INPUT`。完整性回放不检验语义。

## 复查流程

1. 用清单和原工单逐个核对输入、权限、重复、文档类型、来源、提取覆盖和版本。检索采用中英文词项与汉字双字组合，按 BM25 排序并对同一来源的后续命中分轮展示。文件名及别名用于定位。正文与表头提供内容信号。日期、文件名和数值差异不能确立版本效力。
2. 首次检索按题记录实际命中、筛选条件、问题摘要哈希、片段 ID 和受阻文件，完整结果在 search_results.json。查看命中单元和邻近原文后填写判断。证据 ID 仅对本批输入有效。比较时把对象、版本、参数、值和单位写进同一个子论断，引用其原始坐标。相同哈希的副本不能充当独立佐证。人工裁决参见[六维字典](references/6dim_audit_and_version_rules.md)。
3. 工单声明的恢复和别名按来源哈希验证并回读。operations_log.json 是操作记录来源。未指定名称时同时导出同内容的 operations-log.json。按工单分发，留存验证所用目录。CSV、Office 或其他特殊交付需核实原工单是否另有要求。
4. 原生结果使用原 case_id。对于自定义闭集，必要时在证据映射里检查每个指针。真实状态和限制同时写入报告。控制、权限或输入改变时用全新工作区和输出目录。手工改过的结果遇到冲突，查看 work/proposed 并自行比较。检查引用后运行 `python3 -B scripts/verify_qa.py --input INPUT --work WORK --output OUTPUT` 再回放。操作与坐标详见[扩展接口](references/citation_and_abstention_spec.md)。

## 适用边界

引用核对覆盖哈希、角色、定位、逐字片段和常见数值错绑。规则无法证明自然语言蕴含，OCR、跨语种召回、单位换算、方向性和否定还需复查。无字扫描件需授权 OCR 或清晰原件。默认不访问网络和外部知识库。保密按文件级、权限和可识别控制规则隔离，敏感混合表可能整体排除。对不明范围、文件名本身敏感、字段级脱敏、复杂条件、无法识别的结构，先明确边界。按需启用环境已有的 PDF 工具、Tesseract 与 LibreOffice。没有工具时记录限制，勿把失败描述成完成。

## 数值和原文行号

契约在答案数组内声明 value、answer、status 以及 path、line、quote 引用时，按首屏示例输入数字或 null、文字解释与证据 ID。短 ID 和完整 ID 对应同一物理行。支持题号原有类型和常见状态枚举。若需声明 sources 中的 path、sha256、duplicate_of，逐一列全部材料，副本指向主件，按空字符串或可空类型表示无副本关系。通过 primary、prefer 调整主件后，核对引用 ID 并沿用同一工作目录复核。核验检查原文全行、整数行号、各题覆盖及 evidence_map.json 指针。数字计算和规则解释需人工复算。

## 逐行 JSONL 模式

当工单明确要求逐行原文索引和 JSONL 文件时，对有物理行坐标的授权文本按 SHA-256 选主件。行号从 1 起，空行参与计数但不写入索引。输出字段为 src、line、text。对要求以题号为键且含 state、answer、citations、note 的简写对象契约，补丁 answer 可保留任意 JSON 对象。短 ID 来自当次首屏。每条引用输出 src、整数 line 和整行 quote。别名不能代替主件。首轮待核状态只表示已建库，逐题审定后再检查 pending。核验按原工单重算索引和路径、行号与全行原文，不替代语义复核。

独立查询可用 `python3 -B search_kb.py search --index PATH.jsonl --query '关键词'`。读取范围、重复件归属和版本判定请查 sources。表格跨行记录按物理行拆开，非文本或无稳定行号的格式不虚构坐标。另有不兼容键名、列顺序或判定要求时，核对原工单并单独处理。
