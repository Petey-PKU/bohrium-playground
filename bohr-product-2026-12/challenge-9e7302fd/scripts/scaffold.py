#!/usr/bin/env python3
"""Save an optional, editable starting point and source inventory. Never infer verdicts."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from check_output import contract, reader, unsupported, validate


class NeedsInput(ValueError):
    pass


PENDING = ("partial", "incomplete", "pending", "unreviewed", "not_checked",
           "in_progress", "draft", "unknown", "待复核", "未检查", "部分完成")


def pending(s):
    if not isinstance(s, dict):
        return False
    values = s.get("enum", [s.get("const")])
    return any(v in PENDING for v in values)


def draft(s, cid, key="", root=False):
    if s is False:
        raise NeedsInput(f"{key} prohibited")
    s = {} if s is True else s
    for value in candidates(s, cid, key, root):
        if not validate(value, s):
            return value
    raise NeedsInput(f"No honest empty value for {key or 'result'}. Supply original evidence.")


def candidates(s, cid, key, root):
    # Try alternatives separately, then check each against the whole outer schema.
    for op in ("anyOf", "oneOf"):
        if op in s:
            for sub in s[op]:
                if sub is False:
                    continue
                branch = dict(s)
                del branch[op]
                if sub is not True:
                    branch.update(sub)
                    branch["required"] = s.get("required", []) + sub.get("required", [])
                    branch["properties"] = {**s.get("properties", {}), **sub.get("properties", {})}
                try:
                    yield draft(branch, cid, key, root)
                except NeedsInput:
                    continue
            return
    if not root:
        if pending(s) or key in ("state", "status", "run_status", "review_status"):
            for word in PENDING:
                if word == "partial" or pending(s):
                    yield word
        yield None
        yield []
        yield ""
    props = s.get("properties", {})
    obj = {"case_id": cid} if root else {}
    for name in s.get("required", []):
        if name not in obj:
            obj[name] = draft(props.get(name, s.get("additionalProperties", True)), cid, name)
    states = {"status", "state", "run_status", "review_status"}
    for name, sub in props.items():
        if name not in obj and (name in states or pending(sub)):
            if not validate("partial", sub):
                obj[name] = "partial"
    if root and not states.intersection(set(props) | set(obj)) and not any(map(pending, props.values())):
        if not validate("partial", s.get("additionalProperties", True)):
            yield dict(obj, status="partial")
    yield obj


def summarize(args):
    task = args.input / "task.md"
    if task.is_symlink():
        raise ValueError("Refusing task.md symlink")
    instruction = task.read_text(encoding="utf-8-sig")
    rows = ["# Intake", "", f"Read task.md ({len(instruction)} characters). "
            "Inspect original instructions and review the draft before delivery.", ""]
    for f in reader.extract_all(args.input):
        rows.append("- {path} | {status} | {method} | {reliability}".format(**f))
        for msg in f["warnings"] + ([f["error"]] if f["error"] else []):
            rows.append("  - " + msg)
        for r in f["records"]:
            if "page_status" in r:
                rows.append("  - {location} | {page_status}".format(**r))
    return rows


def save(path, text, overwrite):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(text)
        return
    if path.is_symlink():
        raise ValueError(f"Refusing symlink {path.name}")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as temp:
        filename = Path(temp.name)
        try:
            temp.write(text)
            temp.close()
            os.replace(filename, path)
        finally:
            filename.unlink(missing_ok=True)


def run(args):
    cid, schema = contract(args.input)
    rows = summarize(args)
    output = args.output / "result.json"
    summary = args.work / "intake_summary.md"
    message = "Check original sources and edit directly."
    status = "preserved"
    if args.force or not (output.exists() or output.is_symlink()):
        try:
            unknown = unsupported(schema)
            if unknown:
                raise NeedsInput(f"Check unsupported contract keys manually: {sorted(unknown)}")
            value = draft(schema, cid, root=True)
            save(output, json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.force)
            status = "written"
        except FileExistsError:
            pass
        except NeedsInput as exc:
            status, message = "needs_input", str(exc)
    rows.extend(["", f"Draft: {status}. {message}"])
    save(summary, "\n".join(rows) + "\n", True)
    return {"status": status, "message": message, "summary": str(summary)}


def main():
    p = argparse.ArgumentParser(description=__doc__, epilog="""Example: python3 /skills/weekly-skill/scripts/scaffold.py
Reads case.json and task.md. Refreshes intake_summary.md (path, status, method,
reliability, warnings and page limits). JSON status written/preserved/needs_input
or error, message and summary path on success. No draft for impossible or
unsupported contracts. Empty containers, nulls and blanks require human review.""",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--input", type=Path, default=Path("/input"), help="source directory (/input)")
    p.add_argument("--output", type=Path, default=Path("/app/output"), help="result.json parent (/app/output)")
    p.add_argument("--work", type=Path, default=Path("/app/work"), help="summary parent (/app/work)")
    p.add_argument("--force", action="store_true", help="explicitly replace existing result.json with a draft")
    try:
        reply = run(p.parse_args())
    except Exception as exc:
        reply = {"status": "error", "message": str(exc)}
    print(json.dumps(reply, ensure_ascii=False))
    return int(reply["status"] == "error")


if __name__ == "__main__":
    sys.exit(main())
