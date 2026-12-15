"""Standalone file integrity replay and checks for a completed scientific handover."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

LEDGER = "SHA256SUMS.txt"
REPLAY = "replay_verify.py"
# Filled in the exported replay. Keep its digest separately for adversarial storage.
PIN = None


def _unique(items):
    d = {}
    for k, v in items:
        if k in d:
            raise ValueError("duplicate JSON key")
        d[k] = v
    return d


def _finite(s):
    import math
    n = float(s)
    if not math.isfinite(n):
        raise ValueError("non-finite JSON number")
    return n


def strict_loads(text):
    return json.loads(text, object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)


def _hash(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def safe_output(root, rel):
    """Lexical and filesystem confinement in a trusted, single-writer output root."""
    if (not isinstance(rel, str) or not rel.strip() or "\\" in rel or "\0" in rel
            or re.match(r"^[a-zA-Z]:", rel) or any(p in ("", ".", "..") for p in rel.split("/"))):
        raise ValueError("invalid relative output path")
    p = Path(root)
    if p.is_symlink():
        raise ValueError("symlink root")
    for part in rel.split("/"):
        p /= part
        if p.is_symlink():
            raise ValueError("symlink component")
        if p.exists() and not p.is_dir() and (not p.is_file() or p.stat().st_nlink != 1):
            raise ValueError("unsafe target")
    return p


def _files(root):
    def propagate(exc):
        raise exc
    for directory, dirs, names in os.walk(root, onerror=propagate):
        files = set(names)
        for name in dirs + names:
            p = Path(directory) / name
            rel = p.relative_to(root).as_posix()
            safe_output(root, rel)
            if name in files:
                yield rel, p


def check_roots(input_dir, output_dir, work_dir=None):
    roots = []
    for root in (input_dir, output_dir, work_dir):
        if root is None:
            continue
        root = Path(root)
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise ValueError("expected a real directory")
        root = root.resolve()
        if any(root == other or root in other.parents or other in root.parents for other in roots):
            raise ValueError("input, work and output must be separate directories")
        roots.append(root)
    if input_dir is not None and not Path(input_dir).is_dir():
        raise ValueError("input directory missing")
    if output_dir is not None and Path(output_dir).exists():
        list(_files(Path(output_dir)))
    if work_dir is not None and Path(work_dir).exists():
        for p in Path(work_dir).iterdir():
            safe_output(work_dir, p.name)


def atomic_write(dst, data, mode=0o600):
    dst = Path(dst)
    safe_output(dst.parent, dst.name)
    fd, tmp = tempfile.mkstemp(dir=dst.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data.encode("utf-8") if isinstance(data, str) else data)
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def sums(entries):
    """GNU-style escaping preserves spaces, line breaks and backslashes."""
    lines = []
    for digest, path in sorted(entries, key=lambda item: item[1]):
        escaped = path.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")
        lines.append(("\\" if escaped != path else "") + digest + "  " + escaped + "\n")
    return "".join(lines).encode()


def write_sha256sums(entries, dst):
    data = sums(entries)
    if dst.name == "INPUT_SHA256SUMS.txt" and dst.exists():
        if dst.is_symlink() or dst.read_bytes() != data:
            raise ValueError("input snapshot changed; preserve old run and start a fresh output")
        return
    atomic_write(dst, data)


def _token_digests(text):
    # Supplement file-level filtering with a narrow guard for high-entropy literal identifiers
    # (avoid false positives on ordinary English hyphenated words like "Owner-only" or bare ISO dates).
    for match in re.finditer(r"[A-Za-z0-9_-]{10,}", text):
        word = match[0]
        if len(word) >= 257 or word.lower() in {"disclosure_prohibited", "authorized_for_disclosure"}:
            continue
        has_alpha = any(c.isalpha() for c in word)
        has_digit = any(c.isdigit() for c in word)
        if (has_alpha and has_digit) or ("_" in word and (word.isupper() or word.count("_") >= 2)):
            yield hashlib.sha256(word.encode()).digest()


def verify_inputs(audit, output_dir):
    errors = []
    expected = sums((d["sha256"], d["rel_path"]) for d in audit["documents"] if d["sha256"])
    try:
        if safe_output(output_dir, "INPUT_SHA256SUMS.txt").read_bytes() != expected:
            errors.append("Immutable input hashes differ from the source inventory")
        stored = strict_loads(safe_output(output_dir, "library_manifest.json").read_bytes())
        baseline = audit["manifest_6dim"]
        for k in ("case_id", "schema_version", "root_mode", "control_sha256", "total_files_discovered",
                  "fully_extracted_files", "readable_files", "unreadable_or_failed_files"):
            if stored.get(k) != baseline.get(k):
                errors.append("Manifest mismatch: " + k)
        for dim, items in baseline["dimensions"].items():
            actual = stored["dimensions"][dim]
            for key, value in items.items():
                if key == "files" and dim == "2_metadata_fields":
                    rows = actual[key]
                    if len(rows) != len(value) or any(
                        r.get(k) != v for r, b in zip(rows, value) for k, v in b.items() if k != "fields"
                    ):
                        errors.append("Manifest source records changed")
                elif actual.get(key) != value:
                    errors.append("Manifest mismatch: " + dim + "/" + key)
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        errors.append("Missing or invalid input ledger/manifest: " + type(exc).__name__)
    denied = getattr(audit, "withheld_tokens", set())
    if denied:
        for name in ("result.json", "evidence_map.json", "qa_report.md", "handover_report.md"):
            path = safe_output(output_dir, name)
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                if any(token in denied for token in _token_digests(text)):
                    errors.append("Possible protected identifier in " + name + ". Remove it and recheck.")
    for name in audit["workorder"].get("required_files", []):
        try:
            p = safe_output(output_dir, name)
            if name not in (LEDGER, REPLAY, "audit_report.json", "citation_audit.json") and not p.is_file():
                errors.append("Missing requested file: " + name)
        except ValueError:
            errors.append("Unsafe required path: " + name)
    return errors


def _snapshot(root):
    entries, modes = [], {}
    for rel, p in _files(root):
        if rel not in (LEDGER, REPLAY):
            entries.append((_hash(p), rel))
            modes[rel] = stat.S_IMODE(p.stat().st_mode)
    return sums(entries), modes


def finalize(output_dir, report_name, report):
    """Seal generated artifacts only. Never write result.json or the input ledger."""
    root = Path(output_dir)
    atomic_write(safe_output(root, report_name), json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    data, modes = _snapshot(root)
    atomic_write(root / LEDGER, data)
    pin = (report_name, hashlib.sha256(data).hexdigest(), modes)
    script = Path(__file__).read_text(encoding="utf-8").replace("\nPIN = None\n", "\nPIN = " + repr(pin) + "\n", 1)
    atomic_write(root / REPLAY, script, 0o700)


def _source(root, name):
    p = root / name
    if Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("unsafe source name")
    resolved = p.resolve(strict=True)
    resolved.relative_to(root)
    for part in (p, resolved):
        node = root
        for c in part.relative_to(root).parts:
            node /= c
            node.resolve(strict=True).relative_to(root)
            mode = node.stat().st_mode
            if not mode & 0o444 or (node.is_dir() and not mode & 0o111):
                raise ValueError("blocked input")
    if not resolved.is_file():
        raise ValueError("non-file source")
    return p


def _inventory(root, man):
    """Reconcile names and modes without traversing denied or symbolic directories."""
    dims = man["dimensions"]
    dirs = {p["rel_path"]: p for p in dims["3_directory_hierarchy"]["directories"]}
    files = {p["rel_path"]: p for p in dims["6_permissions_and_provenance"]["file_permissions"]}
    expected = set(dirs) | set(files) | set(man["control_sha256"])
    if stat.S_IMODE(root.stat().st_mode) != int(man["root_mode"], 8):
        raise ValueError("input root mode changed")
    if not root.stat().st_mode & 0o444 or not root.stat().st_mode & 0o111:
        raise ValueError("unreadable input root")
    stack = [root]
    while stack:
        for p in stack.pop().iterdir():
            name = p.relative_to(root).as_posix()
            if name not in expected:
                raise ValueError("unexpected source: " + name)
            expected.remove(name)
            if name in man["control_sha256"]:
                if p.is_symlink():
                    raise ValueError("symbolic control")
                continue
            record = dirs[name] if name in dirs else files[name]
            if p.is_symlink() != record.get("is_symlink", False):
                raise ValueError("input type changed: " + name)
            if p.is_symlink():
                link = os.readlink(p)
                if str(record["symlink_target"]).startswith("sha256:"):
                    link = "sha256:" + hashlib.sha256(os.fsencode(link)).hexdigest()
                if link != record["symlink_target"]:
                    raise ValueError("input link changed: " + name)
                continue
            if p.is_dir() != (name in dirs):
                raise ValueError("directory type changed: " + name)
            if record["mode_octal"] and stat.S_IMODE(p.stat().st_mode) != int(record["mode_octal"], 8):
                raise ValueError("input permission changed: " + name)
            if name in dirs and record["effective_readable"]:
                stack.append(p)
    if expected:
        raise ValueError("missing input: " + min(expected))


def replay(out, inp):
    if out.is_symlink():
        raise ValueError("symlink replay root")
    if not PIN:
        raise ValueError("run the exported replay_verify.py")
    report, digest, modes = PIN
    data, actual = _snapshot(out)
    if not data or hashlib.sha256(data).hexdigest() != digest or (out / LEDGER).read_bytes() != data:
        raise ValueError("output file set, content or ledger changed")
    if actual != modes:
        raise ValueError("output access mode changed")
    def read(name):
        return strict_loads(safe_output(out, name).read_bytes())
    audit = read(report)
    if audit.get("overall_pass") is not True or audit.get("hard_errors"):
        raise ValueError("audit did not pass")
    man = read("library_manifest.json")
    meta = man["dimensions"]["2_metadata_fields"]["files"]
    sources = {r["rel_path"]: r["sha256"] for r in meta if r.get("sha256")}
    if sums((h, p) for p, h in sources.items()) != (out / "INPUT_SHA256SUMS.txt").read_bytes():
        raise ValueError("manifest disagrees with input ledger")
    if inp:
        inp = inp.resolve(strict=True)
        _inventory(inp, man)
        for p, h in {**sources, **man.get("control_sha256", {})}.items():
            if _hash(_source(inp, p)) != h:
                raise ValueError("source changed: " + p)
        for r in man["dimensions"]["6_permissions_and_provenance"]["file_permissions"]:
            if r["rel_path"] in sources:
                p = _source(inp, r["rel_path"])
                if int(r["mode_octal"], 8) != stat.S_IMODE(p.stat().st_mode) or p.is_symlink() != r["is_symlink"]:
                    raise ValueError("source mode or link changed")
    linked = 0
    operations = read("operations_log.json")
    copies = {(e.get("src"), e.get("dst")) for e in operations
              if e.get("op") in ("copy", "restore", "ingest") and e.get("status") == "ok"}
    for entry in operations:
        if entry.get("status") != "ok":
            continue
        op, src, dst = (entry.get(k) for k in ("op", "src", "dst"))
        if op in ("copy", "restore", "ingest", "quarantine", "reuse"):
            if op == "reuse":
                main = entry.get("canonical_src")
                if main == src or (main, dst) not in copies or sources.get(main) != sources.get(src):
                    raise ValueError("canonical copy mismatch")
            if _hash(safe_output(out, dst)) != sources.get(src):
                raise ValueError("copy mismatch")
            linked += 1
        elif op in ("alias", "redirect"):
            a = read(dst)
            path = a["canonical_target"]
            ns = a["canonical_namespace"]
            target = sources.get(path) if ns == "input" else _hash(safe_output(out, path))
            if (ns not in ("input", "output") or not target or target != a["canonical_sha256"]
                    or a["original_src"] != src or not sources.get(src) or a["original_sha256"] != sources[src]
                    or a["exact_byte_match"] is not (sources[src] == target)):
                raise ValueError("alias mismatch")
            linked += 1
    for row in audit.get("verified_evidence_ledger", []):
        if not sources.get(row["resolved_path"]) or sources[row["resolved_path"]] != row["source_sha256"]:
            raise ValueError("evidence ledger source mismatch")
    return {"replay_pass": True, "output_files": len(actual), "input_hashes_checked": len(sources) if inp else 0,
            "verified_links": linked, "scope": "source+output" if inp else "output-only"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--input-dir", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(replay(args.output_dir, args.input_dir)))
    except Exception as exc:
        print(json.dumps({"replay_pass": False, "error": str(exc)}))
        raise SystemExit(1)
