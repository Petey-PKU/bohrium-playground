#!/usr/bin/env python3
"""Independent 8-Gate Grounded Citation, Version & Numeric Verifier for challenge-80dd5ddc v2.0.1.

Key v2.0.1 verification guarantees:
- Loads immutable kb_contract_snapshot.json when present so standalone CLI replay enforces
  the exact same case_id, required fields/types, required files, and question set!
- G1: Core artifacts + required_output_files + SHA256SUMS completeness + valid index/lineage structure.
- G2: Corpus zero-silent-skip + version_lineage full member coverage + DAG acyclicity check!
- G3: Complete question coverage (contract snapshot + retrieval candidates) + schema field checks.
- G4: Type-specific mandatory coordinates (PDF page+para, exact raw text line_range using unified
      UTF-8/GB18030/UTF-16 decoding, XLSX sheet_name+row_number+locator consistency, DOCX para,
      PPTX slide), strict 12-hex sha256_prefix, exact evidence_id alignment, exact version_label,
      and rejection of approximate pure-Python PDF page mappings!
- G5: Strict citation_role enum + version hygiene (forbids superseded/draft/obsolete/fork_conflict
      as primary_evidence; forbids answering non-historical current questions solely with historical roles!).
- G6: Type-safe 5-tier status honesty (truly independent >=2 citations for conflict; real indexed-check
      on blocked_files rejecting ghost paths; supported requires >=1 supported claim with citations).
- G7: Role-aware scientific quantity/unit verifier (thousands, sci-notation, ±, ranges, compound units,
      case-sensitive mM vs mm; NEVER pools historical_comparison quotes to validate current claims;
      rejects numeric claims backed by non-numeric quotes; same-unit contradictions cannot be bypassed!).
- G8: result.json == qa_answers.json alignment, exact case_id, contract field types & non-placeholder
      checks, and honest status enforcement (never 'completed' on errors, zero-index, or gate failure!).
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

_UNIT_ALT = (
    r"mg/mL|ug/mL|μg/mL|ng/mL|mol/L|mmol/L|umol/L|μmol/L|mA/cm2|mA/cm²|m2/g|m²/g|kJ/mol|J/mol|wt%|at%|vol%|"
    r"°C|℃|meV|eV|kHz|MHz|GHz|Hz|kPa|MPa|GPa|Pa|bar|atm|mV|V|mA|A|nm|μm|um|mm|cm|mM|μM|uM|mg|kg|g|mL|L|ms|min|hr|h|s|K|M|%"
)
_NUM_PAT = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"

_QUANTITY_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?<![A-Za-z]-)(" + _NUM_PAT + r")\s*(?:[-–—~]|to)\s*(" + _NUM_PAT + r")\s*(" + _UNIT_ALT + r")(?![A-Za-z0-9_/])"
)
_QUANTITY_PM_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?<![A-Za-z]-)(" + _NUM_PAT + r")\s*(?:±|\+/-)\s*(" + _NUM_PAT + r")\s*(" + _UNIT_ALT + r")(?![A-Za-z0-9_/])"
)
_QUANTITY_SINGLE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?<![A-Za-z]-)(" + _NUM_PAT + r")\s*(" + _UNIT_ALT + r")(?![A-Za-z0-9_/])"
)
_CASE_SENSITIVE_UNITS = {"mM", "mm", "M", "m", "mV", "V", "mA", "A", "mL", "L", "K", "s", "g", "mg", "kg"}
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
    u2 = u.replace("℃", "°C").replace("m²/g", "m2/g").replace("mA/cm²", "mA/cm2").replace("μ", "u")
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
        u = _canon_unit(m.group(3))
        if v1 is not None and v2 is not None:
            out.append((v1, u, m.group(0).strip()))
            out.append((v2, u, m.group(0).strip()))
            covered.append((s, e))

    for m in _QUANTITY_PM_RE.finditer(norm):
        s, e = m.span()
        if _is_cov(s, e):
            continue
        v1 = _parse_num_str(m.group(1))
        u = _canon_unit(m.group(3))
        if v1 is not None:
            out.append((v1, u, m.group(0).strip()))
            covered.append((s, e))

    for m in _QUANTITY_SINGLE_RE.finditer(norm):
        s, e = m.span()
        if _is_cov(s, e):
            continue
        v = _parse_num_str(m.group(1))
        u = _canon_unit(m.group(2))
        if v is not None:
            out.append((v, u, m.group(0).strip()))
            covered.append((s, e))

    return out


def _as_nonempty_str(val: Any) -> str:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        return "; ".join(str(x).strip() for x in val if x is not None and str(x).strip())
    return ""


def _type_matches(val: Any, expected_type: Optional[str]) -> bool:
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


def _is_placeholder(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        s = val.strip()
        return (not s) or bool(_STRICT_PLACEHOLDER_RE.match(s))
    return False


def verify_qa_bundle(
    output_dir: pathlib.Path,
    input_dir: Optional[pathlib.Path] = None,
    expected_contract_fields: Optional[List[str]] = None,
) -> Dict[str, Any]:
    gates: List[Dict[str, Any]] = []

    def add_gate(name: str, passed: bool, detail: str, issues: Optional[List[str]] = None) -> None:
        gates.append({"gate": name, "passed": passed, "detail": detail, "issues": issues or []})

    # Load immutable kb_contract_snapshot.json when present (ensures independent CLI replay matches finalize!)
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
        if not (output_dir / rf).exists():
            missing.append(f"workorder_required_file:{rf}")
    add_gate("G1_required_artifacts", len(missing) == 0, f"{len(required_files) - min(len(missing), len(required_files))}/{len(required_files)} required artifacts present", [f"Missing: {m}" for m in missing])
    if any(not (output_dir / f).is_file() for f in required_files):
        return {"overall_pass": False, "passed_gates": 0, "total_gates": len(gates), "verified_citations": 0, "total_citations": 0, "gates": gates}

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
    chunks = ev_index.get("chunks")
    if not isinstance(chunks, list):
        chunks = []
    chunks_by_rel: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    chunks_by_eid: Dict[str, Dict[str, Any]] = {}
    for ch in chunks:
        chunks_by_rel[ch["rel_path"]].append(ch)
        if ch.get("evidence_id"):
            chunks_by_eid[ch["evidence_id"]] = ch

    # G2: Corpus Integrity, SHA256SUMS Completeness, Lineage Coverage & DAG Acyclicity
    g2_issues: List[str] = []
    if len(files) != inv.get("total_discovered", -1):
        g2_issues.append(f"Inventory count mismatch: len(files)={len(files)} vs total_discovered={inv.get('total_discovered')}")
    if not isinstance(ev_index.get("chunks"), list) or (inv.get("total_chunks_indexed", 0) > 0 and len(chunks) == 0):
        g2_issues.append("evidence_index.json chunks list missing or emptied despite non-zero inventory index count")
    # SHA256SUMS completeness check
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
    # Lineage coverage & DAG acyclicity
    lin_docs = lineage.get("documents")
    if not isinstance(lin_docs, list):
        g2_issues.append("version_lineage.json missing 'documents' list")
        lin_docs = []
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
    add_gate("G2_corpus_lineage_and_sha_integrity", len(g2_issues) == 0, f"files={len(files)}, chunks={len(chunks)}, sha_entries={len(sha_entries)}", g2_issues)

    # G3: Question Completeness (against BOTH contract snapshot & retrieval candidates) & Valid 5-Tier Status
    g3_issues: List[str] = []
    answers = qa_doc.get("answers", [])
    if not isinstance(answers, list):
        g3_issues.append("qa_answers.json 'answers' is not a list")
        answers = []
    snap_q_meta = {q["question_id"]: q for q in (snap.get("questions") or []) if isinstance(q, dict) and q.get("question_id")}
    expected_qids = list(snap_q_meta.keys()) if snap_q_meta else [r["question_id"] for r in ret_cand.get("retrievals", [])]
    # Also ensure every retrieval_candidates qid is included
    for r in ret_cand.get("retrievals", []):
        if r["question_id"] not in expected_qids:
            expected_qids.append(r["question_id"])
    ans_by_id = {a.get("question_id"): a for a in answers if isinstance(a, dict)}
    for qid in expected_qids:
        if qid not in ans_by_id:
            g3_issues.append(f"Missing answer for question_id '{qid}'")
    for ans in answers:
        if not isinstance(ans, dict):
            g3_issues.append("Malformed non-object entry in answers[]")
            continue
        qid = ans.get("question_id", "?")
        st = ans.get("support_status")
        if st not in VALID_STATUSES:
            g3_issues.append(f"{qid}: invalid support_status '{st}'")
        if not _as_nonempty_str(ans.get("answer_summary")):
            g3_issues.append(f"{qid}: empty answer_summary")
        if not _as_nonempty_str(ans.get("question")):
            g3_issues.append(f"{qid}: missing question text")
    add_gate("G3_question_and_search_completeness", len(g3_issues) == 0, f"answered={len(answers)}/{len(expected_qids)} questions", g3_issues)

    # G4: STRICT Type-Specific Coordinate, Version Label, Evidence ID & Verbatim Back-Link Check
    g4_issues: List[str] = []
    total_citations = 0
    verified_citations = 0
    disk_sha_cache: Dict[str, str] = {}
    raw_lines_cache: Dict[str, List[str]] = {}

    for ans in answers:
        if not isinstance(ans, dict):
            continue
        qid = ans.get("question_id", "?")
        for cl in ans.get("claims") or []:
            if not isinstance(cl, dict):
                continue
            cid = cl.get("claim_id", "?")
            for idx_c, cit in enumerate(cl.get("citations") or [], 1):
                total_citations += 1
                if not isinstance(cit, dict):
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: malformed non-dict citation")
                    continue
                if cit.get("resolution_error"):
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: {cit['resolution_error']}")
                    continue
                if cit.get("approximate_page_mapping"):
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: ERR_APPROXIMATE_PDF_PAGE_UNVERIFIED — fallback PDF page mapping cannot be claimed as strictly verified physical page")
                    continue

                fpath = cit.get("file_path") or ""
                quote = cit.get("verbatim_quote") or ""
                if not fpath or fpath not in files_by_rel:
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: unknown file_path '{fpath}'")
                    continue
                frec = files_by_rel[fpath]
                kind = (frec.get("sniff") or {}).get("detected_kind", "unknown")

                # Verify strict 12-hex sha256_prefix!
                cpref = str(cit.get("sha256_prefix") or "")
                fsha = str(frec.get("sha256") or "")
                if fsha:
                    if not _HEX12_RE.match(cpref) or cpref != fsha[:12]:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: sha256_prefix '{cpref}' missing, malformed, or mismatches inventory '{fsha[:12]}'")
                        continue

                # Verify explicit evidence_id matches file_path & coordinates in evidence_index.json!
                ceid = cit.get("evidence_id")
                if ceid:
                    if ceid not in chunks_by_eid:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: unknown evidence_id '{ceid}' not in evidence_index.json")
                        continue
                    ech = chunks_by_eid[ceid]
                    if ech.get("rel_path") != fpath:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: evidence_id '{ceid}' belongs to '{ech.get('rel_path')}', not '{fpath}'")
                        continue
                    if ech.get("approximate_page_mapping"):
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: evidence_id '{ceid}' relies on unverified approximate PDF page mapping")
                        continue

                # Verify declared version_label matches inventory (catches B02!)
                decl_vlabel = cit.get("version_label")
                true_vlabel = frec.get("version_label")
                if decl_vlabel is not None and true_vlabel is not None and str(decl_vlabel).strip() != str(true_vlabel).strip():
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: VERSION_LABEL_MISMATCH for '{fpath}': claimed='{decl_vlabel}' actual='{true_vlabel}'")
                    continue

                # Re-verify raw disk SHA-256 when input_dir is available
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
                if len(norm_q) < 4:
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: verbatim_quote missing or too short (<4 chars)")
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
                    # Enforce locator consistency for XLSX (catches lines:L21-L21 bug B-P0-01!)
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
                    # Check locator does not contradict line_range
                    m_loc_lr = re.search(r"lines\s*:\s*(L?\d+(?:\s*[-–]\s*L?\d+)?)", loc_str)
                    if m_loc_lr:
                        parsed_loc_lr = _parse_line_range(m_loc_lr.group(1))
                        if parsed_loc_lr and parsed_loc_lr != clr:
                            g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: locator '{loc_str}' contradicts line_range='{cit.get('line_range')}'")
                            continue
                    # STRICT raw line verification using unified GB18030/UTF-16/UTF-8 decoder (NO ±1 slack!)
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

    # G5: Version Hygiene & Citation Role Enum (fixes B-P0-05!)
    g5_issues: List[str] = []
    _hist_q_re = re.compile(
        r"(?:\bhistorical(?:ly)?\b|\bprevious(?:ly)?\b|\bold(?:er)?\s+version\b|\bsuperseded\b|\bprior\s+version\b|\bchanged\s+from\b|\bin\s+v\d+(?:\.\d+)*\b|历史|旧版|早期版本|之前|原版|曾用|变更前)",
        re.IGNORECASE,
    )
    for ans in answers:
        if not isinstance(ans, dict):
            continue
        qid = ans.get("question_id", "?")
        ans_st = ans.get("support_status")
        q_hist = bool(snap_q_meta.get(qid, {}).get("is_historical_scope")) or bool(_hist_q_re.search(str(ans.get("question") or "")))
        non_hist_primary_cits = 0
        all_ans_cits = 0
        for cl in ans.get("claims") or []:
            if not isinstance(cl, dict):
                continue
            cid = cl.get("claim_id", "?")
            for idx_c, cit in enumerate(cl.get("citations") or [], 1):
                if not isinstance(cit, dict):
                    continue
                all_ans_cits += 1
                role = str(cit.get("citation_role") or "primary_evidence").strip()
                if role not in VALID_ROLES:
                    g5_issues.append(f"{qid}/{cid}/cit#{idx_c}: invalid citation_role '{role}' (allowed: {sorted(VALID_ROLES)})")
                    continue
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
                    g5_issues.append(f"{qid}/{cid}/cit#{idx_c}: Cited unresolved fork_conflict '{fp}' as primary_evidence under status='supported'; use 'conflicting_evidence' + conflict_side_a/b.")
                if role in ("primary_evidence", "supporting_evidence", "admin_directive") and vs not in ("superseded", "draft_or_preprint", "obsolete_no_replacement"):
                    non_hist_primary_cits += 1
        # A non-historical question claiming 'supported' MUST have >=1 non-historical primary/supporting citation!
        if ans_st == "supported" and not q_hist and all_ans_cits > 0 and non_hist_primary_cits == 0:
            g5_issues.append(f"{qid}: non-historical question marked 'supported' relies solely on historical_comparison/historical_target citations without current canonical primary_evidence.")
    add_gate("G5_version_hygiene", len(g5_issues) == 0, f"Checked {total_citations} citations & roles against version_lineage.json", g5_issues)

    # G6: Strict 5-Tier Status & Independent Conflict Honesty (type-safe — fixes B-P0-05 & B-P0-07!)
    g6_issues: List[str] = []
    exc_paths = {str(e.get("path") or "") for e in exc_doc.get("exceptions", [])}
    for ans in answers:
        if not isinstance(ans, dict):
            continue
        qid = ans.get("question_id", "?")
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
                elif bfs in files_by_rel and files_by_rel[bfs].get("readable") and files_by_rel[bfs].get("extraction_status") == "indexed":
                    g6_issues.append(f"{qid}: blocked_file '{bfs}' is actually readable and indexed!")
            if not _as_nonempty_str(ug.get("recovery_action")):
                g6_issues.append(f"{qid}: blocked_by_access_or_format requires recovery_action")
        elif st == "conflicting_evidence":
            # Require >=2 TRULY INDEPENDENT citations (cannot slice two substrings of the SAME evidence_id / same sentence!)
            indep_units: List[Tuple[str, str, str]] = []
            for c in all_cits:
                unit_key = str(c.get("evidence_id") or f"{c.get('file_path')}::{c.get('locator')}")
                nq = _norm_quote(c.get("verbatim_quote") or "")
                # Distinct if different unit_key, OR same file/unit with completely non-overlapping quotes!
                is_dup = False
                for uk, _, oq in indep_units:
                    if uk == unit_key:
                        if not nq or not oq or (nq in oq) or (oq in nq):
                            is_dup = True
                            break
                if not is_dup:
                    indep_units.append((unit_key, str(c.get("file_path") or ""), nq))
            if len(indep_units) < 2:
                g6_issues.append(f"{qid}: conflicting_evidence requires >=2 TRULY INDEPENDENT evidence citations (found {len(indep_units)}; duplicating or substring-slicing the same evidence fails!)")
        elif st == "partially_supported":
            sup_cits = [c for cl in claims_l if (cl.get("support_status") or st) in ("supported", "partially_supported") for c in (cl.get("citations") or [])]
            if not sup_cits:
                g6_issues.append(f"{qid}: partially_supported requires >=1 verified citation for the supported portion")
            if not _as_nonempty_str(ug.get("missing_evidence")):
                g6_issues.append(f"{qid}: partially_supported requires explicit missing_evidence for the unsupported portion")
    add_gate("G6_five_tier_status_and_conflict_honesty", len(g6_issues) == 0, f"Validated 5-tier status invariants across {len(answers)} answers", g6_issues)

    # G7: 1-to-1 Claim Coverage + Role-Aware Scientific Quantity Verification (fixes B-P0-03 & B-P0-04!)
    g7_issues: List[str] = []
    total_claims = 0
    for ans in answers:
        if not isinstance(ans, dict):
            continue
        qid = ans.get("question_id", "?")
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

            # Role-aware quantity check: NEVER let historical_comparison quotes validate current primary claim values!
            claim_quants = _extract_quantities(ctext)
            if cits and claim_quants:
                roles_in_claim = {str(c.get("citation_role") or "primary_evidence") for c in cits}
                if "primary_evidence" in roles_in_claim or "supporting_evidence" in roles_in_claim:
                    authoritative_cits = [c for c in cits if str(c.get("citation_role") or "primary_evidence") in ("primary_evidence", "supporting_evidence", "admin_directive")]
                else:
                    authoritative_cits = cits

                cited_quants = []
                for c in authoritative_cits:
                    cited_quants.extend(_extract_quantities(c.get("verbatim_quote") or ""))

                # Catch citing non-numeric text ('sample') to back a numeric claim ('999 °C')!
                if not cited_quants and not cl.get("unit_conversion_note"):
                    g7_issues.append(f"{qid}/{cid}: UNSUPPORTED_NUMERIC_CLAIM — claim states {[q[2] for q in claim_quants]} but authoritative cited quotes contain ZERO matching quantities")
                    continue

                cited_by_unit: Dict[str, List[float]] = {}
                for val, unit, _ in cited_quants:
                    cited_by_unit.setdefault(unit, []).append(val)
                for val, unit, raw_q in claim_quants:
                    if unit in cited_by_unit:
                        # Direct SAME-UNIT contradiction ALWAYS fails (even if unit_conversion_note is set!)
                        if not any(math.isclose(val, cv, rel_tol=0.015, abs_tol=1e-6) for cv in cited_by_unit[unit]):
                            g7_issues.append(f"{qid}/{cid}: NUMERIC_CONTRADICTION — claim states '{raw_q}' but authoritative cited quotes have {cited_by_unit[unit]} {unit}")
                    elif cited_quants and not cl.get("unit_conversion_note"):
                        # Claim uses a unit (e.g. '12.5 mg') different from cited compound unit ('12.5 mg/mL') without conversion note!
                        g7_issues.append(f"{qid}/{cid}: UNIT_MISMATCH — claim states '{raw_q}' (unit '{unit}') not present among cited units {sorted(cited_by_unit.keys())} (add unit_conversion_note if converting)")
    add_gate("G7_claim_citation_and_numeric_consistency", len(g7_issues) == 0, f"Verified 1-to-1 coverage & role-aware scientific quantities across {total_claims} claims", g7_issues)

    # G8: Contract Conformance, Cross-Copy Alignment & Honest Final Status (fixes B-P0-06 & B-P0-07!)
    g8_issues: List[str] = []
    expected_cid = snap.get("case_id") or inv.get("case_id")
    if not result.get("case_id"):
        g8_issues.append("result.json missing case_id")
    elif expected_cid and result.get("case_id") != expected_cid:
        g8_issues.append(f"result.json case_id mismatch: expected '{expected_cid}', got '{result.get('case_id')}'")
    if result.get("answers") != answers:
        g8_issues.append("result.json['answers'] disagrees with qa_answers.json['answers']")

    cf_list = expected_contract_fields if expected_contract_fields is not None else (snap.get("output_contract_fields") or [])
    cf_types = snap.get("output_contract_types") or {}
    for cf in cf_list:
        if cf not in result:
            g8_issues.append(f"result.json missing output_contract field '{cf}'")
        elif _is_placeholder(result[cf]):
            g8_issues.append(f"result.json['{cf}'] contains placeholder or empty value")
        elif not _type_matches(result[cf], cf_types.get(cf)):
            g8_issues.append(f"result.json['{cf}'] violates expected contract type '{cf_types.get(cf)}'")

    prior_failed = any(not g["passed"] for g in gates)
    has_blocking = any(e.get("severity") in ("error", "critical") for e in exc_doc.get("exceptions", []))
    has_blocked_ans = any(isinstance(a, dict) and a.get("support_status") == "blocked_by_access_or_format" for a in answers)
    zero_indexed = inv.get("total_chunks_indexed", 0) == 0
    zero_qa = len(expected_qids) == 0 or len(answers) == 0
    if (prior_failed or has_blocking or has_blocked_ans or zero_indexed or zero_qa) and result.get("status") == "completed":
        g8_issues.append("Blocking exceptions, zero indexed chunks, zero QA items, or gate failures exist yet result.json claims 'completed'!")
    add_gate("G8_result_contract_and_honest_status", len(g8_issues) == 0, f"case_id={result.get('case_id')}, status={result.get('status')}, contract_fields={len(cf_list)}", g8_issues)

    overall = all(g["passed"] for g in gates)
    return {
        "overall_pass": overall,
        "passed_gates": sum(1 for g in gates if g["passed"]),
        "total_gates": len(gates),
        "verified_citations": verified_citations,
        "total_citations": total_citations,
        "gates": gates,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Independent 8-Gate verifier for research-kb-grounded-qa v2.0.1")
    ap.add_argument("--output-dir", default=".", help="Output directory")
    ap.add_argument("--input-dir", default=None, help="Optional input directory for raw disk SHA-256 & exact line verification")
    args = ap.parse_args()
    inp = pathlib.Path(args.input_dir) if args.input_dir else None
    rep = verify_qa_bundle(pathlib.Path(args.output_dir), inp)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
