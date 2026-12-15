"""Read-only inventory, coordinate evidence and provenance for research collections."""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import difflib
import json
import re
import formats
from authority import infer
from formats import (
    EDITABLE_PREVIEW_EXTS, MAX_ARCHIVE_EXTRACT_BYTES, MAX_ARCHIVE_MEMBERS,
    MAX_TEXT_EXTRACT_BYTES, EXTRACTOR_VERSION, DISCLOSURE_PROHIBITED_RE,
    RESTRICTED_SENSITIVITY_RE, ADMIN_NOTE_RE, NUMERIC_PAIR_RE, _decode_bytes,
    SUPERSEDED_STATUS_RE, CANONICAL_STATUS_RE, detect_magic, extract_document,
    inspect_permissions_and_symlink, normalize_text_hash, safe_relpath,
    sha256_file, sha256_bytes, utc_now_iso,
)
from workorder import parse_case_workorder, validate_output_contract, prose_denies
from integrity import (_token_digests, atomic_write, check_roots, safe_output, strict_loads,
                       verify_inputs, write_sha256sums)

def _extract_provenance_metadata(rel_path: str, extracted: Dict[str, Any]) -> Dict[str, Any]:
    """Extract content-grounded metadata preserving role distinctions (author vs operator vs maintainer)."""
    fields: Dict[str, Any] = {}
    units = extracted.get("units") or []
    if not units:
        return fields

    patterns = {
        "title": [
            (r"^#\s+(.+)$", "markdown_h1"),
            (r"(?im)^(?:title|标题)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "authors": [
            (r"(?im)^(?:authors?|作者)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "operator": [
            (r"(?im)^(?:operator|实验员|操作员)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "owner": [(r"(?im)^(?:owner|项目负责人|负责人|责任人)\s*[:：]\s*(.+)$", "explicit_header")],
        "lead_engineer": [(r"(?im)^(?:lead\s+engineer|主管工程师|首席工程师)\s*[:：]\s*(.+)$", "explicit_header")],
        "maintainer": [
            (r"(?im)^(?:maintainer|整理人|维护人)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "date": [
            (r"(?im)^(?:date|updated|created|日期|更新日期|发布日期)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "version_marker": [
            (r"(?im)^(?:version|rev|revision|版本|版本号)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "doc_id": [
            (r"(?im)^(?:doc_id|document[\s_]+id|文档编号)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "project_id": [
            (r"(?im)^(?:project[\s_]+id|项目号|项目编号)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "doi": [
            (r"(?im)^(?:doi)\s*[:：]\s*(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)", "explicit_header"),
        ],
        "status_marker": [
            (r"(?im)^(?:status|状态)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
        "instrument": [
            (r"(?im)^(?:instrument|device|equipment|仪器|设备|型号)\s*[:：]\s*(.+)$", "explicit_header"),
        ],
    }

    for field, plist in patterns.items():
        for pat, method in plist:
            found = None
            for u in units:
                m = re.search(pat, u.get("text", ""))
                if m:
                    val = m.group(1).strip()
                    if val and len(val) <= 200:
                        found = {
                            "value": val,
                            "source_file": rel_path,
                            "source_locator": u.get("locator", "L1"),
                            "method": method,
                            "review_status": "extracted",
                        }
                        break
            if found:
                fields[field] = found
                break
    return fields


def _stem_family_key(rel_path: str) -> str:
    name = Path(rel_path).stem.lower()
    cleaned = re.sub(r"[_\-\s\.]+(?:v|ver|version|rev|r)\d+(?:\.\d+)*$", "", name)
    cleaned = re.sub(r"[_\-\s\.]+(?:draft|final|old|new|bak|backup|copy|revised|superseded|archived|current|latest|calibrated)(?:\d*)$", "", cleaned)
    cleaned = re.sub(r"[_\-\s\.]+20\d{2}(?:[-_.]?(?:0[1-9]|1[0-2])(?:[-_.]?(?:0[1-9]|[12]\d|3[01]))?)?$", "", cleaned)
    cleaned = re.sub(r"[_\-\s\.]+(?:v|ver|version|rev|r)\d+(?:\.\d+)*$", "", cleaned)
    cleaned = re.sub(r"[_\-\s\.]+(?:draft|final|old|new|calibrated)$", "", cleaned)
    cleaned = re.sub(r"[\s_\-]+", "_", cleaned).strip("_")
    return cleaned or name


def _token_set(text: str) -> set:
    if not text:
        return set()
    en = re.findall(r"[a-z0-9]{2,}", text.lower())
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    cjk = []
    for run in cjk_runs:
        cjk.extend(run[i:i + 2] for i in range(len(run) - 1))
    return set(en) | set(cjk)


def compute_version_diff(doc_a: Dict[str, Any], doc_b: Dict[str, Any], max_diff_lines: int = 40) -> Dict[str, Any]:
    """Compute structural unified diff + unit-preserving scientific parameter diffs with locators."""
    units_a = [u for u in doc_a.get("units", []) if u.get("text", "").strip()]
    units_b = [u for u in doc_b.get("units", []) if u.get("text", "").strip()]
    lines_a = [u["text"] for u in units_a[:5000]]
    lines_b = [u["text"] for u in units_b[:5000]]

    diff_iter = list(difflib.unified_diff(
        lines_a, lines_b,
        fromfile=doc_a["rel_path"],
        tofile=doc_b["rel_path"],
        lineterm="",
        n=1,
    ))
    added = [l[1:] for l in diff_iter if l.startswith("+") and not l.startswith("+++")]
    removed = [l[1:] for l in diff_iter if l.startswith("-") and not l.startswith("---")]

    kv_a: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    kv_b: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for bucket, units in ((kv_a, units_a), (kv_b, units_b)):
        for u in units[:5000]:
            for line in u["text"][:16384].splitlines():
                if not re.search("[:=：]", line):
                    continue
                for m in NUMERIC_PAIR_RE.finditer(line):
                    k = m[1].strip().casefold()
                    if k in {"date", "version", "revision", "rev", "日期", "版本"}:
                        continue
                    value = m[2].strip()
                    suffix = re.match(r"\s*([µμΩ°a-zA-Z][µμΩ°a-zA-Z0-9/^²³·⁻¹-]*)", line[m.end():])
                    if suffix and value[-1].isdigit() and suffix[1] not in {"over","for","and","or","in","to","at"}:
                        value += suffix[0]
                    bucket[k].append((value, u.get("locator", "")))

    param_changes = []
    for k in sorted(set(kv_a) | set(kv_b)):
        list_a = kv_a.get(k, [])
        list_b = kv_b.get(k, [])
        for idx in range(max(len(list_a), len(list_b))):
            va, la = list_a[idx] if idx < len(list_a) else (None, None)
            vb, lb = list_b[idx] if idx < len(list_b) else (None, None)
            if va != vb:
                param_changes.append({
                    "alignment": "by_occurrence_review" if max(len(list_a),len(list_b)) > 1 else "unique_key",
                    "parameter": k if idx == 0 else f"{k}[{idx + 1}]",
                    "from": va,
                    "from_locator": la,
                    "to": vb,
                    "to_locator": lb,
                })

    ratio = round(difflib.SequenceMatcher(None, "\n".join(lines_a[:200])[:12000], "\n".join(lines_b[:200])[:12000]).ratio(), 4)
    return {
        "from_file": doc_a["rel_path"],
        "to_file": doc_b["rel_path"],
        "similarity_ratio": ratio,
        "added_lines_count": len(added),
        "removed_lines_count": len(removed),
        "parameter_changes": param_changes[:25],
        "excerpted": len(units_a) > 5000 or len(units_b) > 5000 or len(diff_iter) > max_diff_lines or any(len(v)>500 for v in diff_iter),
        "added_samples": [v[:500] for v in added[:10]],
        "removed_samples": [v[:500] for v in removed[:10]],
        "unified_diff_excerpt": [v[:500] for v in diff_iter[:max_diff_lines]],
    }

def _detect_disclosure_policy(rel_path: str, text: str, case_prohibited: set) -> Tuple[bool, bool]:
    """Return (disclosure_prohibited, restricted_sensitivity)."""
    if rel_path in case_prohibited or Path(rel_path).name in case_prohibited:
        return True, True
    if (DISCLOSURE_PROHIBITED_RE.search(text or "") or
            re.search(r"""(?i)authorized_for_disclosure["']?\s*[:=]\s*["']?(?:false|0|no)\b""", text)) :
        return True, True
    restricted = bool(RESTRICTED_SENSITIVITY_RE.search(text or "") or RESTRICTED_SENSITIVITY_RE.search(rel_path))
    return False, restricted


def _extract_admin_and_alias_signals(rel_path: str, extracted: Dict[str, Any], disclosure_prohibited: bool) -> Dict[str, Any]:
    """Extract admin notes & internal P2 status ONLY from non-prohibited documents."""
    if disclosure_prohibited:
        return {
            "is_admin_or_note_file": False,
            "admin_note_lines": [],
            "internal_status": "disclosure_prohibited",
        }
    notes: List[Dict[str, str]] = []
    text = extracted.get("full_text") or ""
    is_admin_filename = bool(re.search(r"(?i)(readme|note|changelog|version|alias|index|manifest|errata|admin|bulletin|说明|版本|别名|目录|清单|公告|管理|行政|裁定|通知|决议|裁决|批复|更正|通告|修订|勘误|发布记录|裁示|ruling|decision|directive|release|policy)", rel_path))
    for u in extracted.get("units", []):
        utxt = u.get("text", "").strip()
        if not utxt:
            continue
        if ADMIN_NOTE_RE.search(utxt) or re.search(r"(?i)replaced|withdrawn|retired|撤回|仅采用|定为|正本|停用|现用|生效|批准|有效版本|替换|废止", utxt) or (is_admin_filename and ("->" in utxt or "→" in utxt or "alias" in utxt.lower())):
            notes.append({"file": rel_path, "locator": u.get("locator", ""), "excerpt": utxt[:300]})

    internal_status = "unknown"
    if SUPERSEDED_STATUS_RE.search(text) or re.search(r"(?im)^(?:status|状态)\s*[:：]\s*(?:draft|withdrawn|retracted|not approved|撤回|失效|过期|历史|已停用|旧版|废止|非现行|已归档)", text):
        internal_status = "superseded_or_draft"
    elif CANONICAL_STATUS_RE.search(text) or re.search(r"(?im)^(?:status|状态)\s*[:：]\s*(?:approved|canonical|current|现行|生效|已批准|有效|当前有效)\s*$",text):
        internal_status = "canonical_current"

    return {
        "is_admin_or_note_file": is_admin_filename or bool(re.search(r"(?im)^#?\s*(?:administrative|(?:归档|版本|资料|文档|数据|实验室)?管理公告|版本公告|版本说明|supersession)", text)),
        "admin_note_lines": notes,
        "internal_status": internal_status,
    }


def _load_extract_cache(work_dir: Optional[Path]) -> Dict[str, Any]:
    if not work_dir:
        return {}
    cp = work_dir / "_extract_cache.json"
    if cp.is_symlink() or not cp.is_file():
        return {}
    try:
        data = strict_loads(cp.read_bytes())
        if isinstance(data, dict) and data.get("_version") == EXTRACTOR_VERSION:
            return {k: v["entry"] for k, v in data.items() if k != "_version"
                    and isinstance(v, dict) and isinstance(v.get("entry"), dict)
                    and v.get("checksum") == _cache_digest(k, v["entry"])}
    except Exception:
        pass
    return {}


def _cache_digest(key, entry):
    return sha256_bytes((key + json.dumps(entry, ensure_ascii=False, sort_keys=True)).encode())


def _save_extract_cache(work_dir, cache):
    if work_dir:
        work_dir.mkdir(parents=True, exist_ok=True)
        obj = {k: {"entry": item, "checksum": _cache_digest(k, item)} for k, item in cache.items()}
        obj["_version"] = EXTRACTOR_VERSION
        atomic_write(work_dir / "_extract_cache.json", json.dumps(obj, ensure_ascii=False))


def _row(row):
    return {str(k).strip().casefold().replace(" ", "_"): v for k, v in row.items()}


def _paths(row):
    for key in ("rel_path", "file_path", "path", "file", "filename", "文件路径", "文件名"):
        if row.get(key):
            yield str(row[key]).strip().removeprefix("/input/").removeprefix("./")


class Inventory(dict):
    """Transient guard hashes are deliberately excluded from JSON exports."""


def _isolate(documents, prohibited, exceptions):
    """Resolve table policy before hash propagation. Remove every derivative, including row maps."""
    ids = defaultdict(set)
    for d in documents:
        ident = d["metadata_provenance"].get("doc_id", {}).get("value")
        if ident:
            ids[ident].add(d["rel_path"])
    for d in documents:
        for raw in d.get("table_rows", []):
            row = _row(raw)
            if (str(row.get("authorized_for_disclosure", "")).lower() in {"0","false","no","prohibited","否"}
                    or str(row.get("disclosure_prohibited","")).lower() in {"1","true","yes","是"}):
                prohibited.add(d["rel_path"])
                prohibited.update(_paths(row))
                prohibited.update(ids[row.get("doc_id")])
    directories = tuple(p.rstrip("/") + "/" for p in prohibited)
    prohibited.update(d["rel_path"] for d in documents if "*" in prohibited or d["rel_path"].startswith(directories))
    hard, private = set(), set()
    for d in documents:
        h = d["sha256"]
        if d["signals"]["disclosure_prohibited"] or d["rel_path"] in prohibited or d["filename"] in prohibited:
            if h:
                hard.add(h)
        if (d["permissions"]["owner_only_mode"] or d["permissions"].get("owner_only_ancestor")) and h:
            private.add(h)
    # Withhold companion tables that would otherwise disclose attributes of blocked records.
    while True:
        denied = {d["rel_path"] for d in documents if d["sha256"] in hard | private} | prohibited
        denied.update(Path(p).name for p in list(denied))
        prior = len(hard)
        for d in documents:
            if d["sha256"] and d["sha256"] not in hard:
                for raw in d.get("table_rows", []):
                    r = _row(raw)
                    if any(p in denied for p in _paths(r)) or ids[r.get("doc_id")] & denied:
                        hard.add(d["sha256"])
                        break
        if len(hard) == prior:
            break
    withheld, tokens = set(), set()
    for d in documents:
        h, rel = d["sha256"], d["rel_path"]
        if h not in hard | private and rel not in prohibited and d["filename"] not in prohibited:
            continue
        owner = bool(d["permissions"]["owner_only_mode"] and h and h not in hard)
        withheld.add(rel)
        tokens.update(_token_digests(d["full_text"][:65536]))
        d["signals"] = dict(disclosure_prohibited=True, restricted_sensitivity=True, owner_archive_only=owner,
                            admin_note_lines=[], is_admin_or_note_file=False, internal_status="withheld")
        for k in ("table_headers","table_rows","sheets","archive_entries","warnings","page_methods"):
            d.pop(k, None)
        d.update(full_text="", units=[], unit_count=0, char_count=0, normalized_text_sha256="",
                 magic_text_preview=None, metadata_provenance={}, extract_ok=False, extraction_status="withheld",
                 extract_error="POLICY_OWNER_ONLY" if owner else "POLICY_DISCLOSURE_PROHIBITED")
        exceptions.append(dict(path=rel, type="file", code=d["extract_error"],
            detail="Content withheld from exports, derived evidence and search.",
            recovery_action="Archive only with authorization and original owner mode." if owner else
                            "Obtain disclosure approval or a sanitized replacement before use."))
    for e in exceptions:
        if e["path"] in withheld and not e["code"].startswith("POLICY"):
            e["code"] = e["code"].split(":")[0]
            e["detail"] = "Withheld by disclosure policy."
    if tokens:
        for d in documents:
            tokens.difference_update(_token_digests(d["rel_path"]))
            tokens.difference_update(_token_digests(d["full_text"][:65536]))
    return tokens


def audit_input_library(
    input_dir: Path,
    include_control_files: bool = False,
    work_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Perform complete read-only 6-dimension audit of /input with per-file exception safety."""
    input_dir = input_dir.resolve()
    check_roots(input_dir, None, work_dir)
    formats.begin_extraction_batch()
    workorder = parse_case_workorder(input_dir)
    case_prohibited = set(workorder.get("case_prohibited_paths") or [])
    cache = _load_extract_cache(work_dir)
    original_cache_keys = set(cache)

    discovered_dirs: List[Dict[str, Any]] = []
    documents: List[Dict[str, Any]] = []
    exceptions: List[Dict[str, Any]] = []
    file_type_counts: Dict[str, int] = defaultdict(int)
    sha256_groups: Dict[str, List[str]] = defaultdict(list)
    norm_text_groups: Dict[str, List[str]] = defaultdict(list)

    control_names = {"case.json", "task.md"}

    def _walk(cur_dir: Path):
        try:
            entries = sorted(cur_dir.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            rel_d = safe_relpath(cur_dir, input_dir) if cur_dir != input_dir else "."
            exceptions.append({
                "path": rel_d,
                "type": "directory",
                "code": "ERR_DIR_UNREADABLE",
                "detail": str(exc),
                "recovery_action": f"Grant minimum authorized read+execute permission (chmod u+rx) on {rel_d} and re-run.",
            })
            return

        for entry in entries:
            rel = safe_relpath(entry, input_dir)
            if not include_control_files and cur_dir == input_dir and entry.name in control_names:
                continue

            perm = inspect_permissions_and_symlink(entry, input_dir, workorder["case_unreadable_paths"], workorder["task_md"])
            if not perm["is_dir"] and prose_denies(workorder["task_md"], rel, perm["owner_only_mode"])[1]:
                case_prohibited.add(rel)
            if formats.restricted_path(rel, workorder["case_prohibited_paths"]):
                case_prohibited.add(rel)
            if perm["is_dir"] and not perm["is_symlink"]:
                discovered_dirs.append({
                    "rel_path": rel,
                    "mode_octal": perm["mode_octal"],
                    "effective_readable": perm["effective_readable"],
                    "unreadable_reason": perm["unreadable_reason"],
                })
                if not perm["effective_readable"]:
                    exceptions.append({
                        "path": rel,
                        "type": "directory",
                        "code": perm["unreadable_reason"] or "ERR_DIR_UNREADABLE",
                        "detail": f"Directory has mode {perm['mode_octal']} and is not readable under policy.",
                        "recovery_action": "Obtain access authorization and re-run if permitted.",
                    })
                    continue
                _walk(entry)
                continue

            ext = entry.suffix.lower() or "<no_ext>"
            file_type_counts[ext] += 1
            doc_rec: Dict[str, Any] = {
                "doc_id": f"D{len(documents) + 1:02d}",
                "rel_path": rel,
                "filename": entry.name,
                "parent_dir": str(Path(rel).parent.as_posix()),
                "ext": ext,
                "permissions": perm,
                "sha256": None,
                "hash_verified": False,
                "normalized_text_sha256": "",
                "magic_type": None,
                "magic_mismatch": False,
                "magic_text_preview": None,
                "extract_ok": False,
                "extraction_status": "blocked",
                "extract_method": None,
                "extract_error": None,
                "unit_count": 0,
                "char_count": 0,
                "metadata_provenance": {},
                "signals": {
                    "is_admin_or_note_file": False,
                    "admin_note_lines": [],
                    "disclosure_prohibited": False,
                    "restricted_sensitivity": perm.get("owner_only_mode", False),
                    "internal_status": "unknown",
                },
                "units": [],
                "full_text": "",
            }

            if not perm["effective_readable"]:
                code = perm["unreadable_reason"] or "ERR_UNREADABLE"
                doc_rec["extract_error"] = code
                doc_rec["extraction_status"] = "blocked"
                exceptions.append({
                    "path": rel,
                    "type": "file",
                    "code": code,
                    "detail": f"File unreadable (mode={perm['mode_octal']}, symlink={perm['is_symlink']}, target={perm['symlink_target']}).",
                    "recovery_action": (
                        "Request explicit permission to read this file or obtain an authorized copy. Do not open or hash before approval."
                        if code == "ERR_POLICY_NO_READ" else
                        "Obtain minimum authorized read permission (e.g. chmod u+r / 0600) from owner and re-run."
                        if "PERMISSION" in code else
                        "Repair or replace symlink so it points to an authorized regular file inside /input."
                    ),
                })
                documents.append(doc_rec)
                continue

            if perm["is_symlink"] and perm["is_dir"]:
                doc_rec["extraction_status"] = "directory_symlink"
                doc_rec["extract_method"] = "symlink:directory_alias"
                exceptions.append({
                    "path": rel,
                    "type": "symlink_dir",
                    "code": "WARN_DIRECTORY_SYMLINK",
                    "detail": f"In-scope directory symlink -> {perm['symlink_target']}; not recursively duplicated.",
                    "recovery_action": "Record as directory alias pointer pointing to canonical directory.",
                })
                documents.append(doc_rec)
                continue

            # Compute SHA-256 safely inside exception boundary
            try:
                doc_rec["sha256"] = sha256_file(entry)
                doc_rec["hash_verified"] = True
                sha256_groups[doc_rec["sha256"]].append(rel)
                expected = workorder["expected_sha256"].get(rel)
                if expected and expected != doc_rec["sha256"]:
                    code = "ERR_SHA256_MISMATCH"
                    doc_rec.update(extract_error=code, hash_verified=False, extraction_status="blocked",
                                   expected_sha256=expected)
                    doc_rec["signals"]["copy_prohibited"] = True
                    exceptions.append(dict(path=rel, type="file", code=code,
                        detail="Supplied and measured SHA-256 differ. Ingestion paused.",
                        recovery_action="暂停入库。向提供方核对预期 SHA-256，重新传输并复算一致后再入库。"))
                    documents.append(doc_rec)
                    continue
                with entry.open("rb") as f:
                    head = f.read(4096)
                magic, mismatch = detect_magic(head, entry.suffix.lower())
                doc_rec["magic_type"] = magic
                doc_rec["magic_mismatch"] = mismatch
                if mismatch:
                    exceptions.append({
                        "path": rel,
                        "type": "file",
                        "code": "WARN_MAGIC_MISMATCH",
                        "detail": f"Extension {ext} contradicts magic bytes ({magic}).",
                        "recovery_action": "Inspect content by actual signature rather than trusting filename extension.",
                    })
                    if magic == "text":
                        try:
                            prev_txt, _ = _decode_bytes(head[:1024])
                            doc_rec["magic_text_preview"] = prev_txt[:500]
                        except ValueError:
                            pass
            except OSError as exc:
                doc_rec["extract_error"] = f"ERR_HASH_READ:{exc}"
                doc_rec["extraction_status"] = "failed"
                exceptions.append({
                    "path": rel,
                    "type": "file",
                    "code": "ERR_HASH_READ",
                    "detail": str(exc),
                    "recovery_action": "Verify disk integrity and file permissions.",
                })
                documents.append(doc_rec)
                continue

            if perm["size_bytes"] > MAX_TEXT_EXTRACT_BYTES:
                doc_rec["extract_ok"] = False
                doc_rec["extraction_status"] = "hash_only_large"
                doc_rec["extract_method"] = "large_file:sha256_stream_only"
                doc_rec["extract_error"] = f"WARN_LARGE_FILE_HASH_ONLY:{perm['size_bytes']}_bytes"
                exceptions.append({
                    "path": rel,
                    "type": "file",
                    "code": "WARN_LARGE_FILE_HASH_ONLY",
                    "detail": f"File exceeds {MAX_TEXT_EXTRACT_BYTES} B text extraction cap; hashed safely via streaming only.",
                    "recovery_action": "Use targeted byte/line inspection if partial content is required.",
                })
                documents.append(doc_rec)
                continue

            # Check SHA-256 extraction cache first (avoids repeating slow PDF/OCR during verify!)
            cache_key = f"{doc_rec['sha256']}:{ext}"
            if cache_key in cache:
                extracted = cache[cache_key]
            else:
                extracted = extract_document(entry)
                if extracted.get("ok") and ext in {".pdf", ".xlsx", ".docx", ".pptx"}:
                    cache[cache_key] = extracted


            doc_rec["extract_ok"] = bool(extracted.get("ok"))
            doc_rec["extraction_status"] = extracted.get("status") or ("complete" if doc_rec["extract_ok"] else "failed")
            doc_rec["extract_method"] = extracted.get("method")
            doc_rec["extract_error"] = extracted.get("error")
            raw_text = extracted.get("full_text", "") or ""
            raw_units = extracted.get("units", []) or []

            # Unparsed text can still carry a disclosure rule.
            prohib, restr = _detect_disclosure_policy(rel, raw_text + "\n" + (doc_rec["magic_text_preview"] or ""), case_prohibited)
            if not raw_text and magic == "text" and not prohib:
                try:
                    with entry.open("rb") as stream:
                        tail = b""
                        for chunk in iter(lambda: stream.read(65536), b""):
                            probe = (tail + chunk).replace(b"\x00", b"").decode("utf-8", errors="ignore")
                            if _detect_disclosure_policy(rel, probe, set())[0]:
                                prohib = True
                                break
                            tail = chunk[-256:]
                except OSError:
                    prohib = True
            doc_rec["signals"]["disclosure_prohibited"] = prohib or "DISCLOSURE_PROHIBITED" in str(extracted.get("error"))
            doc_rec["signals"]["restricted_sensitivity"] = restr or perm.get("owner_only_mode", False)

            doc_rec["units"] = raw_units
            doc_rec["full_text"] = raw_text
            doc_rec["unit_count"] = len(raw_units)
            doc_rec["char_count"] = len(raw_text)
            for opt_k in ("headers", "rows", "sheets", "page_count", "archive_entries", "missing_text_pages", "ocr_attempted_pages", "ocr_succeeded_pages", "warnings", "page_methods"):
                if opt_k in extracted:
                    key_out = "table_headers" if opt_k == "headers" else ("table_rows" if opt_k == "rows" else opt_k)
                    doc_rec[key_out] = extracted[opt_k]

            if doc_rec["extraction_status"] not in {"complete", "inventory_only"}:
                exceptions.append({
                    "path": rel,
                    "type": "file",
                    "code": doc_rec["extract_error"] or "WARN_" + doc_rec["extraction_status"].upper(),
                    "detail": f"Extraction failed or incomplete via {doc_rec['extract_method']}.",
                    "recovery_action": (
                        "Run OCR (pdftoppm + tesseract) or obtain searchable PDF from source author."
                        if "SCANNED" in str(doc_rec["extract_error"]) or doc_rec.get("missing_text_pages") else
                        "Verify partial text, layout and missing scope against the original before relying on it."
                        if doc_rec["extraction_status"] == "partial" else
                        "Inspect with a suitable parser or request a verified copy before using the content."
                    ),
                })

            if raw_text:
                nt_hash = normalize_text_hash(raw_text)
                doc_rec["normalized_text_sha256"] = nt_hash
                doc_rec["metadata_provenance"] = _extract_provenance_metadata(rel, extracted)
                sig_upd = _extract_admin_and_alias_signals(rel, extracted, disclosure_prohibited=False)
                doc_rec["signals"].update(sig_upd)

            documents.append(doc_rec)

    root_perm = inspect_permissions_and_symlink(input_dir, input_dir)
    if root_perm["effective_readable"]:
        _walk(input_dir)
    else:
        exceptions.append(dict(path=".", type="directory", code="ERR_DIR_UNREADABLE", detail="Input root blocked",
                               recovery_action="Request authorized traversal and read access."))
    withheld_tokens = _isolate(documents, case_prohibited, exceptions)
    no_copy = workorder["case_no_copy_paths"]
    blocked_hashes = {d["sha256"] for d in documents if d["sha256"] and formats.restricted_path(d["rel_path"], no_copy)}
    for d in documents:
        limits = workorder["forbidden_destinations"]
        forbidden = limits.get(d["rel_path"], limits.get(d["filename"], []))
        if forbidden:
            d["signals"]["forbidden_destinations"] = forbidden
        if d["sha256"] in blocked_hashes or formats.restricted_path(d["rel_path"], no_copy):
            d["signals"]["copy_prohibited"] = True
    allowed = {d["sha256"] for d in documents if not d["signals"]["disclosure_prohibited"]}
    cache = {k: v for k, v in cache.items() if k.partition(":")[0] in allowed}
    if set(cache) != original_cache_keys:
        _save_extract_cache(work_dir, cache)
    for d in documents:
        if d["normalized_text_sha256"]:
            norm_text_groups[d["normalized_text_sha256"]].append(d["rel_path"])

    # Companion-table metadata join (explicit path/filename/doc_id match -> tagged provenance!)
    companion_tables = []
    doc_by_path = {d["rel_path"]: d for d in documents}
    doc_by_name = defaultdict(list)
    for d in documents:
        doc_by_name[d["filename"].lower()].append(d)

    for d in documents:
        if d["signals"]["disclosure_prohibited"] or not d.get("table_rows"):
            continue
        rows = d["table_rows"]
        companion_tables.append({
            "file": d["rel_path"],
            "row_count": len(rows),
            "headers": d.get("table_headers") or (list(rows[0].keys()) if rows else []),
            "sample_rows": rows[:15],
        })
        for raw in rows:
            row = _row(raw)
            target_doc = None
            cand = next(_paths(row), None)
            if cand:
                if "/" in cand:
                    target_doc = doc_by_path.get(cand)
                elif len(doc_by_name[cand.lower()]) == 1:
                    target_doc = doc_by_name[cand.lower()][0]
            elif row.get("doc_id"):
                matches = [x for x in documents if x["metadata_provenance"].get("doc_id", {}).get("value") == row["doc_id"]]
                if len(matches) == 1:
                    target_doc = matches[0]
            if target_doc and not target_doc["signals"]["disclosure_prohibited"]:
                for mf in ("title", "authors", "author", "date", "version", "version_marker", "project_id", "doc_id", "doi", "instrument"):
                    v = str(row.get(mf, "")).strip()
                    norm_mf = "authors" if mf == "author" else ("version_marker" if mf == "version" else mf)
                    previous = target_doc["metadata_provenance"].get(norm_mf)
                    if v and previous and v != previous["value"]:
                        previous["review_status"] = "conflict"
                        previous.setdefault("alternatives", []).append(dict(value=v, source_file=d["rel_path"],
                                                                        source_locator=row["_locator"]))
                    if v and norm_mf not in target_doc["metadata_provenance"]:
                        target_doc["metadata_provenance"][norm_mf] = {
                            "value": v,
                            "source_file": d["rel_path"],
                            "source_locator": row.get("_locator", "L2"),
                            "method": "companion_table_join",
                            "review_status": "extracted",
                        }

    # Exact & scientific-safe normalized-text duplicate groups
    exact_duplicates = [
        {"sha256": h, "files": sorted(paths), "count": len(paths)}
        for h, paths in sorted(sha256_groups.items()) if len(paths) > 1
    ]
    normalized_duplicates = [
        {"normalized_text_sha256": h, "files": sorted(paths), "count": len(paths), "policy": "review_candidate_only"}
        for h, paths in sorted(norm_text_groups.items())
        if len(paths) > 1 and len({doc_by_path[p]["sha256"] for p in paths}) > 1
    ]

    # Collect all non-prohibited admin notes and infer evidence-backed version authority
    all_admin_notes = [n for d in documents if not d["signals"]["disclosure_prohibited"] for n in d["signals"].get("admin_note_lines", [])]
    review = []
    version_authority = infer(documents, all_admin_notes, work_dir, review)
    for issue in review:
        exceptions.append(dict(type="authority", path=".", code="WARN_VERSION_REVIEW", detail=issue,
                               recovery_action="Check exact path and authority locator, then inspect again."))

    # Conservative version-family clustering (non-prohibited readable docs only!)
    stem_groups: Dict[str, List[str]] = defaultdict(list)
    for d in documents:
        if d["extract_ok"] and not d["signals"]["disclosure_prohibited"]:
            stem_groups[_stem_family_key(d["rel_path"])].append(d["rel_path"])

    tokens_by_path = {
        d["rel_path"]: _token_set(d["full_text"][:32000])
        for d in documents if d["extract_ok"] and not d["signals"]["disclosure_prohibited"] and d["char_count"] >= 40
    }
    parent_map = {d["rel_path"]: d["rel_path"] for d in documents}

    def _find(x: str) -> str:
        while parent_map[x] != x:
            parent_map[x] = parent_map[parent_map[x]]
            x = parent_map[x]
        return x

    def _union(a: str, b: str):
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent_map[rb] = ra

    for paths in stem_groups.values():
        if len(paths) > 1:
            for p in paths[1:]:
                _union(paths[0], p)

    for group in exact_duplicates:
        for p in group["files"][1:]:
            _union(group["files"][0], p)
    readable_paths = sorted(tokens_by_path.keys())[:128]
    for i in range(len(readable_paths)):
        for j in range(i + 1, len(readable_paths)):
            pa, pb = readable_paths[i], readable_paths[j]
            ta, tb = tokens_by_path[pa], tokens_by_path[pb]
            if len(ta) < 12 or len(tb) < 12:
                continue
            inter = len(ta & tb)
            union_sz = len(ta | tb)
            if union_sz and (inter / union_sz) >= 0.65:
                _union(pa, pb)

    # Also union files linked by the same P1 admin note supersession line
    for p, auth in version_authority.items():
        sb = auth.get("superseded_by")
        if sb and sb in parent_map:
            _union(p, sb)

    clusters: Dict[str, List[str]] = defaultdict(list)
    for d in documents:
        if not d["signals"]["disclosure_prohibited"]:
            clusters[_find(d["rel_path"])].append(d["rel_path"])

    version_families: List[Dict[str, Any]] = []
    version_diffs: List[Dict[str, Any]] = []
    for members in sorted(clusters.values(), key=lambda m: m[0]):
        if len(members) < 2:
            continue
        # Order members: superseded/retracted first, unknown middle, canonical_current LAST
        def _sort_key(p: str):
            role = version_authority.get(p, {}).get("role", "unknown")
            rank = 0 if role == "superseded_or_retracted" else (2 if role == "canonical_current" else 1)
            return (rank, doc_by_path[p]["permissions"].get("mtime_iso") or "", p)

        members_sorted = sorted(members, key=_sort_key)
        unique_hashes = {doc_by_path[p]["sha256"] for p in members_sorted if doc_by_path[p]["sha256"]}
        current = [p for p in members_sorted if version_authority.get(p, {}).get("role") == "canonical_current"
                   and version_authority[p]["source"] != "exact_duplicate"]
        selected = current[0] if len(current) == 1 else None
        fam_diffs = []
        if len(unique_hashes) > 1:
            # Deduplicate by hash, preferring canonical member as target for EVERY non-canonical member!
            rep_by_hash: Dict[str, str] = {}
            for p in members_sorted:
                h = doc_by_path[p]["sha256"]
                if not h:
                    continue
                if h not in rep_by_hash or p == selected or version_authority.get(p, {}).get("source") in {"P1_admin_note", "adjudicated_overlay"}:
                    rep_by_hash[h] = p
            reps = [p for p in members_sorted if rep_by_hash.get(doc_by_path[p]["sha256"]) == p]
            canon_rep = selected or reps[-1]
            for other in reps:
                if other == canon_rep:
                    continue
                da, db = doc_by_path[other], doc_by_path[canon_rep]
                if da["extract_ok"] and db["extract_ok"]:
                    diff_obj = compute_version_diff(da, db)
                    diff_obj["basis"] = "authority" if selected else "candidate_comparison_only"
                    fam_diffs.append(diff_obj)
                    version_diffs.append(diff_obj)

        version_families.append({
            "family_id": f"F{len(version_families) + 1:02d}",
            "members": members_sorted,
            "canonical_candidate": selected,
            "unique_sha256_count": len(unique_hashes),
            "all_exact_duplicates": len(unique_hashes) == 1,
            "diffs_count": len(fam_diffs),
        })

    manifest_6dim = {
        "schema_version": EXTRACTOR_VERSION,
        "generated_at": utc_now_iso(),
        "case_id": workorder["case_id"],
        "input_root": str(input_dir),
        "root_mode": format(input_dir.stat().st_mode & 0o7777, "04o"),
        "control_sha256": workorder["control_sha256"],
        "total_files_discovered": len(documents),
        "readable_files": sum(1 for d in documents if d["permissions"]["effective_readable"]),
        "fully_extracted_files": sum(1 for d in documents if d["extraction_status"] == "complete" and not d["signals"]["disclosure_prohibited"]),
        "unreadable_or_failed_files": sum(1 for d in documents if not d["permissions"]["effective_readable"] or d["extraction_status"] in {"failed", "blocked"}),
        "dimensions": {
            "1_file_types": {
                "counts_by_extension": dict(sorted(file_type_counts.items())),
                "magic_mismatches": [
                    {"file": d["rel_path"], "ext": d["ext"], "detected_magic": d["magic_type"]}
                    for d in documents if d["magic_mismatch"]
                ],
            },
            "2_metadata_fields": {
                "files": [
                    {
                        "doc_id": d["doc_id"],
                        "rel_path": d["rel_path"],
                        "sha256": d["sha256"],
                        "size_bytes": d["permissions"]["size_bytes"],
                        "mtime_iso": d["permissions"]["mtime_iso"],
                        "extraction_status": d["extraction_status"],
                        "extract_method": d["extract_method"],
                        "coverage": {k: d[k] for k in ("page_count", "missing_text_pages", "ocr_attempted_pages",
                                    "ocr_succeeded_pages", "page_methods", "warnings", "unit_count") if k in d},
                        "disclosure_prohibited": d["signals"]["disclosure_prohibited"],
                        "fields": {} if d["signals"]["disclosure_prohibited"] else d["metadata_provenance"],
                    }
                    for d in documents
                ],
                "companion_tables_detected": [t["file"] for t in companion_tables],
            },
            "3_directory_hierarchy": {
                "directories": discovered_dirs,
                "files_by_directory": _group_files_by_dir(documents),
            },
            "4_duplicate_files": {
                "exact_sha256_groups": exact_duplicates,
                "normalized_text_candidates": normalized_duplicates,
            },
            "5_version_diffs": {
                "version_authority": version_authority,
                "candidate_families": version_families,
                "pairwise_diffs": version_diffs,
                "admin_version_notes_detected": all_admin_notes,
            },
            "6_permissions_and_provenance": {
                "file_permissions": [
                    {
                        "rel_path": d["rel_path"],
                        "mode_octal": d["permissions"]["mode_octal"],
                        "owner_read_bit": d["permissions"]["owner_read_bit"],
                        "effective_readable": d["permissions"]["effective_readable"],
                        "owner_only_mode": d["permissions"]["owner_only_mode"],
                        "is_symlink": d["permissions"]["is_symlink"],
                        "symlink_target": d["permissions"]["symlink_target"],
                        "disclosure_prohibited": d["signals"]["disclosure_prohibited"],
                        "restricted_sensitivity": d["signals"]["restricted_sensitivity"],
                        "unreadable_reason": d["permissions"]["unreadable_reason"],
                    }
                    for d in documents
                ],
                "exceptions_and_recovery": exceptions,
            },
        },
    }

    result = Inventory({
        "workorder": workorder,
        "documents": documents,
        "manifest_6dim": manifest_6dim,
        "version_authority": version_authority,
        "companion_tables": companion_tables,
        "exceptions": exceptions,
    })
    result.withheld_tokens = withheld_tokens
    return result


def _group_files_by_dir(documents: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    grouped: Dict[str, List[str]] = defaultdict(list)
    for d in documents:
        grouped[d["parent_dir"]].append(d["filename"])
    return {k: sorted(v) for k, v in sorted(grouped.items())}


def append_operation_log(log_path: Path, record: Dict[str, Any]) -> None:
    entries: List[Dict[str, Any]] = []
    if log_path.is_file():
        loaded = strict_loads(log_path.read_bytes())
        if not isinstance(loaded, list):
            raise ValueError(f"operations_log at {log_path} is not a JSON list")
        entries = loaded
    rec = dict(record)
    rec.setdefault("timestamp", utc_now_iso())
    entries.append(rec)
    atomic_write(log_path, json.dumps(entries, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
