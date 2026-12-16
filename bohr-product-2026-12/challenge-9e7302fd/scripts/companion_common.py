"""Shared offline I/O for export_companion.py. Each skill ships its own copy."""
import argparse
import csv
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata

sys.dont_write_bytecode = True
import source_reader


FILES = {
    "M": ("review_report.md", "review_checklist.csv", "statistical_verification_ledger.json"),
    "F": ("feasibility_report.md", "feasibility_checklist.csv", "calculation_ledger.json"),
    "A": ("anomaly_report.md", "attribution_checklist.csv", "calculation_ledger.json"),
}
SIGNATURES = {
    "F": {"constraints": {"originals", "ranking", "searches", "recommended_plan_id"},
          "schedule": {"issues", "steps", "hard_schedule_conflict"},
          "quantity": {"issues", "complete", "hard_conflict"}},
    "A": {"trace_summary": {"discovered_count", "parsed_count"},
          "workbook": {"sheet_count", "sheets", "cells"},
          "classification": {"executed_runs", "precomputed_records"},
          "comparison": {"comparisons", "status_counts"}},
}


def text(value):
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def md(value):
    s = html.escape(text(value), quote=False)
    s = re.sub(r"([\\`*\[\]|])", r"\\\1", s)
    return re.sub(r"\r\n?|\n", "<br>", s)


def table(headers, rows):
    def line(cells):
        return "| " + " | ".join(map(md, cells)) + " |"
    return "\n".join([line(headers), line(["---"] * len(headers))] + [line(row) for row in rows])


def source_section(ledger):
    docs = ledger["inputs"]
    limited = [d for d in docs if d["status"] != "ok" or d["limitations"]]
    check = ledger["check_output"]
    parts = ["## 来源边界与复核索引",
             f"清点 {len(docs)} 项，读取受限 {len(limited)} 项。读取状态只说明提取范围，"
             "证据可靠性及其对结论的影响须回看原件。"]
    if limited:
        groups = {}
        for doc in limited:
            key = doc["status"], doc["reliability"], " · ".join(doc["limitations"])
            groups.setdefault(key, []).append(doc["path"])

        def paths(names):
            if len(names) <= 4:
                return "、".join(names)
            return "、".join(names[:3]) + f" 等 {len(names)} 项，逐文件见台账"

        parts.append(table(["输入路径", "读取状态", "可靠性", "限制与页码"],
                           [(paths(names), *fields) for fields, names in groups.items()]))
    parts.append(f"只读检查 `{check['contract_status']}`，错误 {len(check['errors'])} 项，"
                 f"警告 {check['warning_count']} 项。工具只覆盖可识别规则，仍须核对工单原文。")
    if check["errors"] or check["warnings"]:
        parts.append(table(["类别", "路径", "检查项", "说明"],
                           [(label, item.get("path", ""), item.get("issue", item.get("code", "")),
                             item.get("detail", item.get("message", "")))
                            for label, group in (("错误", check["errors"]), ("警告", check["warnings"]))
                            for item in group]))
    parts.extend("- " + md(note) for note in ledger["notes"])
    parts.append(f"原生结果 SHA-256 `{ledger['result_json_sha256']}`。台账 `{ledger['ledger_file']}` "
                 "按 inputs、calculations、check_output 收录来源指纹、工作记录和检查详情。")
    return "\n\n".join(parts)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def reject_number(value):
    raise ValueError("non-JSON number: " + value)


def load(raw):
    return json.loads(raw.decode("utf-8-sig"), parse_constant=reject_number)


def regular(path):
    return not path.is_symlink() and path.is_file()


def snapshot(path):
    if not regular(path):
        raise ValueError("expected a regular file")
    with path.open("rb") as stream:
        stamp = os.fstat(stream.fileno()).st_mtime_ns
        raw = stream.read()
    return raw, (sha(raw), stamp)


# File policies are independent of a closed JSON object schema.
EXCLUSIVE = re.compile(
    r"\b(?:only|exactly|nothing (?:else )?(?:but|except))\s+"
    r"(?:(?:one|a|single|the|file|output|allowed|permitted|required|write|save|produce|submit|"
    r"create|include|contain|return|deliver|generate|is|named|called|final)\s+){0,8}(?:/app/output/)?result\.json\b"
    r"|\bresult\.json\s+(?:(?:is|as|must be|should be)\s+(?:the\s+)?)?only\b(?!\s+(?:contains?|includes?|has))"
    r"|\bno (?:files?|outputs?|artifacts?) (?:other than|except|besides) (?:/app/output/)?result\.json\b"
    r"|\b(?:do not|must not|never) (?:create|write|save|output|generate|submit) anything (?:else|except|besides|other than)\b"
    r"|\b(?:no|without|forbid(?:den)?|prohibit(?:ed)?|do not|must not|never)\s+"
    r"(?:(?:write|create|generate|save|include|submit|produce|allow|any)\s+){0,4}"
    r"(?:extra|other|additional|auxiliary)\s+(?:output\s+)?(?:files?|artifacts?|outputs?|deliverables?)\b"
    r"|\b(?:extra|other|additional) (?:output )?files? (?:are )?(?:not (?:allowed|permitted)|forbidden)"
    r"|(?:仅|只|唯一|限于)(?!读)[^。；，\n]{0,24}?(?:/app/output/)?result\.json"
    r"|result\.json.{0,12}?(?:唯一|[以之]?外.{0,6}?(?:不得|禁止|不允许))"
    r"|(?:禁止|严禁|不得|不能|不允许|不可|不准|不要).{0,14}?(?:额外|其它|其他|多余|附加|另行).{0,8}?(?:文件|输出|附件|交付物)"
    r"|(?:额外|其它|其他|多余|附加).{0,6}?文件.{0,6}?(?:禁止|不允许|不得)"
)


def restricted(value, files):
    if isinstance(value, dict):
        for key, item in value.items():
            k = re.sub(r"[-_ ]", "", key.lower())
            if k in ("allowextrafiles", "allowadditionalfiles", "allowextraoutputs", "allowextraoutputfiles",
                     "allowadditionaloutputfiles", "allowotherfiles", "allowotheroutputs", "extrafilesallowed",
                     "additionalfilesallowed", "allowadditionaloutputs", "extrafiles", "additionalfiles",
                     "extraoutputfiles", "additionaloutputfiles", "允许额外文件", "允许额外输出") and item is False:
                return True
            if k in ("noextrafiles", "noadditionalfiles", "noextraoutputfiles", "onlyresultjson",
                     "forbidextrafiles", "禁止额外文件", "仅输出result.json") and item is True:
                return True
            if k in ("allowedfiles", "allowedoutputs", "allowedoutputfiles", "onlyfiles", "onlyoutputfiles",
                     "outputwhitelist", "允许输出文件", "仅允许输出"):
                if isinstance(item, list) and not set(files).issubset(
                        {Path(p).name for p in item if isinstance(p, str)}):
                    return True
                if isinstance(item, str) and Path(item).name == "result.json":
                    return True
            if restricted(item, files):
                return True
    elif isinstance(value, list):
        return any(restricted(item, files) for item in value)
    elif isinstance(value, str):
        s = unicodedata.normalize("NFKC", value).lower()
        s = re.sub(r"[`*'\":“”‘’《》]", "", s)
        s = re.sub(r"\bnot only\b|不仅|不只", "", " ".join(s.split()))
        return bool(EXCLUSIVE.search(s))
    return False


def order(src, files, notes):
    case, bans = {}, []
    for name in ("case.json", "task.md"):
        path = src / name
        try:
            if not regular(path):
                raise ValueError("missing or not a regular file")
            body = path.read_text(encoding="utf-8-sig")
            if name == "case.json":
                try:
                    case = json.loads(body)
                    body = case
                except ValueError as exc:
                    notes.append(f"case.json 解析失败，按文本核对文件限制。{exc}")
            if restricted(body, files):
                bans.append(name)
        except (ValueError, OSError, RecursionError) as exc:
            notes.append(f"{name} 无法完整读取。{exc}")
    return case if isinstance(case, dict) else {}, bans


def check(domain, src, result):
    args = (["--input", src, "--output", result.parent] if domain == "M"
            else ["--case", src / "case.json", "--result", result, "--root", src])
    try:
        if not regular(src / "case.json"):
            raise ValueError("case.json missing or not a regular file")
        proc = subprocess.run([sys.executable, "-B", "-S", Path(__file__).with_name("check_output.py"), *args],
                              capture_output=True, timeout=0.4)
        report = load(proc.stdout)
        errors, warnings = report.get("errors", []), report["warnings"]
        status = "errors" if errors else "warnings" if warnings else "ok"
        if any(d.get("issue", d.get("code")) == "incomplete_check" for d in errors + warnings):
            status = "incomplete"
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired) as exc:
        status, errors = "incomplete", []
        warnings = [dict(path="", code="incomplete_check", message=str(exc))]
    return dict(contract_status=status, warning_count=len(warnings), warnings=warnings, errors=errors,
                read_only=True)


def walk(root, notes, exclude=()):
    def failed(exc):
        notes.append(f"目录读取受限。{exc}")

    for parent, dirs, files in os.walk(root, onerror=failed):
        folder = Path(parent)
        for name in sorted(dirs):
            path = folder / name
            if path.is_symlink() or path in exclude:
                dirs.remove(name)
                if path.is_symlink():
                    yield path
        dirs.sort()
        for name in sorted(files):
            yield folder / name


def inventory(src, notes):
    # Keep the fast path bounded even for long traces and slow optional PDF backends.
    # Continue hashing every regular file after the extraction budget is spent.
    deadline = time.monotonic() + 0.45

    def elapsed(*_):
        raise TimeoutError("source_reader time budget reached")

    for path in walk(src, notes):
        name = str(path.relative_to(src))
        doc = dict(path=name, bytes=None, sha256=None, status="blocked", reliability="unknown",
                   method="none", limitations=[], pages=[])
        try:
            if not regular(path):
                raise ValueError("symbolic link or nonregular file")
            digest, size = hashlib.sha256(), 0
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1048576), b""):
                    digest.update(block)
                    size += len(block)
            doc.update(bytes=size, sha256=digest.hexdigest())
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("source_reader time budget reached")
            if hasattr(signal, "setitimer"):
                previous = signal.signal(signal.SIGALRM, elapsed)
                signal.setitimer(signal.ITIMER_REAL, min(remaining, 0.2))
            try:
                info = source_reader.read_file(src, name)
            finally:
                if hasattr(signal, "setitimer"):
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    signal.signal(signal.SIGALRM, previous)
            for k in ("status", "reliability", "method", "warnings", "error"):
                doc[k] = info[k]
            doc["limitations"].extend(info["warnings"])
            if info["error"]:
                doc["limitations"].append(info["error"])
            doc["record_count"] = len(info["records"])
            doc["pages"] = [dict(page=r["page"], page_status=r["page_status"])
                            for r in info["records"] if "page_status" in r]
        except Exception as exc:
            doc["limitations"].append(str(exc))
        yield doc


def tool_for(domain, data):
    if domain == "M":
        rows = data if isinstance(data, list) else [data]
        if rows and all(isinstance(r, dict) and (
                (isinstance(r.get("inputs"), dict) and "command" in r["inputs"]
                 and "formula" in r and "assumptions" in r) or {"row", "error"} <= r.keys()) for r in rows):
            return "stat_calc"
    elif isinstance(data, dict):
        for tool, keys in SIGNATURES[domain].items():
            if keys <= data.keys():
                return tool


def calculations(domain, work, exclude, notes):
    items = []
    if work.is_dir() and not work.is_symlink():
        for path in walk(work, notes, exclude):
            if path.suffix.lower() != ".json" or not regular(path):
                continue
            name = str(path.relative_to(work))
            try:
                raw = path.read_bytes()
                data = load(raw)
                tool = tool_for(domain, data)
                if not tool and domain == "M" and name == "stat_calculations.json":
                    notes.append(f"{name} 无法确认批算结构，按原始 JSON 收录，请人工核对。")
                    tool = "unverified"
                if tool:
                    items.append(dict(path=name, tool=tool, sha256=sha(raw), data=data))
            except (ValueError, OSError, RecursionError) as exc:
                notes.append(f"工作记录 {name} 未读取。{exc}")
    if domain == "M" and not any(r["path"] == "stat_calculations.json" for r in items):
        notes.append("未取得有效的 stat_calculations.json，其他已识别批次单独收录。")
    if not items:
        notes.append("未发现可识别的计算记录，不能据此推断是否完成复算。")
    return items


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode(
        "utf-8", errors="backslashreplace")


def csv_bytes(headers, rows):
    def cell(value):
        s = text(value)
        # Quote spreadsheet formula triggers while retaining signed decimal numbers.
        if s.lstrip().startswith(("=", "+", "-", "@")) and not re.fullmatch(
                r"[-+]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", s):
            return "'" + s
        return s

    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(headers)
    writer.writerows([cell(value) for value in row] for row in rows)
    return out.getvalue().encode("utf-8", errors="backslashreplace")


def owned(path, generator):
    """Trust only an intact previous ledger, never a filename or a report heading."""
    try:
        if regular(path):
            raw = path.read_bytes()
            doc = load(raw)
            if (isinstance(doc, dict) and doc.get("generator") == generator and
                    isinstance(doc.get("companion_sha256"), dict) and encode(doc) == raw and
                    doc.pop("ledger_payload_sha256", None) == sha(encode(doc))):
                return {**doc["companion_sha256"], path.name: sha(raw)}
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def publish(path, content, previous, overwrite):
    # Never open an existing target for writing, even on explicit overwrite.
    if path.is_symlink():
        return False
    exists = path.exists()
    if exists:
        if not path.is_file() or path.stat().st_nlink != 1:
            return False
        if not overwrite and (path.name not in previous or sha(path.read_bytes()) != previous[path.name]):
            return False
    with tempfile.NamedTemporaryFile(dir=str(path.parent), delete=False) as tmp:
        stage = Path(tmp.name)
        try:
            tmp.write(content)
            tmp.close()
            if exists:
                os.replace(stage, path)
            else:
                os.link(stage, path)  # exclusive creation, including concurrent first exports
        finally:
            if stage.exists():
                stage.unlink()
    return True


def under(path, root):
    # The inode check also covers case-insensitive aliases on macOS.
    return path.is_relative_to(root) or any(
        p.exists() and root.exists() and p.samefile(root) for p in (path, *path.parents))


def destination(args, bans):
    target = args.companion_dir or args.output
    reason = "--companion-dir" if args.companion_dir else "default output"
    if bans:
        reason = "extra output files restricted by " + ", ".join(bans)
        if not args.companion_dir or under(target.resolve(), args.output.resolve()):
            target = args.work / "companion"
    if under(target.resolve(), args.input.resolve()):
        raise ValueError("refusing to write inside input")
    if bans and under(target.resolve(), args.output.resolve()):
        raise ValueError("restricted output cannot contain companion directory")
    if target.is_symlink() or (target == args.work / "companion" and args.work.is_symlink()):
        raise ValueError("refusing a linked companion directory")
    # Resolve before mkdir so a path like input/new/../../work cannot create input/new.
    return target.resolve(), reason


def export(domain, render, args, result, signature, receipt):
    names = FILES[domain]
    notes = receipt["notes"]
    if args.input.is_symlink():
        raise ValueError("refusing symbolic input root")
    case, bans = order(args.input, names, notes)
    target, reason = destination(args, bans)
    receipt.update(companion_dir=str(target), reason=reason)
    path = args.output / "result.json"
    audit = check(domain, args.input, path)
    receipt.update(audit)
    docs = list(inventory(args.input, notes))
    records = calculations(domain, args.work, {args.input, args.output, target}, notes)
    generator = f"{domain}5.1/export_companion.py"
    ledger = dict(generator=generator, ledger_file=names[2], notes=notes, inputs=docs,
                  calculations=records, check_output=audit, result_json_sha256=signature[0],
                  result_json_mtime_ns=signature[1],
                  companion_dir=str(target), reason=reason, companion_sha256={})
    try:
        report, headers, rows = render(result, case, ledger)
        checklist = csv_bytes(headers, rows)
    except Exception as exc:
        # Arbitrary open contracts can be rendered verbatim without inventing semantics.
        notes.append(f"逐项整理受限，保留原生内容供人工核对。{type(exc).__name__}: {exc}")
        report = "# 原生交付核对\n\n" + md(result) + "\n\n" + source_section(ledger)
        checklist = csv_bytes(["result_pointer", "native_value"], [["", result]])
    if snapshot(path)[1] != signature:
        raise ValueError("result.json changed during export")
    target.mkdir(parents=True, exist_ok=True)
    previous = owned(target / names[2], generator)

    def save(name, content):
        try:
            if publish(target / name, content, previous, args.overwrite_companion):
                receipt["written"].append(name)
                return True
            receipt["preserved"].append(name)
        except OSError as exc:
            notes.append(f"{name} 无法写入。{exc}")
        return False

    for name, raw in zip(names, (report.rstrip().encode("utf-8", "backslashreplace") + b"\n", checklist)):
        if save(name, raw):
            ledger["companion_sha256"][name] = sha(raw)
    ledger["result_json_unmodified"] = snapshot(path)[1] == signature
    ledger["preserved"] = receipt["preserved"][:]
    ledger["ledger_payload_sha256"] = sha(encode(ledger))
    save(names[2], encode(ledger))


def run(domain, render):
    parser = argparse.ArgumentParser(
        description=f"{domain}5.1 read-only companion export. Inspect the native result.json, run "
                    "check_output.py and index calculations without changing the result or sources.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog="Writes " + ", ".join(FILES[domain]) + ". Restricted output → WORK/companion. "
               "JSON receipt includes location, reason, written/preserved files and warnings. "
               "Exit 1 for a missing or invalid result.json. Other issues are advisory (exit 0).")
    parser.add_argument("--input", type=Path, default=Path("/input"), help="read-only case.json, task.md and sources")
    parser.add_argument("--work", type=Path, default=Path("/app/work"), help="calculator JSON directory")
    parser.add_argument("--output", type=Path, default=Path("/app/output"), help="directory containing result.json")
    parser.add_argument("--companion-dir", type=Path, help="separate destination, e.g. /app/work/companion")
    parser.add_argument("--overwrite-companion", action="store_true",
                        help="replace even hand-edited companion files, never result.json, links or inputs")
    args = parser.parse_args()
    path = args.output / "result.json"
    try:
        raw, signature = snapshot(path)
        result = load(raw)
    except (ValueError, OSError, RecursionError) as exc:
        print(json.dumps(dict(status="error", error=f"Cannot read result.json as JSON: {exc}")))
        return 1
    receipt = dict(status="ok", written=[], preserved=[], notes=[], result_json_sha256=signature[0],
                   result_json_mtime_ns=signature[1], result_json_unmodified=False)
    try:
        export(domain, render, args, result, signature, receipt)
    except Exception as exc:
        receipt["notes"].append(f"Companion export incomplete: {type(exc).__name__}: {exc}")
    try:
        receipt["result_json_unmodified"] = snapshot(path)[1] == signature
    except (OSError, ValueError) as exc:
        receipt["notes"].append(str(exc))
    if not receipt["result_json_unmodified"]:
        receipt["notes"].append("result.json SHA-256 or mtime_ns changed during export")
    if not receipt["result_json_unmodified"] or len(receipt["written"] + receipt["preserved"]) != 3:
        receipt["status"] = "incomplete"
    print(json.dumps(receipt, ensure_ascii=False).encode("utf-8", "backslashreplace").decode())
    return 0


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__, epilog="Use export_companion.py --help for the CLI.").parse_args()
