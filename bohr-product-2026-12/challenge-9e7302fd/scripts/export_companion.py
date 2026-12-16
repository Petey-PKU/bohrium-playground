#!/usr/bin/env python3
"""Author-facing views of a native review. No schema or verdict is imposed."""
import re
import sys
from collections import Counter, defaultdict

sys.dont_write_bytecode = True
from companion_common import md, run, source_section, table, text


HEADERS = ["item_id", "group_or_bucket", "severity", "kind", "location", "claim_or_topic",
           "verification_basis", "recommended_action", "status", "author_response", "result_pointer"]


def norm(key):
    return re.sub(r"[-_\s]", "", key.casefold())


# Aliases affect presentation only. Preserve unrecognised labels and values,
# including false/zero, and retain the exact JSON Pointer for every row.
ALIASES = {
    "case": "case_id 工单编号 工单号 案例编号",
    "id": "id item_id issue_id finding_id check_id comment_id 编号 序号 条目编号 问题编号",
    "group": "group_or_bucket bucket group 分组 组别",
    "severity": "severity priority level 严重性 严重程度 严重度 等级 优先级",
    "kind": "kind type category classification issue_type finding_type 类型 性质 类别 分类 问题性质",
    "status": "status state phase verdict judgment judgement conclusion 状态 结论 判定 核验状态 核验结论 判断",
    "where": ("location locations locator coordinate coordinates source source_file source_path file filename page pages "
              "line line_start line_end section table figure sheet cell pointer 位置 坐标 出处 来源 原文位置 "
              "文件 页码 页 行号 章节 表格 图表 单元格"),
    "claim": ("claim_or_topic claim topic title issue finding question comment observation description "
              "summary note message 主张 陈述 主题 标题 事项 问题 意见 意见内容 核验项 核验内容 原文主张 摘要 描述"),
    "reported": ("reported reported_value original original_value quote quotes excerpt original_text original_quote "
                 "原值 原文 引文 报告值 原始值 原文值 原报告值"),
    "basis": ("verification_basis basis evidence references citation citations support rationale reason explanation "
              "method formula assumptions calculation 证据 核验依据 依据 佐证 理由 解释 方法 计算过程"),
    "computed": ("recalculated recomputed recalculation recomputation recomputed_value recalculated_value "
                 "calculated_value 复核值 复算 复算值 重算 复算结果 计算值"),
    "effect": "impact consequence implications 影响 后果 影响范围",
    "action": ("recommended_action action request recommendation revision suggested_revision fix "
               "建议 修改 建议修改 修改意见 修订 修订建议 修改建议 建议措施 最小修订 要求"),
    "limit": ("scope boundary boundaries caveat caveats limit limits limitation limitations uncertainty "
              "范围 核验范围 受限来源 局限 局限性 限制 边界 复核边界 不确定性"),
}
ROLE = {norm(word): role for role, words in ALIASES.items() for word in words.split()}
CONSISTENT = {norm(x) for x in ("consistent", "verified_consistent", "一致", "已核实一致", "核验一致", "相符")}


def pointer(path):
    return "".join("/" + str(k).replace("~", "~0").replace("/", "~1") for k in path)


def entries(value, overview, limits, path=()):
    """Split arbitrary arrays and keyed records, keeping evidence with its claim."""
    if isinstance(value, (dict, list)) and not value:
        overview.append((pointer(path) or "根对象", value))
        return
    if isinstance(value, list):
        for i, item in enumerate(value):
            yield from entries(item, overview, limits, path + (i,))
        return
    if not isinstance(value, dict):
        yield path, {"": value}
        return

    # Keep the arrays of measurements or supporting details on an item intact.
    # Outside a record, arbitrary arrays and dictionary names are group names.
    simple = {norm(k) for k, v in value.items() if not isinstance(v, (dict, list))}
    is_item = any(ROLE.get(k) in ("claim", "reported", "computed", "basis", "action")
                  and k not in ("summary", "摘要") for k in simple)
    fields, children = {}, {}
    for key, val in value.items():
        role = ROLE.get(norm(key))
        child_group = isinstance(val, list) and any(
            isinstance(v, dict) and any(ROLE.get(norm(k)) in ("claim", "action", "reported", "computed")
                                       for k in v) for v in val)
        if (isinstance(val, (dict, list)) and role in (None, "claim", "status")
                and (not is_item or child_group)):
            children[key] = val
        else:
            fields[key] = val

    # Context on an envelope should not turn into an extra review finding.
    envelope = not is_item and (bool(children) or not any(
        ROLE.get(norm(k)) in ("claim", "reported", "computed", "basis", "action", "kind") for k in fields))
    for key in list(fields):
        role = ROLE.get(norm(key))
        if role == "limit" and envelope:
            limits.append((pointer(path + (key,)), fields.pop(key)))
        elif role == "case" or (children and not is_item and (role in ("status", "group", "id") or
                                              norm(key) in ("summary", "overview", "概览", "摘要", "总评"))):
            overview.append((pointer(path + (key,)), fields.pop(key)))
        elif not path and role == "status":
            overview.append((pointer((key,)), fields[key]))
            if envelope:
                fields.pop(key)

    # A map of independent free-form values has no known field roles. Use
    # its keys as topics, except inside lists where each element is a row.
    if fields:
        if (not path or isinstance(path[-1], str)) and not any(norm(k) in ROLE for k in fields):
            for key, val in fields.items():
                yield path + (key,), {"": val}
        else:
            yield path, fields
    for key, val in children.items():
        yield from entries(val, overview, limits, path + (key,))


def evidence_locations(value):
    if isinstance(value, dict):
        for name, val in value.items():
            if ROLE.get(norm(name)) == "where":
                yield name, val
            else:
                yield from evidence_locations(val)
    elif isinstance(value, list):
        for item in value:
            yield from evidence_locations(item)


def present(path, fields, index):
    parts = defaultdict(list)
    for key, value in fields.items():
        role = ROLE.get(norm(key), "other") if key else "claim"
        parts[role].append((key, value))
        if role == "basis":
            parts["where"].extend(evidence_locations(value))

    def show(role):
        pairs = parts[role]
        if len(pairs) == 1 and role not in ("other", "reported", "computed", "basis", "limit"):
            key, val = pairs[0]
            if role != "where" or norm(key) in ("location", "位置", "坐标"):
                return text(val)
        return " · ".join(key + "=" + text(val) for key, val in pairs)

    native = pointer(path)
    group = show("group") or "/".join(k for k in path if isinstance(k, str)) or "根"
    item_id = show("id") or "R" + str(index)
    kind, status = show("kind"), show("status")
    # Do not infer a positive result from the mere presence of a check.
    matched = (norm(status) in CONSISTENT and norm(kind) not in {
        "confirmederror", "unreportedgap", "reportingnormgap", "needshumanverification", "错误", "待核实"
    }) or (norm(status) in {"", "checked", "complete", "completed", "已核实", "已核验"} and
           norm(kind or group) in CONSISTENT)
    claim, reported, other = show("claim"), show("reported"), show("other")
    topic = claim or reported or other
    evidence = [
        ("核验依据", show("basis")), ("复算", show("computed")),
        ("影响", show("effect")), ("范围与局限", show("limit")),
        ("其他原生字段", other if claim or reported else ""),
    ]
    basis = " · ".join(filter(None, [reported] + [v for _, v in evidence]))
    severity, location, action = show("severity"), show("where"), show("action")
    row = [item_id, group, severity, kind, location, topic, basis, action, status, "", native]
    short = len(topic) <= 60 and "\n" not in topic and "\r" not in topic
    block = ["### " + md(item_id) + "　" + md(topic if short and topic else group), "",
             "- **原生位置**　" + md(native or "根对象") + "　·　" + md(group)]
    if not short:
        block.append("- **原生条目**　" + md(topic))
    for label, value in [("严重度", severity), ("性质", kind), ("状态", status), ("位置", location),
                         ("原文与原值", reported if claim else ""), *evidence, ("建议动作", action)]:
        if value:
            block.append("- **" + label + "**　" + md(value))
    if not matched:
        block.append("- **作者回复与修改位置**　________________")
    return row, "\n".join(block), matched


def calculation_index(ledger):
    lines = ["## 复算与核对索引"]
    rows = []
    for record in ledger["calculations"]:
        data = record["data"]
        batch = data if isinstance(data, list) else [data]
        for i, item in enumerate(batch, 1):
            if not isinstance(item, dict):
                rows.append([record["path"], i, "", "", text(item)])
                continue
            inputs = item.get("inputs")
            args = inputs if isinstance(inputs, dict) else {}
            output = " · ".join(f"{key}={text(val)}" for key, val in item.items()
                                if key not in ("inputs", "formula", "assumptions"))
            rows.append([record["path"], i, args.get("command", ""), args.get("source", ""), output])
    if rows:
        lines.extend(["批次内行号从 1 起。请按来源、分析集、检验与尾向匹配条目，完整输入、公式和假设见台账原记录。",
                      table(["工作区文件", "行", "计算", "出处", "原始输出或错误"], rows)])
    else:
        lines.append("未收录批算行。请按原生条目中的依据复核。")
    return "\n\n".join(lines)


def render(result, case, ledger):
    overview, rows, notes, matches, limits = [], [], [], [], []
    if isinstance(case, dict) and "case_id" in case:
        overview.append(("工单 case_id", case["case_id"]))
    for path, fields in entries(result, overview, limits):
        row, block, matched = present(path, fields, len(rows) + 1)
        rows.append(row)
        if matched:
            matches.append(block)
        else:
            notes.append(block)
    counts = Counter((row[1], row[2], row[3], row[8]) for row in rows)
    lines = ["# 研究方法与统计审稿报告", "## 概览"]
    if overview:
        lines.append(table(["工单字段或结果路径", "原值"], overview))
    else:
        lines.append("未提取到独立的工单编号或概览字段。")
    lines.extend(["## 问题与核验汇总",
                  "按原生分组统计条目。空白表示无对应提取值。缺少编号时用 R 加序号供回复定位，核验项不自动计为通过。"])
    if counts:
        lines.append(table(["分组", "严重度", "性质", "状态", "条目数"],
                           [list(key) + [n] for key, n in counts.items()]))
    else:
        lines.append("未提取到可分列条目。")
    lines.extend(["## 逐条答复意见与核验明细", *(notes or ["无单列意见。"]),
                  "## 已核实一致项", *(matches or ["未单列明确标记一致的条目。"])])
    if limits:
        lines.extend(["## 审查范围与受限来源", table(["原生位置", "范围与局限"], limits)])
    lines.extend([source_section(ledger), calculation_index(ledger)])
    return "\n\n".join(lines) + "\n", HEADERS, rows


if __name__ == "__main__":
    raise SystemExit(run("M", render))
