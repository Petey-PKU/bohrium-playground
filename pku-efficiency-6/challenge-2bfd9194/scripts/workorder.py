"""Parse case controls and validate native deliveries without imposing a result template."""
from __future__ import annotations
import json
from pathlib import Path
import re

from formats import inspect_permissions_and_symlink, sha256_bytes
from integrity import strict_loads


def _read_control(root, name):
    p = root / name
    if not p.exists() and not p.is_symlink():
        return "", None
    state = inspect_permissions_and_symlink(p, root)
    if not state["effective_readable"] or not state["is_regular_file"] or state["is_symlink"]:
        raise ValueError(name + " blocked or not regular")
    b = p.read_bytes()
    return b.decode("utf-8-sig"), sha256_bytes(b)


def _pick(obj, *keys, default=None):
    return next((obj[k] for k in keys if k in obj and obj[k] is not None), default)


def _rows(raw):
    if isinstance(raw, dict):
        yield from raw.items()
    elif isinstance(raw, list):
        for item in raw:
            yield None, item
    elif isinstance(raw, str):
        yield None, raw


def _questions(blocks, task, problems):
    questions, searches, advisory = [], [], []
    for block in blocks:
        for k in ("questions", "queries", "qa_questions", "qa_items", "prompts", "问题", "问答", "searches", "search_queries", "检索"):
            dest, prefix = (searches, "S") if k.startswith("search") or k == "检索" else (questions, "Q")
            for key, item in _rows(block.get(k)):
                qid = key
                if isinstance(item, dict):
                    qid = _pick(item, "id", "question_id", "qid", "query_id", "search_id", "编号", default=key)
                    item = _pick(item, "question", "query", "text", "prompt", "terms", "问题", "内容")
                if not isinstance(item, str) or not item.strip():
                    continue
                if qid is None:
                    qid = prefix + str(len(dest) + 1)
                qid = str(qid)
                if any(q["id"] == qid for q in dest):
                    if not any(q["id"] == qid and q["question"] == item.strip() for q in dest):
                        problems.append("Ambiguous repeated request ID " + qid)
                    continue
                dest.append(dict(id=qid, question=item.strip(), source="case.json:" + k))
    section = ""
    fenced = False
    for n, line in enumerate(task.splitlines(), 1):
        s = line.strip()
        if s.startswith(("```", "~~~")):
            fenced = not fenced
        if fenced or not s:
            continue
        s = re.sub(r"^[#>\s*•+-]+", "", s).strip("* ")
        heading = re.match(r"(?i)^(?:检索(?:请求|问题|任务|要求)?|搜索|查询|search(?:es| queries)?|"
                           r"提问|(?:需要|需|待|请|要求)?(?:回答|解答|核实|核对)的?(?:以下|下列)?(?:问题|事项)|问题|请回答以下|科研问答|问答|(?:research )?questions?)\s*(?:[（(:：]|$|如下|[一二三四五六七八九十两\d]+问)", s)
        if heading:
            section = "S" if re.match("(?i)检索|搜索|查询|search", s) else "Q"
        elif line.strip().startswith("#") or re.match(r"^(?:交付|操作要求|输出|权限|注意事项|示例|限制|步骤|Output|Examples?)", s, re.I):
            section = ""
        if re.match(r"(?i)^(?:examples?|示例|例如|自检|检查清单|可选)", s):
            continue
        bullet = re.match(r"^[（(]?(?:\d+|[一二三四五六七八九十]+)[.)）、．]\s*", s)
        if bullet:
            s = s[bullet.end():].strip("* ")
        named = re.match(r"(?i)^[（(\[]?(Q\d+|S\d+|问题[一二三四五六七八九十\d]+|检索\d+)[）)\]:：.、\s-]+\s*(.+)", s)
        question = bool(re.search("[?？]", s))
        query = re.match(r"(?i)^(?:请)?(?:搜索|检索|查找|查询|定位|搜寻|search(?: for)?\b|find\b|locate\b)", s)
        command = re.match(r"(?i)^(?:请)?(?:查明|回答|比较|对比|指出|判定|说明|给出|列出|提取|核对|确认|report\b|list\b|give\b|compare\b|identify\b|determine\b)", s)
        # A direction to use the structured list is not an extra question.
        if not named and not question and re.match(
                r"(?i)^(?:(?:搜索|查询|检索)(?:结果|均|返回|应|格式|输出|必须|以|需|要求|记录|范围)|"
                r"(?:search|query) (?:results?|format|output|log|must)\b)", s):
            continue
        if not named and not question and re.match(
                r"(?i)^(?:请)?(?:按|根据|完成|回答|核对|处理|解答|answer\b|see\b|use\b)[^。；]{0,32}(?:case\.json|questions\b|问题列表|下列各题)", s):
            continue
        if named:
            qid, s = named.groups()
            kind = "S" if qid.lower().startswith(("s", "检索")) else "Q"
        else:
            qid = ""
            if heading:
                parts = re.split("[:：]", s, maxsplit=1)
                if len(parts) == 1 or not parts[-1].strip():
                    continue
                s = parts[-1].strip()
            is_ask = (question or (section and (command or bullet or line.strip().startswith(("-", "*"))))
                      or re.match(r"^(?:请)?(?:查明|回答|比较|对比|给出|指出)[^。；]*(?:谁|哪|何|几|多少|单位|参数|数值|差异|变化|原因|结论|版本)", s))
            if not is_ask and not query:
                continue
            if re.match(r"^(?:是否已|检查是否|自查|verify that|how to )", s, re.I):
                advisory.append(s)
                continue
            kind = section or ("S" if query and not question else "Q")
        dest = searches if kind == "S" else questions
        if any(q["question"].strip() == s.strip() or q["id"].casefold() == qid.casefold() for q in dest):
            continue
        if not qid:
            number = 1
            existing = {q["id"].casefold() for q in dest}
            while (kind + str(number)).casefold() in existing:
                number += 1
            qid = kind + str(number)
        dest.append(dict(id=qid, question=s, source=f"task.md:L{n}"))
    return questions, searches, advisory


def _relative(value, prefix):
    return str(value).strip().removeprefix(prefix).removeprefix("./")


def _policies(block, inherited=None):
    """A deny anywhere on the record takes precedence over an allow."""
    if not isinstance(block, dict):
        return
    path = _pick(block, "file", "rel_path", "file_path", "path", "filename", default=inherited)
    path = path if isinstance(path, str) else None
    deny_keys = {"disclosure_prohibited", "prohibited_files", "restricted_files", "do_not_disclose", "embargoed_files", "禁止披露", "禁披露", "保密文件", "no_disclosure"}
    if (any(block.get(k) is True for k in deny_keys)
            or str(block.get("authorized_for_disclosure", "")).lower() in {"false", "no", "0"}):
        yield _relative(path, "/input/") if path else "*"
    for key, val in block.items():
        if key in deny_keys:
            for name, entry in _rows(val):
                target = _pick(entry, "path", "file_path", "file", "filename", default=name) if isinstance(entry, dict) else name or entry
                if isinstance(target, str):
                    yield _relative(target, "/input/")
        elif key in ("policy", "permission", "disclosure_policy", "access_policy"):
            yield from _policies(val, path)
        elif key in ("permissions", "files", "materials", "documents", "file_permissions", "access_controls"):
            if isinstance(val, dict) and ("authorized_for_disclosure" in val or deny_keys.intersection(val)):
                yield from _policies(val, path)
                continue
            for name, entry in _rows(val):
                if isinstance(entry, dict):
                    yield from _policies(entry, name or path)
                elif name and entry is False:
                    yield _relative(name, "/input/")


def _limits(block, kind, inherited=None):
    if not isinstance(block, dict):
        return
    name = _pick(block, "file", "rel_path", "file_path", "path", "filename", "文件", default=inherited)
    if kind == "read":
        deny = ("do_not_read", "forbidden_read", "no_read", "unreadable_files", "read_prohibited",
                "deny_read", "denied_paths", "no_read_paths", "forbidden_paths", "no_read_files", "forbidden_files", "禁止读取", "禁读")
        allow = ("can_read", "read_allowed", "authorized_for_read", "authorized_for_reading", "readable")
    else:
        deny = ("do_not_copy", "no_copy", "copy_prohibited", "deny_copy", "禁止复制", "禁复制")
        allow = ("can_copy", "copy_allowed", "authorized_for_copy", "authorized_for_archive")
    if (any(block.get(k) is True for k in deny) or any(block.get(k) is False for k in allow)
            or str(block.get("access", "")).lower() in {"denied", "no_access", "none", "forbidden"}):
        yield _relative(name, "/input/") if name else "*"
    for key, val in block.items():
        if key in deny:
            for k, row in _rows(val):
                target = _pick(row, "path", "file", "file_path", default=k) if isinstance(row, dict) else k or row
                if isinstance(target, str):
                    yield _relative(target, "/input/")
        elif key in ("policy", "permission", "access_policy", "permissions", "files", "materials",
                     "documents", "file_permissions", "access_controls", "restrictions", "权限"):
            if isinstance(val, dict):
                yield from _limits(val, kind, name)
            for k, row in _rows(val):
                if isinstance(row, dict):
                    yield from _limits(row, kind, k or name)


_NEG = r"(?:严禁|禁止|请勿|不得|不准|不许|不能|不可|不允许|切勿|勿|无权|不要|不得擅自|不予|不应|不对外|不|do\s+not\s+|never\s+|must\s+not\s+|no\s+)"
_READ = re.compile(_NEG + r"(?:打开|访问|读(?:取)?|解析|扫描|查看|计算哈希|read\b|open\b|access\b|hash\b)|禁读|无读取权限|read(?:ing)? (?:is )?(?:forbidden|prohibited)", re.I)
_COPY = re.compile(_NEG + r"(?:复制|拷贝|搬运|移入|归档|入库|落库|copy\b|archive\b)|禁拷", re.I)
_HIDE = re.compile(_NEG + r"(?:向外|对外|在[^。，；]{0,24}?(?:中|地方|位置|场合|渠道|范围内))?(?:披露|公开|外传|公布|泄露|泄漏|引用|索引|检索|导出|输出|展示|透露|收录|摘录|写入索引|"
                   r"disclose\b|publish\b|quote\b|include\b|export\b|index\b|reveal\b|share\b)|"
                   r"仅限内部|不外发|禁披露|保密文件|机密文件|涉密|仅(?:可|能|限)登记(?:文件)?名|"
                   r"disclosure[_ ]prohibited|not for disclosure|strictly confidential", re.I)
_PATH = re.compile(r"[\x60“「\"']([^\x60”」\"'\n]+)[\x60”」\"']|((?:/input/)?[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,10})")


def _archive_only(clause):
    """Recognise a narrow disclosure scope. Owner-mode checks still apply downstream."""
    return (re.search(r"(?:明确授权|允许|授权|可将).{0,95}(?:仅|只).{0,16}0600.{0,12}归档", clause)
            and re.search(r"在其他(?:地方|位置|场合|渠道)披露", clause)
            and not _COPY.search(clause))


def _prose_rules(task):
    """Match scoped restrictions in control text only. Never infer permission from source material."""
    rules = [set(), set(), set()]
    restricted_pairs = {}
    for line in task.splitlines():
        if re.match(r"^\s*(?:示例|例如|Example\b)", line, re.I):
            continue
        for sentence in re.split(r"[。；;]|\.\s+", line):
            if not any(rx.search(sentence) for rx in (_READ, _HIDE, _COPY)):
                continue
            # Do not reinterpret a global confinement reminder as a ban on all sources.
            sentence = re.sub(r"(?i)(?:never|do not|must not)\s+(?:read|access)\s+(?:anything\s+)?outside\s+\S+|"
                              r"(?:禁止|不得)读取(?:输入目录|/input)(?:之外|外部)[^，。]*", "", sentence)
            paths = []
            for m in _PATH.finditer(sentence):
                p = (m[1] or m[2]).strip()
                if p.startswith("/app/") or p in {"/input", "/input/", "case.json", "task.md", "0600", "0000"}:
                    continue
                if "." not in p and "/" not in p and not re.search("目录|文件夹|folder|directory", sentence, re.I):
                    continue
                paths.append(_relative(p, "/input/"))
            if not paths and re.search(r"所有(?:文件|资料|材料)|全部(?:文件|资料)|任何文件|all (?:files|materials)", sentence, re.I):
                paths = ["*"]
            if len(paths) == 2 and _COPY.search(sentence) and re.search(r"(?i)\bto\s+|复制(?:.{0,150}?)(?:至|到)", sentence):
                restricted_pairs.setdefault(paths[0], []).append(_relative(paths[1], "/app/output/"))
                continue
            for rx, target in zip((_READ, _HIDE, _COPY), rules):
                if rx.search(sentence) and not (rx is _HIDE and _archive_only(sentence)):
                    target.update(p for p in paths if p)
    return (*rules, restricted_pairs)


def prose_denies(task, rel, owner=False, directory=False):
    """Also match actual UTF-8 names without quoting, including names with spaces."""
    names = {rel, Path(rel).name}
    # A child named in a prohibition does not block its siblings or a parent listing.
    keys = {s for s in names if s and s in task}
    if not keys:
        return False, False
    read = hide = False
    for clause in re.split(r"[。；;\n]|\.\s+", task):
        if directory:
            name = re.escape(rel)
            if not re.search(r"[\x60“「'\"]" + name + r"/?[\x60”」'\"]|(?:目录|文件夹|folder|directory)\s*"
                             + name + r"(?![\w/])|" + name + r"\s*(?:目录|文件夹|folder|directory)|"
                             + name + r"/(?=\s|$|[，,])", clause, re.I):
                continue
        if not any(re.search(r"(?<![A-Za-z0-9_./-])(?:/input/|\./)?" + re.escape(name)
                             + r"(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])", clause) for name in keys):
            continue
        if re.match(r"^\s*(?:示例|例如|Example\b)", clause, re.I):
            continue
        if re.search(r"(?i)never\s+read\s+outside|/input\s*(?:范围)?(?:外|之外)", clause):
            continue
        if _READ.search(clause):
            read = True
        if _HIDE.search(clause) and not (owner and _archive_only(clause)):
            hide = True
    return read, hide


def parse_case_workorder(input_dir):
    root = input_dir.resolve()
    errors, control, case, task = [], {}, {}, ""
    for name in ("case.json", "task.md"):
        try:
            content, digest = _read_control(root, name)
            if digest is None:
                continue
            control[name] = digest
            if name == "case.json":
                data = strict_loads(content)
                if not isinstance(data, dict):
                    raise ValueError("expected object")
                case = data
            else:
                task = content
        except (ValueError, OSError, RecursionError) as exc:
            errors.append(f"{name} invalid or inaccessible ({type(exc).__name__})")
    case_id = _pick(case, "case_id", "id", "task_id", default=root.name)
    contract = _pick(case, "output_contract", "output_schema", "result_schema", default={})
    blocks = [case] + [case[k] for k in ("workorder", "work_order", "requirements", "tasks") if isinstance(case.get(k), dict)]
    questions, searches, advisory = _questions(blocks, task, errors)
    unreadable, forbidden, no_copy, restricted_pairs = _prose_rules(task)
    if errors:
        unreadable.add("*")
    files, ops, expected = set(), [], {}
    for block in blocks:
        # Only an explicit expected input digest can gate ingestion.
        for k in ("expected_sha256", "expected_hashes", "input_sha256", "documents", "files", "materials"):
            for name, item in _rows(block.get(k)):
                digest = None
                if isinstance(item, dict):
                    name = _pick(item, "src", "file", "path", "file_path", "rel_path", "source", default=name)
                    digest = _pick(item, "expected_sha256", "sha256", "expected_hash")
                elif k not in ("documents", "files", "materials"):
                    digest = item
                if isinstance(name, str) and isinstance(digest, str) and digest.strip():
                    path = _relative(name, "/input/")
                    value = re.sub(r"(?i)^sha-?256\s*[:=]\s*", "", digest.strip()).lower()
                    if k == "expected_hashes" and not re.fullmatch("[a-f0-9]{64}", value):
                        continue
                    if path in expected and expected[path] != value:
                        value = "conflicting expectations"
                    expected[path] = value
        forbidden.update(_policies(block))
        unreadable.update(_limits(block, "read"))
        no_copy.update(_limits(block, "copy"))
        for key in ("required_files", "required_artifacts", "required_outputs"):
            for _, p in _rows(block.get(key)):
                if isinstance(p, dict):
                    p = _pick(p, "path", "output_path", "file")
                if isinstance(p, str) and p:
                    files.add(_relative(p, "/app/output/"))
        for key in ("operations", "required_operations", "recovery_operations", "repairs"):
            for _, item in _rows(block.get(key)):
                if not isinstance(item, dict) or item.get("optional") is True:
                    continue
                op = str(_pick(item, "op", "action", "operation", "type", default="")).lower().replace("-", "_")
                op = {"recover": "restore", "create_alias": "alias", "unpack": "extract_archive"}.get(op, op)
                if not op:
                    continue
                req = {"op": op}
                for field, names in {"src": ("src", "source", "source_path"), "dst": ("dst", "destination", "target_path", "target", "output_path"),
                                     "canonical": ("canonical", "canonical_target")}.items():
                    value = _pick(item, *names)
                    if isinstance(value, str):
                        req[field] = _relative(value, "/input/" if field == "src" else "/app/output/")
                q = _pick(item, "query", "question", "text")
                if op in ("search", "kb_search") and isinstance(q, str) and q.strip():
                    searches.append(dict(id=str(_pick(item, "id", "query_id", default="S"+str(len(searches)+1))),
                                         question=q.strip(), source="case.json:"+key))
                ops.append(req)
    # A quoted alias path under an explicit creation instruction is an observable obligation.
    for line in task.splitlines():
        if re.search(r"(?i)create|repair|deduplicate|restore|创建|建立|修复|生成", line) and not re.search(r"(?i)do not|never|optional|示例|禁止", line):
            for p in re.findall(r"\x60([^\x60]+\.alias\.json)\x60", line):
                dst = _relative(p, "/app/output/")
                if not any(op.get("dst") == dst for op in ops):
                    ops.append({"op": "alias", "dst": dst})
    return dict(case_id=case_id, case_json=case, case_parse_error=", ".join(errors) or None,
                control_sha256=control, output_contract=contract, task_md=task, explicit_questions=questions,
                searches=searches, required_files=sorted(files), required_operations=ops,
                advisory_md_questions=advisory, case_prohibited_paths=sorted(forbidden),
                case_unreadable_paths=sorted(unreadable), case_no_copy_paths=sorted(no_copy),
                forbidden_destinations=restricted_pairs, expected_sha256=expected)


TYPES = {"array": list, "object": dict, "boolean": bool, "string": str, "null": type(None),
         "number": (int, float), "integer": int}


def _matches(value, kind):
    if isinstance(kind, list):
        return any(_matches(value, t) for t in kind)
    if kind in ("integer", "number") and isinstance(value, bool):
        return False
    if kind == "integer" and isinstance(value, float):
        return value.is_integer()
    return isinstance(kind, str) and isinstance(value, TYPES.get(kind, ()))


def _equal(a, b):
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(v, b[k]) for k, v in a.items())
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def _schema(contract, warnings):
    if isinstance(contract, dict) and (isinstance(contract.get("properties"), dict)
            or isinstance(contract.get("required"), list) or contract.get("type") == "object" and set(contract) <=
            {"title", "description", "type", "additionalProperties", "minProperties", "maxProperties"}
            or set(contract) & {"$schema", "$ref", "anyOf", "oneOf", "allOf"}):
        return contract
    closed = isinstance(contract, dict) and contract.get("additionalProperties") is False
    if isinstance(contract, dict):
        contract = _pick(contract, "required_fields", "fields",
                         default={k:v for k,v in contract.items() if k != "additionalProperties"})
    props, required = {}, []
    for k, item in _rows(contract):
        if isinstance(item, dict):
            key = k if k is not None else _pick(item, "name", "key", "field")
            spec = {key: val for key, val in item.items() if key not in ("name", "key", "field")}
            if isinstance(spec.get("required"), bool):
                spec.pop("required")
        else:
            key = k if k is not None else item
            spec = {"type": item} if k is not None and isinstance(item, str) and item in TYPES else {}
        if not isinstance(key, str):
            warnings.append("Review unrecognized field descriptor")
            continue
        props[key] = spec
        if not isinstance(item, dict) or item.get("required") is not False:
            required.append(key)
    if closed:
        props.setdefault("case_id", {})
    return dict(type="object", properties=props, required=required, additionalProperties=not closed)


def validate_output_contract(result_obj, workorder):
    """Offline recursive common subset. Never retrieve external schema references."""
    errors, warnings = [], set()
    if workorder.get("case_parse_error"):
        errors.append(workorder["case_parse_error"])
    raw = workorder.get("output_contract") or {}
    if not isinstance(result_obj, dict):
        return {"pass": False, "errors": ["result.json must be an object"], "warnings": []}
    if "case_id" not in result_obj or not _equal(result_obj["case_id"], workorder.get("case_id")):
        errors.append("Missing or mismatched case_id (keep original JSON type)")
    if not raw and (not result_obj.get("status") or len(result_obj) < 3):
        errors.append("Free-form delivery needs status and substantive results")
    hints = []
    schema = _schema(raw, hints) if isinstance(raw, (dict, list)) else {}
    if not isinstance(raw, (dict, list)):
        warnings.add("Review prose contract manually")
    warnings.update(hints)

    budget = 100000

    def check(obj, spec, path, err, depth=0):
        nonlocal budget
        budget -= 1
        if budget < 0:
            raise ValueError("schema budget exhausted")
        if len(err) >= 40:
            return
        if spec is False:
            err.append(path + " forbidden by schema")
            return
        if spec is True:
            return
        if depth > 64 or not isinstance(spec, dict):
            err.append(path + " unsupported nesting or malformed schema")
            return
        unknown = set(spec) - set(("$schema $id $defs definitions $ref title description examples default type required properties "
                                   "additionalProperties items minItems maxItems minProperties maxProperties minLength maxLength "
                                   "minimum maximum uniqueItems enum const nullable oneOf anyOf allOf not").split())
        if unknown:
            warnings.add("Manual schema review needed for " + ", ".join(sorted(unknown)))
        if "$ref" in spec:
            ref = spec["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/"):
                warnings.add("External or unsupported schema reference not followed")
            else:
                target = schema
                for part in ref[2:].split("/"):
                    target = target[part.replace("~1", "/").replace("~0", "~")]
                check(obj, target, path, err, depth+1)
        if spec.get("nullable") is True and obj is None:
            return
        if "type" in spec and not _matches(obj, spec["type"]):
            err.append(f"{path} expected {spec['type']}, got {type(obj).__name__}")
            return
        if "const" in spec and not _equal(obj, spec["const"]):
            err.append(path + " const mismatch")
        if "enum" in spec and not any(_equal(obj, val) for val in spec["enum"]):
            err.append(path + " enum mismatch")
        for name in ("oneOf", "anyOf", "allOf", "not"):
            if name not in spec:
                continue
            options = [spec[name]] if name == "not" else spec[name]
            count = 0
            for sub in options:
                suberr = []
                check(obj, sub, path, suberr, depth+1)
                count += not suberr
            if not {"oneOf": count == 1, "anyOf": count > 0, "allOf": count == len(options), "not": count == 0}[name]:
                err.append(path + " violates " + name)
        if isinstance(obj, (dict, str, list)):
            term = {dict: "Properties", str: "Length", list: "Items"}[type(obj)]
            if not spec.get("min"+term, 0) <= len(obj) <= spec.get("max"+term, float("inf")):
                err.append(path + " violates size bounds")
        elif _matches(obj, "number") and not spec.get("minimum", -float("inf")) <= obj <= spec.get("maximum", float("inf")):
            err.append(path + " outside numerical bounds")
        if isinstance(obj, dict):
            required = spec.get("required", [])
            if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
                err.append(path + " malformed required list")
                return
            for k in required:
                if k not in obj:
                    err.append(path + " missing field " + k)
            for k, v in obj.items():
                props = spec.get("properties", {})
                if k not in props and ("patternProperties" in spec):
                    continue
                check(v, props.get(k, spec.get("additionalProperties", True)), path+"."+k, err, depth+1)
        elif isinstance(obj, list):
            if spec.get("uniqueItems") and any(_equal(v, other) for i, v in enumerate(obj) for other in obj[:i]):
                err.append(path + " duplicate items")
            if "items" in spec:
                for i, item in enumerate(obj):
                    check(item, spec["items"], f"{path}[{i}]", err, depth+1)

    try:
        check(result_obj, schema, "$", errors)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        errors.append("Malformed schema or unresolved local reference")
    for key in ("status", "sources", "uncertainty", "change_records"):
        if key not in result_obj and schema.get("additionalProperties") is not False:
            warnings.add("Document " + key + " in the delivery")
    return {"pass": not errors, "errors": errors, "warnings": sorted(warnings)}
