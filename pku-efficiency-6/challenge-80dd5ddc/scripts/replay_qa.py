#!/usr/bin/env python3
"""Independent 8-Gate Grounded Citation, Version & Contract Verifier for challenge-80dd5ddc v3.0.

Key v3.0 design principles:
- Hard blocking gates protect real integrity (missing required files/fields, wrong hashes,
  fabricated/mismatched citations, disclosure leaks, superseded-as-primary errors, empty
  status invariants, closed-schema violations).
- Heuristic checks (numeric/unit interpretation, historical phrasing variations, pure-Python
  approximate PDF page mapping, repeated substring anchors) emit structured advisory warnings
  instead of falsely rejecting valid model reasoning or forcing case-wide 'partial'!
- Respects native `/input/case.json` output_contract types, nullable fields, and closed
  `additionalProperties: false` schemas as first-class authority!
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import re
import unicodedata
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

VALID_STATUSES = {
    "supported",
    "partially_supported",
    "conflicting_evidence",
    "insufficient_or_absent",
    "blocked_by_access_or_format",
}

VALID_ROLES = {
    "primary_evidence",
    "supporting_evidence",
    "historical_comparison",
    "historical_target",
    "conflict_side_a",
    "conflict_side_b",
    "admin_directive",
}

_UNIT_MULTI_ALT = (
    r"mg/mL|ug/mL|μg/mL|ng/mL|mol/L|mmol/L|umol/L|μmol/L|mA/cm2|mA/cm²|m2/g|m²/g|kJ/mol|J/mol|wt%|at%|vol%|"
    r"°C|℃|meV|eV|kHz|MHz|GHz|Hz|kPa|MPa|GPa|Pa|bar|atm|mV|mA|nm|μm|um|mm|cm|mM|μM|uM|mg|kg|mL|ms|min|hr|"
    r"毫克|微克|毫升|摄氏度|分钟|小时"
)
_UNIT_SINGLE_SPACED_ALT = r"V|A|g|L|h|s|K|M"
_UNIT_ALL_RE_PART = r"(?:\s*(?:" + _UNIT_MULTI_ALT + r")|\s+(?:" + _UNIT_SINGLE_SPACED_ALT + r"))"
_NUM_PAT = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
_NON_LABEL_LB = r"(?<![A-Za-z0-9_])(?<![A-Za-z]-)(?<!Figure )(?<!Fig\. )(?<!Table )(?<!Panel )(?<!Section )(?<!Appendix )"

_QUANTITY_RANGE_RE = re.compile(
    _NON_LABEL_LB + r"(" + _NUM_PAT + r")\s*(?:[-–—~]|to)\s*(" + _NUM_PAT + r")" + _UNIT_ALL_RE_PART + r"(?![A-Za-z0-9_/])"
)
_QUANTITY_PM_RE = re.compile(
    _NON_LABEL_LB + r"(" + _NUM_PAT + r")\s*(?:±|\+/-)\s*(" + _NUM_PAT + r")" + _UNIT_ALL_RE_PART + r"(?![A-Za-z0-9_/])"
)
_QUANTITY_SINGLE_RE = re.compile(
    _NON_LABEL_LB + r"(" + _NUM_PAT + r")" + _UNIT_ALL_RE_PART + r"(?![A-Za-z0-9_/])"
)
_CASE_SENSITIVE_UNITS = {"mM", "mm", "M", "m", "mV", "V", "mA", "A", "mL", "L", "K", "s", "g", "mg", "kg"}
_ZH_UNIT_MAP = {"毫克": "mg", "微克": "ug", "毫升": "mL", "摄氏度": "°C", "分钟": "min", "小时": "h"}
_STRICT_PLACEHOLDER_RE = re.compile(r"^(?:todo|tbd|placeholder|pending|stub|\.\.\.)$", re.IGNORECASE)
_HEX12_RE = re.compile(r"^[0-9a-f]{12}$")


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _decode_bytes_cascade(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            pass
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _norm_quote(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("\u00ad", "").replace("\u2010", "-").replace("\u2011", "-")
    s = s.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    s = re.sub(r"-\s*\n\s*", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _parse_line_range(lr: Optional[str]) -> Optional[Tuple[int, int]]:
    if not lr or not isinstance(lr, str):
        return None
    m = re.match(r"^\s*L?(\d+)\s*(?:[-–]\s*L?(\d+))?\s*$", lr.strip())
    if not m:
        return None
    s = int(m.group(1))
    e = int(m.group(2)) if m.group(2) else s
    return (s, e) if (s >= 1 and e >= s) else None


def _canon_unit(u: str) -> str:
    u_raw = (u or "").strip()
    if u_raw in _ZH_UNIT_MAP:
        return _ZH_UNIT_MAP[u_raw]
    u2 = u_raw.replace("℃", "°C").replace("m²/g", "m2/g").replace("mA/cm²", "mA/cm2").replace("μ", "u")
    if u2 in _CASE_SENSITIVE_UNITS or "/" in u2:
        return u2
    low = u2.lower()
    if low == "hr":
        return "h"
    if low == "°c":
        return "°C"
    return low


def _parse_num_str(s: str) -> Optional[float]:
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def _extract_quantities(text: str) -> List[Tuple[float, str, str]]:
    out: List[Tuple[float, str, str]] = []
    norm = unicodedata.normalize("NFKC", text or "").replace("\u2212", "-").replace("℃", "°C").replace("m²/g", "m2/g")
    covered: List[Tuple[int, int]] = []

    def _is_cov(s: int, e: int) -> bool:
        return any(not (e <= cs or s >= ce) for cs, ce in covered)

    for m in _QUANTITY_RANGE_RE.finditer(norm):
        s, e = m.span()
        if _is_cov(s, e):
            continue
        v1, v2 = _parse_num_str(m.group(1)), _parse_num_str(m.group(2))
        u = _canon_unit(m.group(0)[m.end(2) - s :].strip())
        if v1 is not None and v2 is not None and u:
            out.append((v1, u, m.group(0).strip()))
            out.append((v2, u, m.group(0).strip()))
            covered.append((s, e))

    for m in _QUANTITY_PM_RE.finditer(norm):
        s, e = m.span()
        if _is_cov(s, e):
            continue
        v1 = _parse_num_str(m.group(1))
        u = _canon_unit(m.group(0)[m.end(2) - s :].strip())
        if v1 is not None and u:
            out.append((v1, u, m.group(0).strip()))
            covered.append((s, e))

    for m in _QUANTITY_SINGLE_RE.finditer(norm):
        s, e = m.span()
        if _is_cov(s, e):
            continue
        v = _parse_num_str(m.group(1))
        u = _canon_unit(m.group(0)[m.end(1) - s :].strip())
        if v is not None and u:
            out.append((v, u, m.group(0).strip()))
            covered.append((s, e))

    return out


def _as_nonempty_str(val: Any) -> str:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        return "; ".join(str(x).strip() for x in val if x is not None and str(x).strip())
    return ""


def _type_matches(val: Any, expected_type: Optional[str], nullable: bool = False) -> bool:
    if val is None:
        return nullable or (expected_type is None)
    if not expected_type:
        return True
    et = str(expected_type).strip().lower()
    if et in ("array", "list"):
        return isinstance(val, list)
    if et in ("object", "dict", "map"):
        return isinstance(val, dict)
    if et in ("string", "str"):
        return isinstance(val, str)
    if et in ("integer", "int"):
        return isinstance(val, int) and not isinstance(val, bool)
    if et in ("number", "float"):
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if et in ("boolean", "bool"):
        return isinstance(val, bool)
    return True


def _is_placeholder(val: Any, nullable: bool = False) -> bool:
    if val is None:
        return not nullable
    if isinstance(val, str):
        s = val.strip()
        return (not s) or bool(_STRICT_PLACEHOLDER_RE.match(s))
    return False


def verify_qa_bundle(
    output_dir: pathlib.Path,
    input_dir: Optional[pathlib.Path] = None,
    expected_contract_fields: Optional[List[str]] = None,
    check_verification_file: bool = True,
) -> Dict[str, Any]:
    gates: List[Dict[str, Any]] = []
    advisory_warnings: List[str] = []

    def add_gate(name: str, passed: bool, detail: str, issues: Optional[List[str]] = None) -> None:
        gates.append({"gate": name, "passed": passed, "detail": detail, "issues": issues or []})

    snap: Dict[str, Any] = {}
    snap_path = output_dir / "kb_contract_snapshot.json"
    if snap_path.is_file():
        try:
            snap = json.loads(snap_path.read_text(encoding="utf-8"))
        except Exception:
            snap = {}

    required_files = [
        "result.json",
        "corpus_inventory.json",
        "metadata_catalog.csv",
        "directory_tree.txt",
        "SHA256SUMS.txt",
        "version_lineage.json",
        "evidence_index.json",
        "retrieval_candidates.json",
        "retrieval_trace.jsonl",
        "qa_answers.json",
        "qa_report.md",
        "exceptions_and_recovery.json",
        "operation_log.jsonl",
    ]
    missing = [f for f in required_files if not (output_dir / f).is_file()]
    for rf in snap.get("required_output_files") or []:
        if not check_verification_file and rf == "citation_verification.json":
            continue
        if not (output_dir / rf).exists():
            missing.append(f"workorder_required_file:{rf}")
    add_gate("G1_required_artifacts", len(missing) == 0, f"{len(required_files) - min(len(missing), len(required_files))}/{len(required_files)} required artifacts present", [f"Missing: {m}" for m in missing])
    if any(not (output_dir / f).is_file() for f in required_files):
        return {"overall_pass": False, "passed_gates": 0, "total_gates": len(gates), "verified_citations": 0, "total_citations": 0, "warnings": advisory_warnings, "gates": gates}

    inv = json.loads((output_dir / "corpus_inventory.json").read_text(encoding="utf-8"))
    lineage = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))
    ev_index = json.loads((output_dir / "evidence_index.json").read_text(encoding="utf-8"))
    ret_cand = json.loads((output_dir / "retrieval_candidates.json").read_text(encoding="utf-8"))
    qa_doc = json.loads((output_dir / "qa_answers.json").read_text(encoding="utf-8"))
    exc_doc = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))

    files = inv.get("files", [])
    files_by_rel = {f["rel_path"]: f for f in files}
    files_by_id = {f["file_id"]: f for f in files}
    chunks = ev_index.get("chunks") if isinstance(ev_index.get("chunks"), list) else []
    chunks_by_rel: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    chunks_by_eid: Dict[str, Dict[str, Any]] = {}
    for ch in chunks:
        chunks_by_rel[ch["rel_path"]].append(ch)
        if ch.get("evidence_id"):
            chunks_by_eid[ch["evidence_id"]] = ch

    # G2: Corpus Conservation, SHA256SUMS, Lineage DAG Acyclicity & Disclosure Isolation
    g2_issues: List[str] = []
    if len(files) != inv.get("total_discovered", -1):
        g2_issues.append(f"Inventory count mismatch: len(files)={len(files)} vs total_discovered={inv.get('total_discovered')}")
    if not isinstance(ev_index.get("chunks"), list) or (inv.get("total_chunks_indexed", 0) > 0 and len(chunks) == 0):
        g2_issues.append("evidence_index.json chunks list missing or emptied despite non-zero inventory index count")
    sha_entries: Dict[str, str] = {}
    for ln in (output_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and "  " in ln:
            h, rel = ln.split("  ", 1)
            sha_entries[rel] = h
    expected_sha_rels = {f["rel_path"] for f in files if f.get("readable") and f.get("sha256")}
    missing_sha = sorted(expected_sha_rels - set(sha_entries.keys()))
    if missing_sha:
        g2_issues.append(f"SHA256SUMS.txt missing readable corpus files: {missing_sha[:8]}")
    # Disclosure isolation check: restricted files must NEVER expose raw text in evidence_index.json!
    for f in files:
        if f.get("authorized_for_disclosure") is False and chunks_by_rel.get(f["rel_path"]):
            g2_issues.append(f"DISCLOSURE_LEAK: restricted file '{f['rel_path']}' (authorized_for_disclosure=false) exposed chunks in evidence_index.json!")

    lin_docs = lineage.get("documents") if isinstance(lineage.get("documents"), list) else []
    if not isinstance(lineage.get("documents"), list):
        g2_issues.append("version_lineage.json missing 'documents' list")
    lin_ids: Set[str] = set()
    adj: Dict[str, List[str]] = defaultdict(list)
    for d in lin_docs:
        for m in d.get("members") or []:
            if m.get("file_id"):
                lin_ids.add(m["file_id"])
        for e in d.get("edges") or []:
            if e.get("relation") in ("administratively_supersedes", "content_revision_of"):
                adj[e.get("from_id")].append(e.get("to_id"))
    if files_by_id and lin_ids != set(files_by_id.keys()):
        g2_issues.append(f"version_lineage.json member coverage mismatch: missing={sorted(set(files_by_id.keys()) - lin_ids)[:6]}")
    col: Dict[str, int] = {}

    def _has_cycle(n: str) -> bool:
        col[n] = 1
        for nxt in adj.get(n, []):
            if col.get(nxt, 0) == 1 or (col.get(nxt, 0) == 0 and _has_cycle(nxt)):
                return True
        col[n] = 2
        return False

    for nid in list(adj.keys()):
        if col.get(nid, 0) == 0 and _has_cycle(nid):
            g2_issues.append(f"Cycle detected in version_lineage supersedes graph involving {nid}")
    for f in files:
        if not f.get("readable") and not any(e.get("path") == f["rel_path"] for e in exc_doc.get("exceptions", [])):
            g2_issues.append(f"Unreadable file '{f['rel_path']}' missing from exceptions_and_recovery.json")
    add_gate("G2_corpus_lineage_sha_and_disclosure", len(g2_issues) == 0, f"files={len(files)}, chunks={len(chunks)}, sha_entries={len(sha_entries)}", g2_issues)

    # G3: Compulsory Question Completeness & Valid Schema (does NOT force phantom task.md procedural bullets!)
    g3_issues: List[str] = []
    answers = qa_doc.get("answers", [])
    if not isinstance(answers, list):
        g3_issues.append("qa_answers.json 'answers' is not a list")
        answers = []
    snap_q_meta = {q["question_id"]: q for q in (snap.get("questions") or []) if isinstance(q, dict) and q.get("question_id")}
    # Only enforce compulsory questions (explicit JSON/companion + explicit ? questions), NEVER procedural task.md bullets!
    compulsory_qids = [
        qid for qid, qm in snap_q_meta.items() if qm.get("is_compulsory", True)
    ] if snap_q_meta else [r["question_id"] for r in ret_cand.get("retrievals", []) if r.get("is_compulsory", True)]

    ans_by_id = {str(a.get("question_id")): a for a in answers if isinstance(a, dict) and a.get("question_id") is not None}
    for qid in compulsory_qids:
        if str(qid) not in ans_by_id:
            g3_issues.append(f"Missing answer for compulsory question_id '{qid}'")
    for ans in answers:
        if not isinstance(ans, dict):
            g3_issues.append("Malformed non-object entry in answers[]")
            continue
        qid = str(ans.get("question_id") or "?")
        st = ans.get("support_status")
        if st not in VALID_STATUSES:
            g3_issues.append(f"{qid}: invalid support_status '{st}'")
        if not _as_nonempty_str(ans.get("answer_summary")):
            g3_issues.append(f"{qid}: empty answer_summary")
    add_gate("G3_question_and_answer_completeness", len(g3_issues) == 0, f"answered={len(answers)} (compulsory={len(compulsory_qids)})", g3_issues)

    # G4: Source Coordinate, Version Label, SHA-256 & Verbatim Back-Link Verification
    g4_issues: List[str] = []
    total_citations = 0
    verified_citations = 0
    disk_sha_cache: Dict[str, str] = {}
    raw_lines_cache: Dict[str, List[str]] = {}

    for ans in answers:
        if not isinstance(ans, dict):
            continue
        qid = str(ans.get("question_id") or "?")
        for cl in ans.get("claims") or []:
            if not isinstance(cl, dict):
                continue
            cid = str(cl.get("claim_id") or "?")
            for idx_c, cit in enumerate(cl.get("citations") or [], 1):
                total_citations += 1
                if not isinstance(cit, dict):
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: malformed non-dict citation")
                    continue
                if cit.get("resolution_error"):
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: {cit['resolution_error']}")
                    continue
                if cit.get("resolution_warning"):
                    advisory_warnings.append(f"{qid}/{cid}/cit#{idx_c}: {cit['resolution_warning']}")
                if cit.get("approximate_page_mapping"):
                    advisory_warnings.append(f"{qid}/{cid}/cit#{idx_c}: PDF citation relies on pure-Python approximate page fallback; verify page visually if external PDF tool is unavailable.")

                fpath = cit.get("file_path") or ""
                quote = cit.get("verbatim_quote") or ""
                if not fpath or fpath not in files_by_rel:
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: unknown file_path '{fpath}'")
                    continue
                frec = files_by_rel[fpath]
                if frec.get("authorized_for_disclosure") is False:
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: DISCLOSURE_LEAK — cannot quote restricted file '{fpath}' (authorized_for_disclosure=false)")
                    continue
                kind = (frec.get("sniff") or {}).get("detected_kind", "unknown")

                cpref = str(cit.get("sha256_prefix") or "")
                fsha = str(frec.get("sha256") or "")
                if fsha:
                    if not _HEX12_RE.match(cpref) or cpref != fsha[:12]:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: sha256_prefix '{cpref}' missing, malformed, or mismatches inventory '{fsha[:12]}'")
                        continue

                ceid = cit.get("evidence_id")
                if ceid:
                    if ceid not in chunks_by_eid:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: unknown evidence_id '{ceid}' not in evidence_index.json")
                        continue
                    ech = chunks_by_eid[ceid]
                    if ech.get("rel_path") != fpath:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: evidence_id '{ceid}' belongs to '{ech.get('rel_path')}', not '{fpath}'")
                        continue

                decl_vlabel = cit.get("version_label")
                true_vlabel = frec.get("version_label")
                if decl_vlabel is not None and true_vlabel is not None and str(decl_vlabel).strip() != str(true_vlabel).strip():
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: VERSION_LABEL_MISMATCH for '{fpath}': claimed='{decl_vlabel}' actual='{true_vlabel}'")
                    continue

                if input_dir is not None:
                    sp = input_dir / fpath
                    if not sp.is_file():
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: source file '{fpath}' missing on disk")
                        continue
                    if fpath not in disk_sha_cache:
                        disk_sha_cache[fpath] = _sha256_file(sp)
                    if fsha and disk_sha_cache[fpath] != fsha:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: SHA256 mismatch on disk for '{fpath}'")
                        continue

                norm_q = _norm_quote(quote)
                if len(norm_q) < 2:
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: verbatim_quote missing or too short (<2 chars)")
                    continue

                fchunks = chunks_by_rel.get(fpath, [])
                coord_ok = False
                reason_hint = ""
                loc_str = str(cit.get("locator") or "")

                if kind == "pdf":
                    cpage, cpara = cit.get("page"), cit.get("paragraph_index")
                    if cpage is None or cpara is None:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: PDF citation missing mandatory page ({cpage}) or paragraph_index ({cpara}) for '{fpath}'")
                        continue
                    for ch in fchunks:
                        if ch.get("page") == cpage and ch.get("paragraph_index") == cpara:
                            if norm_q in _norm_quote(ch.get("raw_text") or ch.get("text", "")):
                                coord_ok = True
                                break
                    if not coord_ok:
                        found_at = [ch["locator"] for ch in fchunks if norm_q in _norm_quote(ch.get("raw_text") or ch.get("text", ""))]
                        reason_hint = f"found_at={found_at}" if found_at else "QUOTE_NOT_FOUND"

                elif kind == "xlsx":
                    csheet, crow = cit.get("sheet_name") or cit.get("section"), cit.get("row_number") or cit.get("paragraph_index")
                    if not csheet or crow is None:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: XLSX citation missing sheet_name ({csheet}) or row_number ({crow}) for '{fpath}'")
                        continue
                    if loc_str and (f"sheet:{csheet}" not in loc_str or f"row:{crow}" not in loc_str):
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: XLSX locator '{loc_str}' contradicts sheet_name='{csheet}', row_number={crow}")
                        continue
                    for ch in fchunks:
                        if ch.get("sheet_name") == csheet and ch.get("row_number") == crow:
                            if norm_q in _norm_quote(ch.get("raw_text") or ch.get("text", "")):
                                coord_ok = True
                                break
                    if not coord_ok:
                        found_at = [ch["locator"] for ch in fchunks if norm_q in _norm_quote(ch.get("raw_text") or ch.get("text", ""))]
                        reason_hint = f"found_at={found_at}" if found_at else "QUOTE_NOT_FOUND"

                elif kind in ("text", "markdown", "json", "csv", "tsv", "yaml", "bibtex", "latex", "html", "xml"):
                    clr = _parse_line_range(cit.get("line_range"))
                    if clr is None:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: Text/CSV citation missing mandatory line_range for '{fpath}'")
                        continue
                    m_loc_lr = re.search(r"lines\s*:\s*(L?\d+(?:\s*[-–]\s*L?\d+)?)", loc_str)
                    if m_loc_lr:
                        parsed_loc_lr = _parse_line_range(m_loc_lr.group(1))
                        if parsed_loc_lr and parsed_loc_lr != clr:
                            g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: locator '{loc_str}' contradicts line_range='{cit.get('line_range')}'")
                            continue
                    if input_dir is not None and (input_dir / fpath).is_file():
                        if fpath not in raw_lines_cache:
                            raw_lines_cache[fpath] = _decode_bytes_cascade((input_dir / fpath).read_bytes()).splitlines()
                        rl = raw_lines_cache[fpath]
                        if 1 <= clr[0] <= clr[1] <= len(rl):
                            exact_slice = _norm_quote("\n".join(rl[clr[0] - 1 : clr[1]]))
                            if norm_q in exact_slice:
                                coord_ok = True
                        if not coord_ok:
                            full_norm = _norm_quote("\n".join(rl))
                            reason_hint = "COORD_MISMATCH_WRONG_LINE_RANGE" if (norm_q in full_norm) else "QUOTE_NOT_FOUND"
                    else:
                        for ch in fchunks:
                            ch_lr = _parse_line_range(ch.get("line_range"))
                            if ch_lr and clr[0] >= ch_lr[0] and clr[1] <= ch_lr[1]:
                                ch_lines = (ch.get("raw_text") or "").splitlines()
                                rel_s = clr[0] - ch_lr[0]
                                rel_e = clr[1] - ch_lr[0] + 1
                                if 0 <= rel_s < rel_e <= len(ch_lines) and norm_q in _norm_quote("\n".join(ch_lines[rel_s:rel_e])):
                                    coord_ok = True
                                    break
                        if not coord_ok:
                            reason_hint = "COORD_MISMATCH_OR_QUOTE_NOT_FOUND"

                elif kind == "docx":
                    cpara = cit.get("paragraph_index")
                    if cpara is None:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: DOCX citation missing mandatory paragraph_index for '{fpath}'")
                        continue
                    for ch in fchunks:
                        if ch.get("paragraph_index") == cpara and norm_q in _norm_quote(ch.get("raw_text") or ch.get("text", "")):
                            coord_ok = True
                            break
                    if not coord_ok:
                        reason_hint = "DOCX_QUOTE_OR_PARA_MISMATCH"

                elif kind == "pptx":
                    cslide = cit.get("page")
                    if cslide is None:
                        m_sl = re.search(r"slide\s*:\s*(\d+)", loc_str, re.IGNORECASE)
                        cslide = int(m_sl.group(1)) if m_sl else None
                    if cslide is None:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: PPTX citation missing mandatory slide/page number for '{fpath}'")
                        continue
                    for ch in fchunks:
                        if ch.get("page") == cslide and norm_q in _norm_quote(ch.get("raw_text") or ch.get("text", "")):
                            coord_ok = True
                            break
                    if not coord_ok:
                        reason_hint = "PPTX_QUOTE_OR_SLIDE_MISMATCH"

                else:
                    for ch in fchunks:
                        if norm_q in _norm_quote(ch.get("raw_text") or ch.get("text", "")):
                            coord_ok = True
                            break
                    if not coord_ok:
                        reason_hint = "QUOTE_OR_COORD_MISMATCH"

                m_loc_p = re.search(r"page\s*:\s*(\d+)", loc_str)
                if coord_ok and m_loc_p and cit.get("page") is not None and int(m_loc_p.group(1)) != int(cit["page"]):
                    coord_ok = False
                    reason_hint = f"LOCATOR_CONFLICTS_WITH_PAGE ({loc_str} vs page={cit['page']})"

                if coord_ok:
                    verified_citations += 1
                else:
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: {reason_hint} in '{fpath}' (page={cit.get('page')}, para={cit.get('paragraph_index')}, lines={cit.get('line_range')}, quote='{quote[:70]}...')")

    add_gate("G4_strict_coordinate_version_and_verbatim_backlink", len(g4_issues) == 0, f"verified={verified_citations}/{total_citations} citations strictly against source coordinates & versions", g4_issues)

    # G5: Version Hygiene & Role Enum (NO brittle regex blocker on legitimate historical_target wording!)
    g5_issues: List[str] = []
    _hist_q_re = re.compile(
        r"(?:\bhistorical(?:ly)?\b|\bprevious(?:ly)?\b|\bold(?:er)?\s+version\b|\bsuperseded\b|\bprior\s+version\b|"
        r"\bchanged\s+from\b|\binitial\s+draft\b|\bdraft\b|\bv\d+(?:\.\d+)*\b|"
        r"历史|旧版|初稿|草案|早期版本|早期|之前|先前|原版|曾用|变更前|修订前)",
        re.IGNORECASE,
    )
    for ans in answers:
        if not isinstance(ans, dict):
            continue
        qid = str(ans.get("question_id") or "?")
        ans_st = ans.get("support_status")
        q_hist = bool(snap_q_meta.get(qid, {}).get("is_historical_scope")) or bool(ans.get("historical_scope")) or bool(_hist_q_re.search(str(ans.get("question") or "")))
        non_hist_primary_cits = 0
        has_hist_target = False
        all_ans_cits = 0
        for cl in ans.get("claims") or []:
            if not isinstance(cl, dict):
                continue
            cid = str(cl.get("claim_id") or "?")
            for idx_c, cit in enumerate(cl.get("citations") or [], 1):
                if not isinstance(cit, dict):
                    continue
                all_ans_cits += 1
                role = str(cit.get("citation_role") or "primary_evidence").strip()
                if role not in VALID_ROLES:
                    g5_issues.append(f"{qid}/{cid}/cit#{idx_c}: invalid citation_role '{role}' (allowed: {sorted(VALID_ROLES)})")
                    continue
                if role == "historical_target":
                    has_hist_target = True
                fp = cit.get("file_path") or ""
                if fp not in files_by_rel:
                    continue
                frec = files_by_rel[fp]
                vs = frec.get("version_status")
                if vs in ("superseded", "draft_or_preprint", "obsolete_no_replacement") and role in ("primary_evidence", "supporting_evidence") and ans_st != "conflicting_evidence":
                    sup_id = frec.get("superseded_by")
                    sup_path = files_by_id[sup_id]["rel_path"] if sup_id in files_by_id else sup_id
                    g5_issues.append(f"{qid}/{cid}/cit#{idx_c}: Cited '{fp}' ({vs}) as {role} while superseded_by='{sup_path}'. Use canonical or mark role='historical_comparison'/'historical_target'.")
                elif vs == "fork_conflict" and role == "primary_evidence" and ans_st == "supported":
                    g5_issues.append(f"{qid}/{cid}/cit#{idx_c}: Cited unresolved fork_conflict '{fp}' as primary_evidence under status='supported'; use 'conflicting_evidence' or adjudicate via version_decisions.")
                if role in ("primary_evidence", "supporting_evidence", "admin_directive") and vs not in ("superseded", "draft_or_preprint", "obsolete_no_replacement"):
                    non_hist_primary_cits += 1
        # If the model explicitly chose historical_target on unrecognized phrasing (e.g. '初稿'), warn rather than hard-block;
        # ONLY hard-block if the answer relies SOLELY on historical_comparison for a clearly non-historical supported answer!
        if ans_st == "supported" and not q_hist and all_ans_cits > 0 and non_hist_primary_cits == 0:
            if has_hist_target:
                advisory_warnings.append(f"{qid}: answer uses role='historical_target' without detected historical phrasing in question text; confirm historical scope matches workorder.")
            else:
                g5_issues.append(f"{qid}: non-historical question marked 'supported' relies solely on historical_comparison citations without current canonical primary_evidence.")
    add_gate("G5_version_hygiene", len(g5_issues) == 0, f"Checked {total_citations} citations & roles against version_lineage.json", g5_issues)

    # G6: 5-Tier Status & Independent Conflict Honesty
    g6_issues: List[str] = []
    exc_paths = {str(e.get("path") or "") for e in exc_doc.get("exceptions", [])}
    for ans in answers:
        if not isinstance(ans, dict):
            continue
        qid = str(ans.get("question_id") or "?")
        st = ans.get("support_status")
        ug = ans.get("uncertainty_and_gaps") if isinstance(ans.get("uncertainty_and_gaps"), dict) else {}
        claims_l = [cl for cl in (ans.get("claims") or []) if isinstance(cl, dict)]
        all_cits = [c for cl in claims_l for c in (cl.get("citations") or []) if isinstance(c, dict)]

        if st == "supported":
            sup_claims_with_cits = [cl for cl in claims_l if (cl.get("support_status") or st) == "supported" and (cl.get("citations") or [])]
            if not sup_claims_with_cits:
                g6_issues.append(f"{qid}: supported requires >=1 supported atomic claim with verified citation(s)")
        elif st == "insufficient_or_absent":
            if not _as_nonempty_str(ug.get("missing_evidence")):
                g6_issues.append(f"{qid}: insufficient_or_absent requires explicit missing_evidence")
            sc = ug.get("searched_scope")
            if not isinstance(sc, list) or not any(str(x).strip() for x in sc):
                g6_issues.append(f"{qid}: insufficient_or_absent requires non-empty searched_scope")
        elif st == "blocked_by_access_or_format":
            bfiles = ug.get("blocked_files") if isinstance(ug.get("blocked_files"), list) else []
            if not bfiles:
                g6_issues.append(f"{qid}: blocked_by_access_or_format requires blocked_files")
            for bf in bfiles:
                bfs = str(bf).strip()
                if bfs not in files_by_rel and bfs not in exc_paths:
                    g6_issues.append(f"{qid}: blocked_file '{bfs}' does not exist in corpus_inventory.json or exceptions_and_recovery.json!")
                elif bfs in files_by_rel and files_by_rel[bfs].get("readable") and files_by_rel[bfs].get("authorized_for_disclosure", True) and files_by_rel[bfs].get("extraction_status") == "indexed":
                    g6_issues.append(f"{qid}: blocked_file '{bfs}' is actually readable and indexed!")
            if not _as_nonempty_str(ug.get("recovery_action")):
                g6_issues.append(f"{qid}: blocked_by_access_or_format requires recovery_action")
        elif st == "conflicting_evidence":
            indep_units: List[Tuple[str, str, str]] = []
            for c in all_cits:
                unit_key = str(c.get("evidence_id") or f"{c.get('file_path')}::{c.get('locator')}")
                nq = _norm_quote(c.get("verbatim_quote") or "")
                is_dup = False
                for uk, _, oq in indep_units:
                    if uk == unit_key and (not nq or not oq or (nq in oq) or (oq in nq)):
                        is_dup = True
                        break
                if not is_dup:
                    indep_units.append((unit_key, str(c.get("file_path") or ""), nq))
            if len(indep_units) < 2:
                g6_issues.append(f"{qid}: conflicting_evidence requires >=2 truly independent evidence citations (found {len(indep_units)})")
        elif st == "partially_supported":
            sup_cits = [c for cl in claims_l if (cl.get("support_status") or st) in ("supported", "partially_supported") for c in (cl.get("citations") or [])]
            if not sup_cits:
                g6_issues.append(f"{qid}: partially_supported requires >=1 verified citation for the supported portion")
            if not _as_nonempty_str(ug.get("missing_evidence")):
                g6_issues.append(f"{qid}: partially_supported requires explicit missing_evidence for the unsupported portion")
    add_gate("G6_five_tier_status_and_conflict_honesty", len(g6_issues) == 0, f"Validated 5-tier status invariants across {len(answers)} answers", g6_issues)

    # G7: 1-to-1 Claim Coverage (HARD) + Scientific Quantity Cross-Check (ADVISORY WARNINGS — never falsely blocks comparisons or header units!)
    g7_issues: List[str] = []
    g7_warnings: List[str] = []
    total_claims = 0
    for ans in answers:
        if not isinstance(ans, dict):
            continue
        qid = str(ans.get("question_id") or "?")
        st = ans.get("support_status")
        claims = [cl for cl in (ans.get("claims") or []) if isinstance(cl, dict)]
        if st in ("supported", "partially_supported", "conflicting_evidence") and not claims:
            g7_issues.append(f"{qid}: status='{st}' requires >=1 atomic claim in claims[]")
        for cl in claims:
            total_claims += 1
            cid = str(cl.get("claim_id") or "").strip()
            ctext = str(cl.get("claim_text") or "").strip()
            if not cid or not ctext:
                g7_issues.append(f"{qid}: claim missing mandatory non-empty claim_id ('{cid}') or claim_text")
                continue
            cst = cl.get("support_status") or st
            cits = [c for c in (cl.get("citations") or []) if isinstance(c, dict)]
            if cst in ("supported", "partially_supported", "conflicting_evidence") and not cits:
                g7_issues.append(f"{qid}/{cid}: claim with status='{cst}' has ZERO citations")
                continue

            # Advisory quantity check: inspect ALL cited quotes (including full normalized_search_text for CSV/XLSX header units AND historical citations for comparisons!)
            claim_quants = _extract_quantities(ctext)
            if cits and claim_quants:
                all_cited_quants: List[Tuple[float, str, str]] = []
                primary_cited_quants: List[Tuple[float, str, str]] = []
                has_table_cit = False
                for c in cits:
                    q_txt = c.get("verbatim_quote") or ""
                    ceid = c.get("evidence_id")
                    ch_obj = chunks_by_eid.get(ceid) if ceid else None
                    if ch_obj and ch_obj.get("detected_kind") in ("csv", "tsv", "xlsx"):
                        has_table_cit = True
                        # Include normalized_search_text (which carries column headers like 'exposure (ms)')!
                        q_txt = q_txt + " " + (ch_obj.get("normalized_search_text") or "")
                    cqs = _extract_quantities(q_txt)
                    all_cited_quants.extend(cqs)
                    role = str(c.get("citation_role") or "primary_evidence")
                    if role in ("primary_evidence", "supporting_evidence", "admin_directive"):
                        primary_cited_quants.extend(cqs)

                is_comparison = any(str(c.get("citation_role") or "") in ("historical_comparison", "conflict_side_a", "conflict_side_b") for c in cits)
                pool_quants = all_cited_quants if (is_comparison or not primary_cited_quants) else primary_cited_quants
                cited_by_unit: Dict[str, List[float]] = {}
                for val, unit, _ in pool_quants:
                    cited_by_unit.setdefault(unit, []).append(val)

                for val, unit, raw_q in claim_quants:
                    if unit in cited_by_unit:
                        if not any(math.isclose(val, cv, rel_tol=0.015, abs_tol=1e-6) for cv in cited_by_unit[unit]):
                            # Single-source direct same-unit contradiction -> warning (always visible for review, never mis-blocking valid comparisons!)
                            msg = f"{qid}/{cid}: QUANTITY_REVIEW — claim states '{raw_q}' while cited quotes contain {cited_by_unit[unit]} {unit}"
                            g7_warnings.append(msg)
                            advisory_warnings.append(msg)
                    elif pool_quants and not has_table_cit and not cl.get("unit_conversion_note"):
                        msg = f"{qid}/{cid}: UNIT_REVIEW — claim states '{raw_q}' (unit '{unit}'); cited units={sorted(cited_by_unit.keys())}"
                        g7_warnings.append(msg)
                        advisory_warnings.append(msg)

    add_gate("G7_claim_citation_coverage", len(g7_issues) == 0, f"Verified 1-to-1 claim-citation coverage across {total_claims} claims (quantity_warnings={len(g7_warnings)})", g7_issues)

    # G8: Native Output Contract Conformance (Nullable-Aware, Closed-Schema-Aware, Honest Status!)
    g8_issues: List[str] = []
    expected_cid = snap.get("case_id") or inv.get("case_id")
    add_props_allowed = snap.get("additional_properties_allowed", True)
    all_contract_props = set(snap.get("output_contract_all_properties") or [])
    cf_list = expected_contract_fields if expected_contract_fields is not None else (snap.get("output_contract_fields") or [])
    cf_types = snap.get("output_contract_types") or {}
    cf_nullable = snap.get("output_contract_nullable") or {}

    if add_props_allowed or "case_id" in all_contract_props or not all_contract_props:
        if not result.get("case_id"):
            g8_issues.append("result.json missing case_id")
        elif expected_cid and str(result.get("case_id")) != str(expected_cid):
            g8_issues.append(f"result.json case_id mismatch: expected '{expected_cid}', got '{result.get('case_id')}'")

    if not add_props_allowed and all_contract_props:
        extra_keys = sorted(set(result.keys()) - all_contract_props)
        if extra_keys:
            g8_issues.append(f"Closed schema (additionalProperties=false) violated by extra keys in result.json: {extra_keys}")

    for cf in cf_list:
        if cf not in result:
            g8_issues.append(f"result.json missing output_contract field '{cf}'")
            continue
        is_nul = bool(cf_nullable.get(cf, False))
        if _is_placeholder(result[cf], nullable=is_nul):
            g8_issues.append(f"result.json['{cf}'] contains placeholder or unexpected null/empty string")
        elif not _type_matches(result[cf], cf_types.get(cf), nullable=is_nul):
            g8_issues.append(f"result.json['{cf}'] violates expected contract type '{cf_types.get(cf)}'")

    prior_failed = any(not g["passed"] for g in gates)
    has_blocked_ans = any(isinstance(a, dict) and a.get("support_status") == "blocked_by_access_or_format" for a in answers)
    zero_indexed = inv.get("total_chunks_indexed", 0) == 0
    zero_answers = len(answers) == 0
    res_status = result.get("status") if isinstance(result.get("status"), str) else qa_doc.get("status")
    if (prior_failed or has_blocked_ans or zero_indexed or zero_answers) and res_status == "completed":
        g8_issues.append("Blocked answer, zero indexed chunks, zero answers, or hard gate failure exists yet status claims 'completed'!")
    add_gate("G8_native_contract_and_honest_status", len(g8_issues) == 0, f"case_id={result.get('case_id', expected_cid)}, status={res_status}, contract_fields={len(cf_list)}, closed_schema={not add_props_allowed}", g8_issues)

    overall = all(g["passed"] for g in gates)
    return {
        "overall_pass": overall,
        "passed_gates": sum(1 for g in gates if g["passed"]),
        "total_gates": len(gates),
        "verified_citations": verified_citations,
        "total_citations": total_citations,
        "warnings": advisory_warnings,
        "failed_gates": [g["gate"] for g in gates if not g["passed"]],
        "gates": gates,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Independent 8-Gate verifier for research-kb-grounded-qa v3.0")
    ap.add_argument("--output-dir", default=".", help="Output directory")
    ap.add_argument("--input-dir", default=None, help="Optional input directory for raw disk SHA-256 & exact line verification")
    args = ap.parse_args()
    inp = pathlib.Path(args.input_dir) if args.input_dir else None
    rep = verify_qa_bundle(pathlib.Path(args.output_dir), inp)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
