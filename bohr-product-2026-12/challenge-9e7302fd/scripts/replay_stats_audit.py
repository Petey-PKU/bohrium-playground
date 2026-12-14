#!/usr/bin/env python3
"""Standalone Zero-Dependency Input-Bound Third-Party Replay Verifier (v3.1)
for methods-stats-auditor (challenge-9e7302fd).

v3.1 hardening:
1. Requires non-empty `SHA256SUMS.txt` covering the COMPLETE set of manifest output files,
   `audit_manifest.json`, `verification_report.json`, and `result.json` (truncated/empty sums FAIL).
2. Requires `verification_report.json` to exist, pass SHA-256 verification, AND have `overall_pass == true`
   (a failed seal can NEVER pass replay!).
3. Requires live input directory verification (uses `--input-dir` or recorded path; missing dir FAILS),
   detecting missing, modified, AND unexpectedly added `/input` files (`INPUT_TAMPER_OR_DRIFT` / `INPUT_UNEXPECTED_FILE`).
4. Shares UTF-8/GB18030 decoding cascade and boundary-safe, operator-preserving `_verify_quote`
   with `review_common.py` (blocks `0.27` vs `-0.27`, `p=.01` vs `p=.019`, `HR>=1.0` vs `HR<=1.0`).
5. Confines all cited `source_file` paths inside `input_dir` and requires >=1 live-verified quote
   per `confirmed_numeric_or_method_error`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Set, Tuple
import xml.etree.ElementTree as ET
import zipfile


PLACEHOLDER_PATTERNS = [
    re.compile(r"\bTODO\b", re.IGNORECASE),
    re.compile(r"\bFIXME\b", re.IGNORECASE),
    re.compile(r"\bTBD\b", re.IGNORECASE),
    re.compile(r"Early honest checkpoint after Step 1\b", re.IGNORECASE),
    re.compile(r"Full methodological review is in progress\b", re.IGNORECASE),
    re.compile(r"Provisional Stage 1\b", re.IGNORECASE),
    re.compile(r"Confirm in Stage 2\b", re.IGNORECASE),
    re.compile(r"awaiting Stage 2\b", re.IGNORECASE),
    re.compile(r"Pending Stage 3\b", re.IGNORECASE),
]


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _decode_bytes_cascade(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def _pdf_clean_text(s: str, keep_line_hyphen: bool = False) -> str:
    s = s.replace("\xad", "").replace("\u00a0", " ").replace("\u2009", " ").replace("\u202f", " ")
    for lig, rep in (("\ufb01", "fi"), ("\ufb02", "fl"), ("\ufb03", "ffi"), ("\ufb04", "ffl"), ("\ufb00", "ff")):
        s = s.replace(lig, rep)
    if not keep_line_hyphen:
        s = re.sub(r"([A-Za-z])-\s*\n\s*([A-Za-z])", r"\1\2", s)
    else:
        s = re.sub(r"([A-Za-z])-\s*\n\s*([A-Za-z])", r"\1-\2", s)
    for ch, rep in (
        ("−", "-"), ("–", "-"), ("—", "-"),
        ("≤", "<="), ("≥", ">="), ("≠", "!="),
        ("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'"),
    ):
        s = s.replace(ch, rep)
    s = re.sub(r"([=<>:(,\s])-\s*\n\s*(\d)", r"\1-\2", s)
    return re.sub(r"\s+", " ", s.lower()).strip()


def _boundary_safe_find(needle: str, haystack: str) -> bool:
    if not needle:
        return False
    starts_num = needle[0] in "0123456789."
    ends_num = needle[-1] in "0123456789"
    pos = 0
    while True:
        idx = haystack.find(needle, pos)
        if idx == -1:
            return False
        ok = True
        if starts_num and idx > 0:
            prev = haystack[idx - 1]
            if prev in "0123456789.":
                ok = False
            else:
                j = idx - 1
                while j > 0 and haystack[j] == " ":
                    j -= 1
                if haystack[j] == "-":
                    before_minus = haystack[j - 1] if j >= 1 else " "
                    if before_minus in " =<>:(,;[{\t\n":
                        ok = False
        end_idx = idx + len(needle)
        if ok and ends_num and end_idx < len(haystack):
            nxt = haystack[end_idx]
            if nxt in "0123456789":
                ok = False
            elif nxt == "." and end_idx + 1 < len(haystack) and haystack[end_idx + 1].isdigit():
                ok = False
            elif nxt in "eE" and re.match(r"^[eE][+-]?\d", haystack[end_idx:end_idx + 5]):
                ok = False
            elif re.match(r"^\s*[×xX*·]\s*10", haystack[end_idx:end_idx + 12]):
                ok = False
        if ok:
            return True
        pos = idx + 1


def _operator_safe_tokens(s: str) -> str:
    t = s.replace("<=", " __le__ ").replace(">=", " __ge__ ").replace("!=", " __ne__ ")
    t = t.replace("<", " __lt__ ").replace(">", " __gt__ ").replace("=", " __eq__ ")
    t = t.replace("×", " x ").replace("·", " x ")
    t = re.sub(r"[^a-z0-9\u4e00-\u9fff._%+/-]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _verify_quote(quote: str, source_text: str) -> bool:
    raw_q = str(quote or "").strip()
    if len(re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "", raw_q)) < 3:
        return False
    for keep_h in (False, True):
        q = _pdf_clean_text(raw_q, keep_line_hyphen=keep_h)
        s = _pdf_clean_text(source_text, keep_line_hyphen=keep_h)
        if _boundary_safe_find(q, s):
            return True
        qa = _operator_safe_tokens(q)
        sa = _operator_safe_tokens(s)
        if len(qa) >= 6 and _boundary_safe_find(qa, sa):
            return True
    return False


def _read_source_text(path: pathlib.Path) -> Optional[str]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        for mod in ("fitz", "pypdf"):
            try:
                if mod == "fitz":
                    import fitz  # type: ignore
                    doc = fitz.open(str(path))
                    txt = "\n\n".join((p.get_text("text") or "") for p in doc)
                    doc.close()
                    return txt
                else:
                    import pypdf  # type: ignore
                    reader = pypdf.PdfReader(str(path))
                    return "\n\n".join((p.extract_text() or "") for p in reader.pages)
            except Exception:
                continue
        if shutil.which("pdftotext"):
            try:
                p = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=60)
                if p.returncode == 0 and p.stdout:
                    return p.stdout
            except Exception:
                pass
        # Pure-Python PDF fallback matching review_common._extract_pdf_pages (genuine PDF quote parity!)
        try:
            raw = path.read_bytes()
            if b"%%EOF" not in raw[-2048:] and b"endobj" not in raw:
                return None
            matches = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", raw)
            txt = "\n".join(
                m.decode("latin-1", errors="ignore").replace(r"\(", "(").replace(r"\)", ")")
                for m in matches
            )
            return txt if txt.strip() else None
        except Exception:
            return None
    if ext in (".docx", ".xlsx"):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = zf.namelist()
                if ext == ".docx" and "word/document.xml" in names:
                    root = ET.fromstring(zf.read("word/document.xml"))
                    return "\n".join(
                        "".join(n.text or "" for n in p.iter() if n.tag.endswith("}t"))
                        for p in root.iter() if p.tag.endswith("}p")
                    )
                if ext == ".xlsx":
                    shared: List[str] = []
                    if "xl/sharedStrings.xml" in names:
                        sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                        for si in sroot.iter():
                            if si.tag.endswith("}si"):
                                shared.append("".join(n.text or "" for n in si.iter() if n.tag.endswith("}t")))
                    lines = []
                    for sn in sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")):
                        sroot = ET.fromstring(zf.read(sn))
                        for row in sroot.iter():
                            if not row.tag.endswith("}row"):
                                continue
                            vals = []
                            for c in list(row):
                                if not c.tag.endswith("}c"):
                                    continue
                                ct = c.attrib.get("t", "")
                                ve = next((ch for ch in list(c) if ch.tag.endswith("}v")), None)
                                ie = next((ch for ch in list(c) if ch.tag.endswith("}is")), None)
                                if ct == "s" and ve is not None and (ve.text or "").isdigit():
                                    ii = int(ve.text)
                                    vals.append(shared[ii] if ii < len(shared) else "")
                                elif ct == "inlineStr" and ie is not None:
                                    vals.append("".join(n.text or "" for n in ie.iter() if n.tag.endswith("}t")))
                                elif ve is not None and ve.text is not None:
                                    vals.append(ve.text)
                            if any(v.strip() for v in vals):
                                lines.append(" | ".join(vals))
                    return "\n".join(lines)
        except Exception:
            return None
    try:
        return _decode_bytes_cascade(path.read_bytes())
    except Exception:
        return None


def _collect_evidence_dicts(obj: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if isinstance(obj, dict):
        has_src = any(k in obj for k in ("source_file", "file"))
        has_q = any(k in obj for k in ("verbatim_quote", "quote"))
        if has_q or (has_src and "locator" in obj):
            out.append(obj)
        for k, v in obj.items():
            if k != "statistical_verification":
                out.extend(_collect_evidence_dicts(v))
    elif isinstance(obj, list):
        for it in obj:
            out.extend(_collect_evidence_dicts(it))
    return out


def _collect_findings(obj: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if isinstance(obj, dict):
        if "finding_type" in obj:
            out.append(obj)
        for k, v in obj.items():
            if k != "statistical_verification":
                out.extend(_collect_findings(v))
    elif isinstance(obj, list):
        for it in obj:
            out.extend(_collect_findings(it))
    return out


def _has_placeholder(obj: Any) -> Optional[str]:
    if isinstance(obj, str):
        for p in PLACEHOLDER_PATTERNS:
            if p.search(obj):
                return obj[:80]
    elif isinstance(obj, list):
        for it in obj:
            hit = _has_placeholder(it)
            if hit:
                return hit
    elif isinstance(obj, dict):
        for v in obj.values():
            hit = _has_placeholder(v)
            if hit:
                return hit
    return None


def replay_verify(output_dir: pathlib.Path, input_dir: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    issues: List[str] = []
    checked_output = 0
    checked_input = 0

    # 1. Load & verify audit_manifest.json + verification_report.json
    manifest_p = output_dir / "audit_manifest.json"
    ver_p = output_dir / "verification_report.json"
    sums_p = output_dir / "SHA256SUMS.txt"

    if not manifest_p.is_file():
        issues.append("MISSING_AUDIT_MANIFEST")
        return {"replay_pass": False, "checked_output_files": 0, "checked_input_files": 0, "issues": issues}
    try:
        manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    except Exception as exc:
        issues.append(f"MALFORMED_AUDIT_MANIFEST:{exc}")
        return {"replay_pass": False, "checked_output_files": 0, "checked_input_files": 0, "issues": issues}

    if not manifest.get("verification_overall_pass"):
        issues.append("SEAL_NOT_PASSED_IN_MANIFEST")

    if not ver_p.is_file():
        issues.append("MISSING_VERIFICATION_REPORT")
    else:
        try:
            ver_obj = json.loads(ver_p.read_text(encoding="utf-8"))
            if not ver_obj.get("overall_pass"):
                issues.append("FAILED_VERIFICATION_REPORT")
        except Exception as exc:
            issues.append(f"MALFORMED_VERIFICATION_REPORT:{exc}")

    # 2. Verify SHA256SUMS.txt EXACT set equality against manifest & live output directory
    sums_map: Dict[str, str] = {}
    if not sums_p.is_file() or sums_p.stat().st_size == 0:
        issues.append("MISSING_OR_EMPTY_SHA256SUMS")
    else:
        for line in sums_p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            parts = s.split(None, 1)
            if len(parts) != 2:
                issues.append(f"MALFORMED_HASH_LINE:{s}")
                continue
            sums_map[parts[1].strip()] = parts[0]

    expected_outputs = dict(manifest.get("output_sha256") or {})
    if not expected_outputs:
        issues.append("EMPTY_MANIFEST_OUTPUT_HASHES")
    expected_sums_set = set(expected_outputs.keys()) | {"audit_manifest.json"}
    required_core = {"audit_manifest.json", "verification_report.json", "result.json", "statistical_verification_ledger.json"}
    for mf in sorted((expected_sums_set | required_core) - set(sums_map.keys())):
        issues.append(f"MISSING_FROM_SHA256SUMS:{mf}")
    for extra_sum in sorted(set(sums_map.keys()) - expected_sums_set):
        issues.append(f"SURPLUS_SHA256SUMS_ENTRY:{extra_sum}")
    actual_out_rels = {
        p.relative_to(output_dir).as_posix()
        for p in output_dir.rglob("*")
        if p.is_file() and p.relative_to(output_dir).as_posix() != "SHA256SUMS.txt"
    }
    for unhashed in sorted(actual_out_rels - expected_sums_set):
        issues.append(f"UNHASHED_OUTPUT_FILE:{unhashed}")

    for rel, exp_h in sorted(sums_map.items()):
        fp = output_dir / rel
        if not fp.is_file():
            issues.append(f"MISSING_OUTPUT_FILE:{rel}")
            continue
        checked_output += 1
        actual_h = _sha256(fp)
        if actual_h != exp_h:
            issues.append(f"OUTPUT_TAMPER_DETECTED:{rel}")
        if rel in expected_outputs and expected_outputs[rel] != exp_h:
            issues.append(f"MANIFEST_VS_SUMS_MISMATCH:{rel}")

    # 3. Enforce non-empty live input directory integrity (missing, modified, AND unexpectedly added files!)
    live_input_dir = input_dir or (pathlib.Path(manifest["input_dir_recorded"]) if manifest.get("input_dir_recorded") else None)
    recorded_inputs = manifest.get("input_sha256") or {}
    allowed_input_rels: Set[str] = set(recorded_inputs.keys())

    if not recorded_inputs:
        issues.append("EMPTY_INPUT_MANIFEST")
    if live_input_dir is None or not live_input_dir.is_dir():
        issues.append("MISSING_LIVE_INPUT_DIR")
    else:
        for rel, exp_sha in sorted(recorded_inputs.items()):
            tp = live_input_dir / rel
            if exp_sha is None:
                continue
            if not tp.is_file():
                issues.append(f"INPUT_MISSING:{rel}")
                continue
            checked_input += 1
            if _sha256(tp) != exp_sha:
                issues.append(f"INPUT_TAMPER_OR_DRIFT:{rel}")
        actual_rels = {p.relative_to(live_input_dir).as_posix() for p in live_input_dir.rglob("*") if p.is_file()}
        for added in sorted(actual_rels - allowed_input_rels):
            issues.append(f"INPUT_UNEXPECTED_FILE:{added}")

    # 4. Verify result.json, anti-placeholder, untouched checkpoint, contract snapshot, calibration & live quotes
    res_p = output_dir / "result.json"
    if not res_p.is_file():
        issues.append("MISSING_RESULT_JSON")
        return {"replay_pass": False, "checked_output_files": checked_output, "checked_input_files": checked_input, "issues": issues}

    if manifest.get("early_checkpoint_sha256") and _sha256(res_p) == manifest["early_checkpoint_sha256"]:
        issues.append("UNMODIFIED_STEP1_CHECKPOINT")

    try:
        res = json.loads(res_p.read_text(encoding="utf-8"))
    except Exception as exc:
        issues.append(f"MALFORMED_RESULT_JSON:{exc}")
        return {"replay_pass": False, "checked_output_files": checked_output, "checked_input_files": checked_input, "issues": issues}
    ph = _has_placeholder(res)
    if ph:
        issues.append(f"PLACEHOLDER_REMAINING:{ph}")

    snap = manifest.get("contract_snapshot") or {}
    for rf in snap.get("required_fields") or []:
        if rf not in res:
            issues.append(f"MISSING_REQUIRED_CONTRACT_FIELD:{rf}")
    for rfile in snap.get("required_files") or []:
        if rfile != "result.json":
            rp = output_dir / rfile
            if not rp.is_file() or rp.stat().st_size == 0:
                issues.append(f"MISSING_NATIVE_REQUIRED_FILE:{rfile}")

    if manifest.get("unreadable_count", 0) > 0 and str(res.get("status", "")).lower() == "completed":
        issues.append("DISHONEST_COMPLETED_STATUS")

    text_cache: Dict[str, Optional[str]] = {}
    quotes_checked = 0

    def verify_ev_obj(ev: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        nonlocal quotes_checked
        sf = str(ev.get("source_file") or ev.get("file") or ev.get("source") or "").strip()
        q = str(ev.get("verbatim_quote") if "verbatim_quote" in ev else ev.get("quote", "")).strip()
        if not sf:
            return False, "REPLAY_MISSING_SOURCE_FILE"
        if not q:
            return False, f"REPLAY_EMPTY_QUOTE:{sf}"
        base = sf.split("#", 1)[0].strip()
        p_rel = pathlib.Path(base)
        if p_rel.is_absolute() or ".." in p_rel.parts:
            return False, f"REPLAY_PATH_OUTSIDE_INPUT:{sf}"
        norm_rel = p_rel.as_posix().lstrip("./")
        if allowed_input_rels and norm_rel not in allowed_input_rels:
            return False, f"REPLAY_SOURCE_NOT_IN_MANIFEST:{sf}"
        if live_input_dir is None or not live_input_dir.is_dir():
            return False, f"REPLAY_NO_LIVE_INPUT:{sf}"
        if norm_rel not in text_cache:
            cand = (live_input_dir / p_rel).resolve()
            try:
                cand.relative_to(live_input_dir.resolve())
                text_cache[norm_rel] = _read_source_text(cand) if cand.is_file() else None
            except ValueError:
                text_cache[norm_rel] = None
        stext = text_cache[norm_rel]
        if stext is None:
            return False, f"REPLAY_SOURCE_UNREADABLE:{sf}"
        quotes_checked += 1
        if not _verify_quote(q, stext):
            return False, f"REPLAY_QUOTE_NOT_FOUND:{sf}:{q[:60]}"
        return True, None

    for ev in _collect_evidence_dicts(res):
        ok, err = verify_ev_obj(ev)
        if not ok and err:
            issues.append(err)

    findings = _collect_findings(res)
    for fd in findings:
        fid = fd.get("finding_id", "unknown")
        ft = fd.get("finding_type")
        sv = fd.get("severity")
        if ft in ("verified_consistent", "needs_human_verification") and sv is not None and sv != "none":
            issues.append(f"REPLAY_SEVERITY_MISMATCH:{fid}")
        if ft == "advisory_suggestion" and sv in ("critical", "major"):
            issues.append(f"REPLAY_ADVISORY_INFLATION:{fid}")
        if ft == "confirmed_numeric_or_method_error":
            evs = fd.get("evidence") or []
            has_verified = False
            if isinstance(evs, list):
                for e in evs:
                    if isinstance(e, dict):
                        ok, _ = verify_ev_obj(e)
                        if ok:
                            has_verified = True
            if not has_verified:
                issues.append(f"REPLAY_UNGROUNDED_ERROR:{fid}")

    return {
        "replay_pass": len(issues) == 0,
        "checked_output_files": checked_output,
        "checked_input_files": checked_input,
        "quotes_checked": quotes_checked,
        "findings_checked": len(findings),
        "issues": issues,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Standalone input-bound third-party replay verifier (v3.1).")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--input-dir", default=None)
    args = ap.parse_args()
    out = replay_verify(pathlib.Path(args.output_dir), pathlib.Path(args.input_dir) if args.input_dir else None)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["replay_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
