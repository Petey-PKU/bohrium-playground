# 数据约定与复算口径

## 输入与坐标

`case.json` 提供 `case_id`、`output_contract`、`plans` 或 `candidate_plans`、硬约束和可选 `file_roles`。原生合同支持 JSON Schema 的 required、type 含 null 联合、enum、const、properties、items、minItems、maxItems、minLength 和 additionalProperties 递归子集，也接受字段名列表、required_fields 和 name/field 描述列表。组合型规则、跨字段关系、外部引用需单独检查。特殊字段由评审人提交。result 的 decisions 默认对应版本列表，verdict_summary 对应总裁决或摘要对象。重复 plan_id 时以文件、原始位置、版本和顺序拼成 version_key。优先采用 version_order，否则按版本标签的最后一组数字排序，点分版本逐段比较。无数字时用读取序号，同序号以后读入的版本为新。默认 latest_nonblocked，取无硬阻塞的 feasible 和 conditionally_feasible 原版中最新者。工单可在 recommendation_policy 指定 feasible_before_conditional，或在 task.md 明确写出此规则，才按可行等级优先、同级取最新。无合格原版时推荐为空，修订不会改写原裁决。

建议明确声明 `"file_roles":{"fees.csv":"organizer","proposal.md":"candidate","paper.pdf":"reference"}`。可另用 plan_files、contract_files、reference_files。未声明时按路径线索识别，未知材料只作参考，必须核对简报。case 与 task 是工单，内嵌计划为自报。先读工单后读外部合同，冲突保留先读值并要求核实。论文示例中可识别的冲突列入 conflicts。conflict_evidence 分列 kept 和 ignored，各附来源、坐标、原始引文及取值。只有非约束性示例标为 paper_reference_only。未结构化文献只供人工定位。task 支持明确的键值行与简单预算、天数限制，复杂语义需人工核实。

JSON 为 RFC 6901 指针，CSV/TSV 是含表头的首物理行 row:N，Markdown/纯文本是 line:N。PDF 使用可选系统 Poppler pdftotext -layout，坐标 page:P:line:N 指提取页内行，图像需视觉检查。不含 OCR。DOCX 读取正文段落，XLSX 读取工作表 XML 行与已存单元格值，不重算公式。YAML 可用 PyYAML safe_load，缺包时仅嵌套映射与行内 JSON，按解析键路径定位。未解析的材料须说明缺口。evidence 引用整行或原始值。精确相等证明位置和值，仍需人工判定是否支持该主张。

## 计算

- pricing 是名称到单价，或资源上列 unit_price、hourly_rate。cost_items 用 name、qty，同币种同计费单位。仅按合同逐项乘加；缺价保留已知小计，不给完整总价。资源按 equipment、materials、resources 分开查。status 为 available、procurement_needed、outsourceable 或 unavailable。采购期在相应步骤生效。
- steps 无依赖时按顺序，有 depends_on 时全表按 DAG。单步相加 duration、wait、setup、cooldown，各接受 _hours、_days、_minutes。支持仅等待步骤。start_day/end_day 以连续日差计。设备以 equipment_hours 或主动时长计，和按小时计费量取较大者。bookings 是申请窗口，existing_bookings 是占用，booking_windows 限定可用区间。时间半开，带偏移转 UTC。只算已给窗口的并集，不从空闲日历推断获批。交集仅在 max(起点) 小于 min(终点) 时计阻塞。单个设备步骤对应唯一时段时，calendar 从预约起点减去上游关键路径耗时，再从预约终点顺推离机等待和下游依赖。显式 equipment_hours 等于主动时长时，准备与冷却可在占机前后进行，否则默认计入占机。超时另标 overrun_hours。未给时区的时间保持本地表示。多窗口或映射不明时核查 calendar_limits。各设备边界独立推算，不能证明跨设备或人员排程可执行。
- samples 乘 groups、conditions、replicates、timepoints、per_sample_amount，省略的乘数视为 1。sample_supply 指 available 与 unit。按体积损耗余量 margin 乘 (1+attrition_rate)，计数向上取整。n_per_group 默认 retention，用 ceil(n/(1-loss)) 逐组扩招，工单 attrition_method 优先。比例用 [0,1) 小数。功效仅限两独立等组双侧正态近似，每组 ceil(2(z(1−α/2)+z(power))²/d²)，不含聚类、序贯、多重比较和小样本修正。分位数为浮点近似。其余使用 64 位有效数字 Decimal，非终止除法受精度限制。
- parameter_domains 各项用 unit、allowed_values 或 min/max。按区分大小写的换算表检查归一化后的值。未列入表的单位仅允许原样相等。不同单位不猜映射。未出现又必须检查的参数列入 required_parameters。
- 单独审批记录放 approvals，可按 plan_id 索引。关键词只作分流。由专业人员确认审批适用性、版号与有效期。报告风险处置须含触发条件、停止与恢复节点、责任人。
- 反事实只枚举参数明示值和工单允许修改的离散路径。`"revision_domains":{"samples.replicates":[4,6]}` 或 resource_options 表示独立选择，`"revision_options":[{"changes":{"cost_items.0.qty":4,"steps.0.duration_hours":4}}]` 表示联动选项。参数可用 bind 数组指定同步更新的数值路径。未经声明的工程耦合须人工补查。自动更新已声明的总价并计入编辑数。最多测试 4096 个原始组合，含原版。counterfactual 按修改后的状态去重，整体参数替换统一到合同单位，等价换算不计改动。passing_states_count 表示无硬阻塞的状态数。核验最小修订还须穷举且无未解计算项，先最少改动路径，再最低成本。并列时保留全部同优解，按修改记录字典序取代表。截断仅报候选，未解则按剩余项数、路径数和成本展示最接近的方案。试验编号在各版本内有效。修订后另行复核科学性和审批范围。

## 批算

`calculate --batch @jobs.json` 读取数组。转换用 from、to、value，domain 用 value、unit、domain，power 用 alpha、power、effect_size。cost 可给 items 各含 name、qty、unit_price，另给 cap。schedule、samples、revision 使用 plan 与规范化 contracts，与账本同形。

```json
[{"op":"power","alpha":0.05,"power":0.8,"effect_size":0.5},
 {"op":"schedule","plan":{"steps":[{"duration_hours":2},{"wait_hours":1}]},"contracts":{"deadline_hours":4}},
 {"op":"samples","plan":{"samples":{"groups":2,"n_per_group":12,"attrition_rate":0.2}},"contracts":{"sample_supply":{"available":28}}}]
```
