#!/usr/bin/env python3
"""Four-entity document identity, administrative version DAG & provenance metadata engine (v2.0).

Separates:
  - document_id  : Logical scientific document / record
  - file_id      : Physical file artifact
  - content_id   : Exact raw byte SHA-256 identity
  - alias_id     : Registered alias / historical filename / path mapping

Key v2.0 upgrades (eliminating v1.0 flaws):
- Never linearizes partial administrative orders (A->C and B->C will NOT forge A->B!)
- Allows canonical_file_id = None for orphaned obsolete singletons and unresolved conflicts
- Separates administratively_supersedes vs content_revision_of vs alternate_representation_of vs alias_of
- Multi-format admin note & companion table parser (Markdown lists, Markdown tables, CSV/TSV, JSON, BibTeX, XLSX)
- Multi-value basename resolution (detects ambiguous basename references across folders!)
- Never treats PDF /Creator as author; restricts DOI scan to header; single-line version regex;
  deterministic sorted companion resolution; excludes truncated files from content-equivalence!
"""

from __future__ import annotations

import csv
import io
import json
import pathlib
import re
import unicodedata
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

from lib_common import (
    ADMIN_DIRECTIVE_RE,
    ADMIN_STRONG_NAME_RE,
    DATE_ISO_RE,
    DOI_RE,
    PROJECT_ID_RE,
    VERSION_TOKEN_RE,
    YEAR_RE,
    compute_text_diff_summary,
    jaccard_similarity,
    normalize_label,
    normalize_text_for_identity,
    sha256_text,
    tokenize_bilingual,
)


def classify_doc_type(rec: Dict[str, Any], text: str) -> Tuple[str, str]:
    kind = rec["sniff"]["detected_kind"]
    name = rec["filename"]
    if not rec["readable"] or not rec.get("authorized_for_processing", True) or rec["sniff"].get("is_corrupt") or rec["sniff"].get("is_empty"):
        return "quarantine", "content_integrity_check"
    if kind in ("zip", "tar", "gzip"):
        return "archive_source", "magic_bytes"
    if kind in ("png", "jpeg", "gif", "tiff", "svg"):
        return "figures_and_images", "magic_bytes"
    if kind in ("csv", "tsv", "xlsx", "sqlite"):
        low_head = text[:1600].lower()
        if any(k in low_head for k in ("author", "title", "doi", "filename", "alias", "version_status", "superseded", "canonical", "citation")):
            return "metadata_and_tables", "content_header_inspection"
        return "datasets_and_tables", "magic_bytes_and_content"
    if kind == "bibtex":
        return "bibliography", "content_bibtex_syntax"
    if kind in ("markdown", "text", "json", "yaml"):
        dir_hits = len(ADMIN_DIRECTIVE_RE.findall(text[:6000]))
        strong_name = bool(ADMIN_STRONG_NAME_RE.search(name))
        if dir_hits >= 2 or (strong_name and dir_hits >= 1):
            return "admin_notes_and_manifests", "content_directive_detection"
    if kind in ("pdf", "docx", "latex"):
        return "manuscripts_and_reports", "magic_bytes_and_content"
    if kind == "pptx":
        return "presentations", "magic_bytes"
    if kind in ("json", "yaml", "xml"):
        return "structured_records", "magic_bytes"
    return "documents_and_notes", "content_text_fallback"


# ---------------------------------------------------------------------------
# Companion Tables (CSV, TSV, JSON, BibTeX, XLSX) — Deterministic Sorted Index
# ---------------------------------------------------------------------------

def _parse_bibtex_entries(txt: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Balanced-brace BibTeX parser supporting single-line and nested-brace entries."""
    out: List[Tuple[str, Dict[str, Any]]] = []
    n = len(txt)
    i = 0
    while i < n:
        m = re.search(r"@(\w+)\s*\{", txt[i:])
        if not m:
            break
        entry_type = m.group(1).lower()
        body_start = i + m.end()
        depth = 1
        j = body_start
        while j < n and depth > 0:
            ch = txt[j]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            j += 1
        if depth != 0:
            break
        body = txt[body_start : j - 1]
        i = j
        if entry_type in ("comment", "preamble", "string"):
            continue
        comma = body.find(",")
        if comma == -1:
            continue
        citekey = body[:comma].strip()
        rest = body[comma + 1 :]
        fields: Dict[str, Any] = {"citekey": citekey, "entry_type": entry_type}
        k = 0
        m_len = len(rest)
        while k < m_len:
            fm = re.search(r"([A-Za-z_][\w-]*)\s*=\s*", rest[k:])
            if not fm:
                break
            fname = fm.group(1).lower()
            vpos = k + fm.end()
            while vpos < m_len and rest[vpos].isspace():
                vpos += 1
            if vpos >= m_len:
                break
            if rest[vpos] == "{":
                d2 = 1
                vstart = vpos + 1
                p = vstart
                while p < m_len and d2 > 0:
                    if rest[p] == "{":
                        d2 += 1
                    elif rest[p] == "}":
                        d2 -= 1
                    p += 1
                val = rest[vstart : p - 1]
                k = p
            elif rest[vpos] == '"':
                vstart = vpos + 1
                p = vstart
                while p < m_len and rest[p] != '"':
                    if rest[p] == "\\" and p + 1 < m_len:
                        p += 2
                        continue
                    p += 1
                val = rest[vstart:p]
                k = p + 1
            else:
                p = vpos
                while p < m_len and rest[p] not in ",\n\r":
                    p += 1
                val = rest[vpos:p]
                k = p + 1
            fields[fname] = re.sub(r"\s+", " ", val.strip())
        out.append((citekey, fields))
    return out


def extract_companion_metadata(
    records: List[Dict[str, Any]],
    extractions: Dict[str, Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Build deterministic sorted companion metadata lookup across CSV/TSV/JSON/BibTeX/XLSX.

    Separates exact relative paths from basename keys so 'x/a.txt' NEVER pollutes 'y/a.txt'!
    """
    by_key: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    bn_counts: Dict[str, int] = defaultdict(int)
    for rec in records:
        bn_counts[rec["filename"].lower()] += 1

    for rec in sorted(records, key=lambda r: r["rel_path"]):
        if not rec["readable"] or rec["sniff"].get("is_corrupt"):
            continue
        fid = rec["file_id"]
        kind = rec["sniff"]["detected_kind"]
        ext = extractions.get(fid) or {}
        txt = ext.get("text") or ""

        def index_row(locator: str, method: str, clean: Dict[str, Any]) -> None:
            keys: List[str] = []
            for fk in ("rel_path", "file_path", "filepath", "source_rel_path", "source_path", "relative_path", "document_path", "path", "filename", "file", "file_name", "doc_id", "id", "alias", "aliases", "old_name", "old_path", "canonical_file"):
                val = clean.get(fk)
                vals = val if isinstance(val, list) else ([val] if val is not None and str(val).strip() else [])
                for v in vals:
                    for part in re.split(r"[;,|]", str(v)):
                        p = part.strip().lower().replace("\\", "/")
                        if not p:
                            continue
                        if "/" in p:
                            keys.append(f"path:{p}")
                            bn = pathlib.PurePosixPath(p).name
                            # ONLY add basename fallback if basename is strictly UNIQUE in corpus!
                            if bn_counts.get(bn, 0) == 1:
                                keys.append(f"bn:{bn}")
                        else:
                            keys.append(f"path:{p}")
                            if bn_counts.get(p, 0) == 1:
                                keys.append(f"bn:{p}")
            for fk in ("doi",):
                v = clean.get(fk)
                if v and str(v).strip():
                    keys.append(f"doi:{str(v).strip().lower()}")
            for fk in ("title",):
                v = clean.get(fk)
                if v and len(str(v).strip()) >= 12:
                    keys.append(f"title:{str(v).strip().lower()}")
            seen_k: Set[str] = set()
            for k in keys:
                if k not in seen_k:
                    seen_k.add(k)
                    by_key[k].append({
                        "source_file": rec["rel_path"],
                        "source_file_id": fid,
                        "source_locator": locator,
                        "method": method,
                        "fields": clean,
                    })

        if kind in ("csv", "tsv") and txt.strip():
            delim = "\t" if kind == "tsv" else ","
            try:
                reader = csv.DictReader(io.StringIO(txt), delimiter=delim)
                for ridx, row in enumerate(reader, 2):
                    if isinstance(row, dict):
                        clean = {str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in row.items() if k}
                        index_row(f"row:{ridx}", f"companion_{kind}", clean)
            except Exception:
                pass

        elif kind == "xlsx":
            for xrow in ext.get("xlsx_rows") or []:
                index_row(f"sheet:{xrow['sheet']}, row:{xrow['row']} ({xrow['cell_range']})", "companion_xlsx", xrow["fields"])

        elif kind == "json" and txt.strip():
            try:
                obj = json.loads(txt)
                items: List[Tuple[str, Dict[str, Any]]] = []
                if isinstance(obj, list):
                    items = [(f"$[{i}]", it) for i, it in enumerate(obj) if isinstance(it, dict)]
                elif isinstance(obj, dict):
                    for lk in ("documents", "files", "records", "items", "entries", "library", "metadata", "aliases", "version_notes"):
                        if isinstance(obj.get(lk), list):
                            for i, it in enumerate(obj[lk]):
                                if isinstance(it, dict):
                                    items.append((f"$.{lk}[{i}]", it))
                    if not items and any(k in obj for k in ("title", "filename", "file", "doi", "authors", "alias")):
                        items.append(("$", obj))
                for loc, it in items:
                    clean = {str(k).strip().lower(): v for k, v in it.items()}
                    index_row(loc, "companion_json", clean)
            except Exception:
                pass

        elif kind == "bibtex" and txt.strip():
            for citekey, fields in _parse_bibtex_entries(txt):
                index_row(f"bibtex:@{citekey}", "companion_bibtex", fields)

    return by_key


def extract_provenance_metadata(
    rec: Dict[str, Any],
    ext: Dict[str, Any],
    companion_index: Dict[str, List[Dict[str, Any]]],
    mapping_spec: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Extract provenance-tagged metadata with v2.0 bug fixes (no PDF /Creator-as-author,
    header-only DOI, single-line version regex, deterministic companion priority)."""
    text = ext.get("text") or ""
    emb = ext.get("embedded_meta") or {}
    rel_path = rec["rel_path"]
    filename = rec["filename"]
    kind = rec["sniff"]["detected_kind"]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    def field_obj(val: Any, src_file: str, locator: str, method: str, confidence: str = "high") -> Dict[str, Any]:
        return {"value": val, "source_file": src_file, "source_locator": locator, "method": method, "confidence": confidence}

    def missing_obj(reason: str) -> Dict[str, Any]:
        return {"value": None, "source_file": None, "source_locator": None, "method": None, "confidence": "none", "missing_reason": reason}

    fields: Dict[str, Dict[str, Any]] = {}
    conflicts: List[Dict[str, Any]] = []

    # Enforce disclosure restriction: NEVER leak raw identifying text from restricted files into metadata catalogs!
    if not rec.get("authorized_for_disclosure", True):
        for fn in ("title", "authors", "year", "document_date", "embedded_file_date", "doi", "project_id", "internal_version", "retention_policy", "instrument_or_source"):
            fields[fn] = missing_obj("Redacted: authorized_for_disclosure=false.")
        fields["access_scope"] = field_obj("restricted_no_disclosure", rel_path, "policy:authorized_for_disclosure", "disclosure_policy", "high")
        fields["doc_type"] = field_obj("documents_and_notes", rel_path, "policy:authorized_for_disclosure", "disclosure_policy", "high")
        return {"fields": fields, "conflicts": [], "companion_matches": []}

    # 1. Title
    title_val = None
    if emb.get("title") and len(str(emb["title"]).strip()) >= 3:
        title_val = field_obj(str(emb["title"]).strip(), rel_path, "embedded_metadata:title", f"{ext.get('method')}_meta", "high")
    if title_val is None and lines:
        m_tex = re.search(r"\\title\{([^}]{3,300})\}", text[:3000])
        m_kv = re.search(r"(?:^|\n)[ \t]*(?:Title|标题|题目)[ \t]*[:：][ \t]*([^\n]{3,240})", text[:2500], re.IGNORECASE)
        m_h1 = re.search(r"(?:^|\n)[ \t]*#[ \t]+([^\n]{3,240})", text[:2500])
        if m_tex:
            title_val = field_obj(m_tex.group(1).strip(), rel_path, "content:latex_title", "content_regex", "high")
        elif m_kv:
            title_val = field_obj(m_kv.group(1).strip(), rel_path, "content:title_field", "content_regex", "high")
        elif m_h1:
            title_val = field_obj(m_h1.group(1).strip(), rel_path, "content:markdown_h1", "content_regex", "high")
        else:
            for idx_ln, ln in enumerate(lines[:8], 1):
                if 5 <= len(ln) <= 220 and not ln.startswith(("---", "===", "{", "[", "http", "doi:", "10.", "Version:", "Date:")):
                    title_val = field_obj(ln, rel_path, f"content:nonempty_line:{idx_ln}", "content_first_heading", "medium")
                    break
    fields["title"] = title_val or missing_obj("No title found in embedded metadata or readable text content.")

    # 2. Authors — NEVER use PDF /Creator (which stores creation software like Word/LaTeX)!
    auth_val = None
    allowed_emb_author_keys = ("author", "authors") if kind == "pdf" else ("author", "creator", "authors")
    for ak in allowed_emb_author_keys:
        if emb.get(ak) and len(str(emb[ak]).strip()) >= 2:
            auth_val = field_obj(str(emb[ak]).strip(), rel_path, f"embedded_metadata:{ak}", f"{ext.get('method')}_meta", "high")
            break
    if auth_val is None and text:
        m_tex_a = re.search(r"\\author\{([^}]{2,300})\}", text[:3000])
        m_a = re.search(r"(?:^|\n)[ \t]*(?:Authors?|作者|By|Owner|负责人)[ \t]*[:：][ \t]*([^\n]{2,240})", text[:3000], re.IGNORECASE)
        if m_tex_a:
            auth_val = field_obj(m_tex_a.group(1).strip(), rel_path, "content:latex_author", "content_regex", "high")
        elif m_a:
            auth_val = field_obj(m_a.group(1).strip(), rel_path, "content:author_field", "content_regex", "high")
    fields["authors"] = auth_val or missing_obj("No author metadata found in file properties or document header.")

    # 3. DOI — Scan ONLY document header region (first 2,500 chars, before References) to avoid citing other papers' DOIs!
    header_region = re.split(r"\n#*\s*(?:References|Bibliography|参考文献)\b", text[:4000], flags=re.IGNORECASE)[0][:2500]
    m_doi_labeled = re.search(r"(?:DOI|doi)[ \t]*[:：]?[ \t]*(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)", header_region)
    m_doi = m_doi_labeled or DOI_RE.search(header_region)
    fields["doi"] = (
        field_obj(m_doi.group(1).rstrip(".,;)"), rel_path, "content:header_doi", "content_regex", "high")
        if m_doi
        else missing_obj("No document-header DOI found in readable content.")
    )

    # 4. Document Date & Year — Distinguish explicit content date vs embedded file timestamp!
    date_val = None
    year_val = None
    m_d = re.search(r"(?:^|\n)[ \t]*(?:Date|Updated|Revised|Published|日期|修订日期|更新日期)[ \t]*[:：][ \t]*([^\n]{4,60})", text[:3000], re.IGNORECASE)
    if m_d:
        date_val = field_obj(m_d.group(1).strip(), rel_path, "content:date_field", "content_regex", "high")
        ym = YEAR_RE.search(m_d.group(1))
        if ym:
            year_val = field_obj(ym.group(1), rel_path, "content:date_field", "content_regex", "high")
    if date_val is None:
        m_iso = DATE_ISO_RE.search(header_region)
        if m_iso:
            date_val = field_obj(m_iso.group(1), rel_path, "content:header_iso_date", "content_regex", "medium")
            year_val = field_obj(m_iso.group(1)[:4], rel_path, "content:header_iso_date", "content_regex", "medium")
    emb_date_val = None
    for dk in ("moddate", "creationdate", "modified", "created"):
        if emb.get(dk):
            emb_date_val = field_obj(str(emb[dk]), rel_path, f"embedded_metadata:{dk}", f"{ext.get('method')}_meta", "low")
            break
    fields["document_date"] = date_val or missing_obj("No explicit document date in readable header content.")
    fields["embedded_file_date"] = emb_date_val or missing_obj("No embedded file creation/modification timestamp.")
    fields["year"] = year_val or missing_obj("No explicit publication/document year in content header.")

    # 5. Project ID & Single-Line Internal Version (NEVER spans across newline!)
    m_prj = PROJECT_ID_RE.search(text[:5000])
    fields["project_id"] = (
        field_obj(m_prj.group(1), rel_path, "content:project_id", "content_regex", "high")
        if m_prj
        else missing_obj("No project identifier found inside document content.")
    )
    m_ver = re.search(
        r"(?:^|\n)[ \t]*(?:Version|Rev(?:ision)?|版本|修订版)[ \t]*[:：]?[ \t]*([Vv]?\d+(?:\.\d+)*(?:[ \t]*[-–(][A-Za-z\u4e00-\u9fff0-9_]{1,20}\)?)?)(?=[ \t]*(?:\n|$))",
        text[:3500],
        re.IGNORECASE,
    )
    fields["internal_version"] = (
        field_obj(m_ver.group(1).strip(), rel_path, "content:version_header", "content_regex", "high")
        if m_ver
        else missing_obj("No explicit version marker found inside document content.")
    )

    # 6. Deterministic Ordered Companion Cross-Check (exact rel_path > unique basename > doi > title)
    # Keep version-specific fields isolated to exact file/DOI matches (NEVER bleed project_id/version from v2 onto v1 via loose shared title!)
    exact_lookups: List[str] = [f"path:{rel_path.lower()}", f"bn:{filename.lower()}"]
    if fields["doi"]["value"]:
        exact_lookups.append(f"doi:{str(fields['doi']['value']).lower()}")
    loose_lookups: List[str] = []
    if fields["title"]["value"] and len(str(fields["title"]["value"]).strip()) >= 12:
        loose_lookups.append(f"title:{str(fields['title']['value']).lower()}")

    companion_hits: List[Tuple[Dict[str, Any], bool]] = []
    seen_hits: Set[Tuple[str, str]] = set()
    for lk in exact_lookups:
        for hit in sorted(companion_index.get(lk, []), key=lambda h: (h["source_file"], h["source_locator"])):
            sig = (hit["source_file"], hit["source_locator"])
            if sig not in seen_hits and hit["source_file"] != rel_path:
                seen_hits.add(sig)
                companion_hits.append((hit, True))
    for lk in loose_lookups:
        for hit in sorted(companion_index.get(lk, []), key=lambda h: (h["source_file"], h["source_locator"])):
            sig = (hit["source_file"], hit["source_locator"])
            if sig not in seen_hits and hit["source_file"] != rel_path:
                seen_hits.add(sig)
                companion_hits.append((hit, False))

    field_aliases: Dict[str, List[str]] = {
        "title": ["title", "doc_title", "标题"],
        "authors": ["authors", "author", "creator", "作者"],
        "year": ["year", "pub_year", "年份"],
        "doi": ["doi"],
        "project_id": ["project_id", "project", "grant", "项目号"],
        "internal_version": ["version", "version_label", "rev", "版本"],
        "access_scope": ["access", "access_scope", "permission", "visibility", "权限"],
        "retention_policy": ["retention", "retention_policy", "preservation", "保存期限"],
        "instrument_or_source": ["instrument", "source", "origin", "provenance", "仪器", "来源"],
    }
    # Merge any extra column aliases declared in templates/metadata_mapping.json!
    if isinstance(mapping_spec, dict) and isinstance(mapping_spec.get("fields"), dict):
        for fname, fspec in mapping_spec["fields"].items():
            if isinstance(fspec, dict) and isinstance(fspec.get("companion_columns"), list):
                existing_cols = field_aliases.setdefault(fname, [])
                for col in fspec["companion_columns"]:
                    cs = str(col).strip().lower()
                    if cs and cs not in existing_cols:
                        existing_cols.append(cs)

    _VERSION_SPECIFIC_FIELDS = {"project_id", "internal_version", "year", "document_date", "access_scope", "retention_policy", "instrument_or_source"}
    for target_field, cand_keys in field_aliases.items():
        if target_field not in fields:
            fields[target_field] = missing_obj(f"Not present in file content for '{target_field}'.")
        for hit, is_exact_match in companion_hits:
            if not is_exact_match and target_field in _VERSION_SPECIFIC_FIELDS:
                continue
            hf = hit["fields"]
            for ck in cand_keys:
                val = hf.get(ck)
                if val is not None and str(val).strip():
                    sval = str(val).strip()
                    if fields[target_field]["value"] is None:
                        fields[target_field] = field_obj(sval, hit["source_file"], hit["source_locator"], hit["method"], "medium")
                    else:
                        cur_n = normalize_label(str(fields[target_field]["value"]))
                        new_n = normalize_label(sval)
                        if cur_n and new_n and cur_n != new_n and cur_n not in new_n and new_n not in cur_n:
                            conflicts.append({
                                "field": target_field,
                                "primary_value": fields[target_field]["value"],
                                "primary_source": f"{fields[target_field]['source_file']}@{fields[target_field]['source_locator']}",
                                "conflicting_value": sval,
                                "conflicting_source": f"{hit['source_file']}@{hit['source_locator']}",
                                "resolution": "kept_actual_document_content_over_companion_label",
                            })
                    break

    doc_type, doc_type_method = classify_doc_type(rec, text)
    fields["doc_type"] = field_obj(doc_type, rel_path, "sniff+content", doc_type_method, "high")

    return {
        "fields": fields,
        "conflicts": conflicts,
        "companion_matches": [{"source_file": h["source_file"], "source_locator": h["source_locator"], "exact_match": ex} for h, ex in companion_hits],
    }


# ---------------------------------------------------------------------------
# Multi-Format Administrative Note & Alias Table Directive Extractor
# ---------------------------------------------------------------------------

def _resolve_file_ref(
    token: str,
    rel_map: Dict[str, str],
    basename_multi: Dict[str, List[str]],
    stem_multi: Dict[str, List[str]],
) -> Tuple[Optional[str], Optional[List[str]]]:
    """Resolve a filename/path reference with ambiguity detection.

    Returns (unique_file_id, ambiguous_candidates_list_or_None).
    """
    t = token.strip().strip("`\"'()[]<>.,;:")
    if not t:
        return None, None
    t_low = t.lower()
    if t_low in rel_map:
        return rel_map[t_low], None
    bn = pathlib.PurePosixPath(t_low).name
    if bn in basename_multi:
        cands = basename_multi[bn]
        return (cands[0], None) if len(cands) == 1 else (None, cands)
    if t_low in stem_multi:
        cands = stem_multi[t_low]
        return (cands[0], None) if len(cands) == 1 else (None, cands)
    return None, None


_NEGATION_RE = re.compile(
    r"(?:\b(?:does\s+not|do\s+not|did\s+not|not|never|neither|no\s+longer)\s+(?:supersede|replace|override|alias)|并不(?:替代|取代)|未(?:替代|取代)|不(?:替代|取代)|并非别名)",
    re.IGNORECASE,
)


def _extract_markdown_table_rows(txt: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Parse Markdown pipe tables (`| col1 | col2 |` + separator row) into structured row dicts."""
    lines = txt.splitlines()
    out: List[Tuple[str, Dict[str, Any]]] = []
    i = 0
    while i + 2 < len(lines):
        h_ln = lines[i].strip()
        sep_ln = lines[i + 1].strip()
        if "|" in h_ln and "|" in sep_ln and re.match(r"^\|?\s*[:\-]{2,}[\s|:\-]*$", sep_ln):
            headers = [c.strip().lower().strip("`*") for c in h_ln.strip("|").split("|")]
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                cells = [c.strip().strip("`") for c in lines[j].strip().strip("|").split("|")]
                if any(cells):
                    row_d = {headers[k]: (cells[k] if k < len(cells) else "") for k in range(len(headers)) if headers[k]}
                    if row_d:
                        out.append((f"md_table:L{j + 1}", row_d))
                j += 1
            i = j
        else:
            i += 1
    return out


def extract_admin_directives(
    records: List[Dict[str, Any]],
    extractions: Dict[str, Dict[str, Any]],
    metadata_map: Dict[str, Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Parse administrative directives from Markdown lists/tables, TXT, CSV/TSV, JSON, and XLSX.

    Returns (directives, ambiguity_warnings).
    """
    rel_map: Dict[str, str] = {r["rel_path"].lower(): r["file_id"] for r in records}
    basename_multi: Dict[str, List[str]] = defaultdict(list)
    stem_multi: Dict[str, List[str]] = defaultdict(list)
    for r in sorted(records, key=lambda x: x["rel_path"]):
        basename_multi[r["filename"].lower()].append(r["file_id"])
        st = pathlib.PurePosixPath(r["filename"]).stem.lower()
        if len(st) >= 4:
            stem_multi[st].append(r["file_id"])

    # Candidate strings sorted longest first
    name_tokens = sorted(
        set(list(rel_map.keys()) + list(basename_multi.keys())),
        key=len,
        reverse=True,
    )

    directives: List[Dict[str, Any]] = []
    ambiguities: List[Dict[str, Any]] = []

    def _emit_structured_rows(r: Dict[str, Any], structured_rows: List[Tuple[str, Dict[str, Any]]]) -> None:
        for loc, row in structured_rows:
            file_self = str(row.get("filename") or row.get("file") or row.get("rel_path") or row.get("path") or "").strip()
            sup_target = str(row.get("supersedes") or row.get("replaces") or "").strip()

            newer_ref = str(
                row.get("canonical_file")
                or row.get("new_file")
                or row.get("superseding_file")
                or row.get("replaced_by")
                or row.get("superseded_by")
                or row.get("current_file")
                or row.get("target_file")
                or ""
            ).strip()
            older_ref = str(
                row.get("old_file")
                or row.get("superseded_file")
                or ""
            ).strip()

            if file_self and sup_target and not newer_ref:
                newer_ref = file_self
                older_ref = sup_target
            elif not older_ref and file_self and file_self.lower() != newer_ref.lower():
                older_ref = file_self

            raw_aliases = row.get("aliases") if isinstance(row.get("aliases"), list) else None
            alias_str = str(row.get("alias") or row.get("alias_name") or row.get("old_name") or row.get("old_path") or ("" if raw_aliases is not None else (row.get("aliases") or ""))).strip()
            alias_list: List[str] = []
            if raw_aliases is not None:
                alias_list.extend(str(x).strip() for x in raw_aliases if str(x).strip())
            if alias_str:
                alias_list.extend(p.strip() for p in re.split(r"[;,|]", alias_str) if p.strip())

            status_val = str(row.get("status") or row.get("version_status") or "").strip().lower()
            doc_id_hint = str(row.get("doc_id") or row.get("document_id") or "").strip()

            if newer_ref and older_ref and newer_ref.lower() != older_ref.lower():
                nf, n_amb = _resolve_file_ref(newer_ref, rel_map, basename_multi, stem_multi)
                of, o_amb = _resolve_file_ref(older_ref, rel_map, basename_multi, stem_multi)
                if n_amb or o_amb:
                    ambiguities.append({"error_code": "ERR_AMBIGUOUS_BASENAME_REF", "source": f"{r['rel_path']}@{loc}", "refs": [newer_ref, older_ref], "candidates": n_amb or o_amb})
                elif nf and of and nf != of:
                    directives.append({
                        "source_file": r["rel_path"], "source_locator": loc, "excerpt": json.dumps(row, ensure_ascii=False)[:260],
                        "relation": "administratively_supersedes", "ordered_pair": [nf, of], "alias_label": None,
                    })

            alias_target_ref = newer_ref or older_ref or file_self
            if alias_list and alias_target_ref:
                tf, t_amb = _resolve_file_ref(alias_target_ref, rel_map, basename_multi, stem_multi)
                if t_amb:
                    ambiguities.append({"error_code": "ERR_AMBIGUOUS_BASENAME_REF", "source": f"{r['rel_path']}@{loc}", "refs": [alias_target_ref], "candidates": t_amb})
                elif tf:
                    for al_item in alias_list:
                        if al_item.lower() == alias_target_ref.lower():
                            continue
                        af, a_amb = _resolve_file_ref(al_item, rel_map, basename_multi, stem_multi)
                        if a_amb:
                            ambiguities.append({"error_code": "ERR_AMBIGUOUS_BASENAME_REF", "source": f"{r['rel_path']}@{loc}", "refs": [al_item, alias_target_ref], "candidates": a_amb})
                        else:
                            directives.append({
                                "source_file": r["rel_path"], "source_locator": loc, "excerpt": json.dumps(row, ensure_ascii=False)[:260],
                                "relation": "alias_of", "ordered_pair": [tf, af] if (af and af != tf) else [tf, tf], "alias_label": al_item,
                            })
            if doc_id_hint and alias_target_ref:
                tf, _ = _resolve_file_ref(alias_target_ref, rel_map, basename_multi, stem_multi)
                if tf:
                    directives.append({
                        "source_file": r["rel_path"], "source_locator": loc, "excerpt": json.dumps(row, ensure_ascii=False)[:260],
                        "relation": "alias_of", "ordered_pair": [tf, tf], "alias_label": doc_id_hint,
                    })

            status_target_ref = file_self or older_ref or newer_ref
            if status_target_ref and status_val in ("obsolete", "deprecated", "retracted", "作废", "废弃", "淘汰"):
                of, o_amb = _resolve_file_ref(status_target_ref, rel_map, basename_multi, stem_multi)
                if o_amb:
                    ambiguities.append({"error_code": "ERR_AMBIGUOUS_BASENAME_REF", "source": f"{r['rel_path']}@{loc}", "refs": [status_target_ref], "candidates": o_amb})
                elif of:
                    directives.append({
                        "source_file": r["rel_path"], "source_locator": loc, "excerpt": json.dumps(row, ensure_ascii=False)[:260],
                        "relation": "mark_obsolete", "ordered_pair": [of, of], "alias_label": None,
                    })
            elif status_target_ref and status_val in ("canonical", "canonical_current", "active", "current", "authoritative", "现行", "权威"):
                cf, c_amb = _resolve_file_ref(status_target_ref, rel_map, basename_multi, stem_multi)
                if c_amb:
                    ambiguities.append({"error_code": "ERR_AMBIGUOUS_BASENAME_REF", "source": f"{r['rel_path']}@{loc}", "refs": [status_target_ref], "candidates": c_amb})
                elif cf:
                    directives.append({
                        "source_file": r["rel_path"], "source_locator": loc, "excerpt": json.dumps(row, ensure_ascii=False)[:260],
                        "relation": "mark_canonical", "ordered_pair": [cf, cf], "alias_label": None,
                    })

    for r in sorted(records, key=lambda x: x["rel_path"]):
        if not r["readable"] or r["sniff"].get("is_corrupt"):
            continue
        fid = r["file_id"]
        kind = r["sniff"]["detected_kind"]
        ext = extractions.get(fid) or {}
        txt = ext.get("text") or ""
        doc_type = metadata_map[fid]["fields"]["doc_type"]["value"]

        # 1. Structured table rows (CSV/TSV/XLSX/JSON) with explicit alias/supersedes/status columns!
        structured_rows: List[Tuple[str, Dict[str, Any]]] = []
        parsed_structured_json = False
        if kind in ("csv", "tsv") and txt.strip():
            delim = "\t" if kind == "tsv" else ","
            try:
                for ridx, row in enumerate(csv.DictReader(io.StringIO(txt), delimiter=delim), 2):
                    if isinstance(row, dict):
                        structured_rows.append((f"row:{ridx}", {str(k).strip().lower(): (str(v).strip() if v else "") for k, v in row.items() if k}))
            except Exception:
                pass
        elif kind == "xlsx":
            for xr in ext.get("xlsx_rows") or []:
                structured_rows.append((f"sheet:{xr['sheet']}, row:{xr['row']}", xr["fields"]))
        elif kind == "json" and txt.strip():
            try:
                obj = json.loads(txt)
                parsed_structured_json = True
                if isinstance(obj, list):
                    for i, it in enumerate(obj):
                        if isinstance(it, dict):
                            structured_rows.append((f"$[{i}]", {str(k).strip().lower(): v for k, v in it.items()}))
                elif isinstance(obj, dict):
                    for lk in ("aliases", "version_notes", "directives", "supersessions", "documents", "records", "files"):
                        if isinstance(obj.get(lk), list):
                            for i, it in enumerate(obj[lk]):
                                if isinstance(it, dict):
                                    structured_rows.append((f"$.{lk}[{i}]", {str(k).strip().lower(): v for k, v in it.items()}))
                    if not structured_rows and any(k in obj for k in ("canonical_file", "supersedes", "alias", "aliases", "superseded_file")):
                        structured_rows.append(("$", {str(k).strip().lower(): v for k, v in obj.items()}))
            except Exception:
                pass

        if structured_rows:
            _emit_structured_rows(r, structured_rows)

        # NEVER fall through to prose regex on valid structured JSON!
        if parsed_structured_json:
            continue

        # 2. Markdown tables + Text / Markdown prose in administrative notes
        if doc_type != "admin_notes_and_manifests" and kind not in ("markdown", "text"):
            continue
        if doc_type != "admin_notes_and_manifests" and len(ADMIN_DIRECTIVE_RE.findall(txt[:6000])) < 2:
            continue

        md_table_rows = _extract_markdown_table_rows(txt)
        md_table_lines: Set[int] = set()
        if md_table_rows:
            _emit_structured_rows(r, md_table_rows)
            for loc, _ in md_table_rows:
                m_l = re.search(r"L(\d+)$", loc)
                if m_l:
                    md_table_lines.add(int(m_l.group(1)))

        for lno, line in enumerate(txt.splitlines(), 1):
            if lno in md_table_lines:
                continue
            ln = line.strip()
            if not ln or len(ln) > 700:
                continue
            if not ADMIN_DIRECTIVE_RE.search(ln) and "|" not in ln:
                continue
            if _NEGATION_RE.search(ln):
                continue

            low = ln.lower()
            mentioned: List[Tuple[int, str, Optional[str], Optional[List[str]]]] = []
            used_spans: List[Tuple[int, int]] = []
            for cand in name_tokens:
                if len(cand) < 4:
                    continue
                pos = low.find(cand)
                if pos != -1:
                    span = (pos, pos + len(cand))
                    if not any(not (span[1] <= u[0] or span[0] >= u[1]) for u in used_spans):
                        used_spans.append(span)
                        rfid, amb = _resolve_file_ref(cand, rel_map, basename_multi, stem_multi)
                        if rfid != fid:
                            mentioned.append((pos, cand, rfid, amb))
            mentioned.sort(key=lambda x: x[0])
            if not mentioned:
                continue

            has_amb = False
            for _, tok, rfid, amb in mentioned:
                if amb:
                    has_amb = True
                    ambiguities.append({
                        "error_code": "ERR_AMBIGUOUS_BASENAME_REF",
                        "source": f"{r['rel_path']}#L{lno}",
                        "token": tok,
                        "candidates": amb,
                        "excerpt": ln[:240],
                    })
            if has_amb:
                continue

            valid_m = [(pos, tok, rfid) for pos, tok, rfid, _ in mentioned if rfid]
            if not valid_m:
                continue

            relation = "note_mention"
            pair: Optional[List[str]] = None
            if len(valid_m) >= 2:
                f1, f2 = valid_m[0][2], valid_m[1][2]
                if f1 == f2:
                    continue
                if re.search(r"(superseded\s+by|replaced\s+by|被.*?(?:替代|取代|覆盖))", low):
                    relation, pair = "administratively_supersedes", [f2, f1]
                elif re.search(r"(supersede[sd]?|replace[sd]?|替代|取代|覆盖)", low):
                    relation, pair = "administratively_supersedes", [f1, f2]
                elif re.search(r"(alias|same\s+as|renamed\s+from|duplicate\s+of|别名|副本|改名自|原名)", low):
                    relation, pair = "alias_of", [f2, f1] if re.search(r"(alias\s+of|duplicate\s+of|renamed\s+from|副本|改名自)", low) else [f1, f2]
            elif len(valid_m) == 1:
                f1 = valid_m[0][2]
                if re.search(r"(obsolete|deprecated|retracted|do\s+not\s+use|作废|废弃|淘汰|停用)", low):
                    relation, pair = "mark_obsolete", [f1, f1]
                elif re.search(r"(canonical|authoritative|active\s+record|latest\s+approved|现行|权威|正式定稿)", low):
                    relation, pair = "mark_canonical", [f1, f1]

            if relation != "note_mention":
                directives.append({
                    "source_file": r["rel_path"],
                    "source_locator": f"L{lno}",
                    "excerpt": ln[:300],
                    "relation": relation,
                    "ordered_pair": pair,
                    "alias_label": None,
                })

    return directives, ambiguities


# ---------------------------------------------------------------------------
# Four-Entity Identity Graph & Partial-Order Administrative Version Engine
# ---------------------------------------------------------------------------

def _normalize_stem(filename: str) -> str:
    stem = unicodedata.normalize("NFKC", pathlib.PurePosixPath(filename).stem).lower()
    stem = re.sub(r"[\s_\-.]*(?:v|ver|version|rev|revision|r)[ \t]*\d+(?:\.\d+)*", "", stem)
    stem = re.sub(r"[\s_\-.]*(?:final|draft|copy|backup|bak|old|new|latest|revised|updated|fixed|clean|signed|approved|obsolete|deprecated|副本|备份|旧版|新版|定稿|草稿|修订)", "", stem)
    stem = re.sub(r"[\s_\-.]*\(\d+\)$", "", stem)
    stem = re.sub(r"[\s_\-.]*(?:19|20)\d{2}[-_.]?\d{2}[-_.]?\d{2}", "", stem)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", stem).strip("_") or "unnamed"


def _parse_ver_tuple(val: Any) -> Optional[Tuple[int, ...]]:
    if val is None or val == "":
        return None
    sval = str(val).strip()
    if not sval:
        return None
    m = VERSION_TOKEN_RE.search(sval)
    s = (m.group(1) or m.group(2)) if m else None
    if not s:
        m2 = re.search(r"(\d+(?:\.\d+)*)", sval)
        s = m2.group(1) if m2 else None
    if not s:
        return None
    try:
        return tuple(int(p) for p in s.split("."))
    except Exception:
        return None


def build_library_identity(
    records: List[Dict[str, Any]],
    extractions: Dict[str, Dict[str, Any]],
    metadata_map: Dict[str, Dict[str, Any]],
    verified_decisions: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Construct 4-entity identity model + partial-order administrative/content DAG.

    If `verified_decisions` is provided (Stage 3), rebuilds the ENTIRE identity &
    version graph cleanly from scratch with ZERO appended duplicate edges or cycles!
    """
    by_id = {r["file_id"]: r for r in records}
    texts = {fid: (extractions.get(fid) or {}).get("text", "") for fid in by_id}
    directives, ambiguities = extract_admin_directives(records, extractions, metadata_map)

    # Merge explicit Stage-2 verified version/alias/split decisions as highest-authority P0 directives!
    by_rel_id = {r["rel_path"]: r["file_id"] for r in records}

    def _ref_to_fid(val: Any) -> Optional[str]:
        if not val:
            return None
        s = str(val).strip()
        if s in by_id:
            return s
        return by_rel_id.get(s)

    decision_overrides_supersedes: List[Tuple[str, str, str]] = []
    decision_replaces_pair: Set[frozenset] = set()
    decision_retract_edges: Set[Tuple[str, str]] = set()
    decision_separate_pairs: Set[frozenset] = set()
    decision_obsolete: Set[str] = set()
    decision_canonical: Set[str] = set()
    decision_aliases: List[Tuple[str, str, str]] = []
    decision_outcomes: List[Dict[str, Any]] = []

    for dec in verified_decisions or []:
        if not isinstance(dec, dict):
            continue
        rel = dec.get("relation") or dec.get("decision") or dec.get("action")
        newer = _ref_to_fid(dec.get("newer_file_id") or dec.get("canonical_file_id") or dec.get("newer_file") or dec.get("canonical_file"))
        older = _ref_to_fid(dec.get("older_file_id") or dec.get("alias_file_id") or dec.get("older_file") or dec.get("alias_file"))
        reason = str(dec.get("reason") or dec.get("evidence_source") or "verified_decision")
        if rel in ("separate_documents", "split_documents", "do_not_merge"):
            raw_list = dec.get("file_ids") or dec.get("files") or ([newer, older] if (newer and older) else [])
            fids = [x for x in (_ref_to_fid(v) for v in raw_list) if x]
            if len(fids) >= 2:
                for idx_a in range(len(fids)):
                    for idx_b in range(idx_a + 1, len(fids)):
                        decision_separate_pairs.add(frozenset((fids[idx_a], fids[idx_b])))
                decision_outcomes.append({"decision": dec, "status": "applied"})
            else:
                decision_outcomes.append({"decision": dec, "status": "rejected", "reason": "separate_documents_requires_at_least_2_valid_files"})
        elif rel in ("administratively_supersedes", "supersedes", "content_revision_of") and newer and older and newer != older:
            decision_overrides_supersedes.append((newer, older, f"{rel}:{reason}"))
            decision_replaces_pair.add(frozenset((newer, older)))
            decision_outcomes.append({"decision": dec, "status": "applied"})
        elif rel in ("remove_edge", "retract_edge") and newer and older:
            decision_retract_edges.add((newer, older))
            decision_outcomes.append({"decision": dec, "status": "applied"})
        elif rel == "mark_obsolete" and (older or newer):
            tgt = older or newer
            if tgt:
                decision_obsolete.add(tgt)
                decision_outcomes.append({"decision": dec, "status": "applied"})
        elif rel == "mark_canonical" and (newer or older):
            tgt = newer or older
            if tgt:
                decision_canonical.add(tgt)
                decision_outcomes.append({"decision": dec, "status": "applied"})
        elif rel == "alias_of" and newer and older and newer != older:
            decision_aliases.append((newer, older, reason))
            decision_outcomes.append({"decision": dec, "status": "applied"})
        else:
            decision_outcomes.append({"decision": dec, "status": "rejected", "reason": "unknown_relation_or_invalid_file_ids"})

    # Filter out auto-detected admin directives contradicted by explicit verified decisions
    # INCLUDING transitive reverse paths (e.g., auto A->B->C contradicted by explicit C->A -> fixes A-P0-05!)
    promoted_newer_ids: Set[str] = {nw for nw, _, _ in decision_overrides_supersedes} | decision_canonical
    demoted_older_ids: Set[str] = {ol for _, ol, _ in decision_overrides_supersedes} | decision_obsolete
    auto_directives: List[Dict[str, Any]] = []
    for d in directives:
        op = d.get("ordered_pair")
        if op and len(op) == 2 and (op[0], op[1]) in decision_retract_edges:
            continue
        if op and len(op) == 2 and frozenset(op) in decision_replaces_pair and d["relation"] in ("administratively_supersedes", "content_revision_of"):
            continue
        if d["relation"] == "mark_obsolete" and op and op[0] in promoted_newer_ids:
            continue
        if d["relation"] == "mark_canonical" and op and op[0] in demoted_older_ids:
            continue
        auto_directives.append(d)

    def _find_cycle_auto_edges(src: str, dst: str, auto_edges: List[Dict[str, Any]]) -> Set[int]:
        adj_idx: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
        for idx_e, d in enumerate(auto_edges):
            if d["relation"] in ("administratively_supersedes", "content_revision_of") and d.get("ordered_pair"):
                u, v = d["ordered_pair"]
                adj_idx[u].append((v, idx_e))
        to_prune: Set[int] = set()

        def dfs(cur: str, visited: Set[str], path_edges: List[int]) -> None:
            if cur == dst:
                to_prune.update(path_edges)
                return
            for nxt, eidx in adj_idx.get(cur, []):
                if nxt not in visited:
                    dfs(nxt, visited | {nxt}, path_edges + [eidx])

        dfs(src, {src}, [])
        return to_prune

    pruned_auto_indices: Set[int] = set()
    for nw, ol, _ in decision_overrides_supersedes:
        pruned_auto_indices.update(_find_cycle_auto_edges(ol, nw, auto_directives))

    effective_directives: List[Dict[str, Any]] = [
        d for idx_e, d in enumerate(auto_directives) if idx_e not in pruned_auto_indices
    ]
    for nw, ol, rsn in decision_overrides_supersedes:
        rel_name = "content_revision_of" if rsn.startswith("content_revision_of:") else "administratively_supersedes"
        effective_directives.append({
            "source_file": "reviewed_decisions.json",
            "source_locator": "verified_decision",
            "excerpt": rsn,
            "relation": rel_name,
            "ordered_pair": [nw, ol],
            "alias_label": None,
        })
    for canonical_f, alias_f, rsn in decision_aliases:
        effective_directives.append({
            "source_file": "reviewed_decisions.json",
            "source_locator": "verified_decision",
            "excerpt": rsn,
            "relation": "alias_of",
            "ordered_pair": [canonical_f, alias_f],
            "alias_label": by_id[alias_f]["rel_path"],
        })
    for cf in sorted(decision_canonical):
        effective_directives.append({
            "source_file": "reviewed_decisions.json",
            "source_locator": "verified_decision",
            "excerpt": "explicit mark_canonical",
            "relation": "mark_canonical",
            "ordered_pair": [cf, cf],
            "alias_label": None,
        })

    # Pre-collect P1 administrative signals BEFORE byte-group representative selection (fixes A-P0-04!)
    admin_sup_edges_raw: List[Tuple[str, str, Dict[str, Any]]] = [
        (d["ordered_pair"][0], d["ordered_pair"][1], d)
        for d in effective_directives
        if d["relation"] in ("administratively_supersedes", "content_revision_of") and d.get("ordered_pair")
    ]
    admin_obsolete: Set[str] = set(decision_obsolete) | {
        d["ordered_pair"][0] for d in effective_directives if d["relation"] == "mark_obsolete" and d.get("ordered_pair")
    }
    admin_canonical: Set[str] = set(decision_canonical) | {
        d["ordered_pair"][0] for d in effective_directives if d["relation"] == "mark_canonical" and d.get("ordered_pair")
    }
    admin_superseded_set: Set[str] = {ol for _, ol, _ in admin_sup_edges_raw}
    admin_superseder_set: Set[str] = {nw for nw, _, _ in admin_sup_edges_raw}

    # Scientific-symbol-preserving content hashes (ONLY for eligible full extractions!)
    norm_text_hash: Dict[str, Optional[str]] = {}
    token_map: Dict[str, List[str]] = {}
    for r in records:
        fid = r["file_id"]
        ext = extractions.get(fid) or {}
        t = texts.get(fid, "")
        eligible_eq = ext.get("eligible_for_content_equivalence")
        if eligible_eq is None:
            eligible_eq = (
                not bool(ext.get("truncated"))
                and not bool(ext.get("error"))
                and not bool(ext.get("approximate_pdf_fallback"))
                and not bool(ext.get("archive_listing_only"))
                and not (ext.get("low_text_pages") or [])
                and r["sniff"]["detected_kind"] not in ("zip", "tar", "gzip")
            )
        nt = normalize_text_for_identity(t)
        norm_text_hash[fid] = sha256_text(nt) if (len(nt) >= 40 and eligible_eq) else None
        token_map[fid] = tokenize_bilingual(t[:20000]) if len(nt) >= 40 else []

    def _canon_priority(fid: str, group_set: Optional[Set[str]] = None) -> Tuple[int, int, int, int, str]:
        r = by_id[fid]
        low = r["rel_path"].lower()
        adm_rank = 0
        if fid in admin_canonical:
            adm_rank = -3
        elif group_set is not None:
            # Promote ONLY if fid administratively supersedes another member in the SAME byte/content group!
            supersedes_peer = any(nw == fid and ol in group_set and ol != fid for nw, ol, _ in admin_sup_edges_raw)
            superseded_by_peer = any(ol == fid and nw in group_set and nw != fid for nw, ol, _ in admin_sup_edges_raw)
            if supersedes_peer and not superseded_by_peer:
                adm_rank = -2
            elif superseded_by_peer and not supersedes_peer:
                adm_rank = 3
        pen = 0
        if any(k in low for k in ("backup", "copy", "old", "tmp", "dup", "alias", "副本", "备份", "(1)", "(2)")):
            pen += 2
        if r.get("origin_archive"):
            pen += 1
        return (adm_rank, pen, len(r["rel_path"]), 0 if r["readable"] else 1, r["rel_path"])

    # Layer 1: Exact SHA-256 byte duplicates (preferring admin-designated canonical as storage representative!)
    sha_groups: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        if r["readable"] and r["sha256"] and not r["sniff"].get("is_empty") and not r["sniff"].get("is_corrupt"):
            sha_groups[r["sha256"]].append(r["file_id"])

    exact_dup_of: Dict[str, str] = {}
    exact_duplicate_groups: List[Dict[str, Any]] = []
    for digest, fids in sorted(sha_groups.items()):
        if len(fids) > 1:
            gset = set(fids)
            ordered = sorted(fids, key=lambda x: _canon_priority(x, gset))
            primary = ordered[0]
            for d in ordered[1:]:
                exact_dup_of[d] = primary
            exact_duplicate_groups.append({
                "content_id": digest[:16],
                "sha256": digest,
                "representative_file_id": primary,
                "duplicates": ordered[1:],
                "paths": [by_id[x]["rel_path"] for x in ordered],
            })

    def _proj_rep(fid: str) -> str:
        return exact_dup_of.get(fid, fid)

    admin_sup_edges: List[Tuple[str, str, Dict[str, Any]]] = []
    same_byte_admin_notes: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for nw, ol, d in admin_sup_edges_raw:
        pnw, pol = _proj_rep(nw), _proj_rep(ol)
        if pnw == pol:
            same_byte_admin_notes[(pnw, ol)].append(f"P1_same_byte_admin:{d['source_file']}@{d['source_locator']}")
        else:
            admin_sup_edges.append((pnw, pol, d))

    admin_canonical_proj = {_proj_rep(x) for x in admin_canonical}
    admin_obsolete_proj = {x for x in admin_obsolete if x not in exact_dup_of}

    # Layer 2: Scientific-symbol-preserving alternate representations
    nt_groups: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        fid = r["file_id"]
        if fid not in exact_dup_of and norm_text_hash.get(fid):
            nt_groups[norm_text_hash[fid]].append(fid)

    alt_rep_of: Dict[str, str] = {}
    alternate_representation_groups: List[Dict[str, Any]] = []
    for nth, fids in sorted(nt_groups.items()):
        if len(fids) > 1:
            ordered = sorted(fids, key=_canon_priority)
            primary = ordered[0]
            for a in ordered[1:]:
                alt_rep_of[a] = primary
            alternate_representation_groups.append({
                "normalized_text_sha256": nth,
                "primary_file_id": primary,
                "alternate_file_ids": ordered[1:],
                "paths": [by_id[x]["rel_path"] for x in ordered],
            })

    # Cluster logical documents via Union-Find
    parent = {r["file_id"]: r["file_id"] for r in records}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for d, p in exact_dup_of.items():
        union(d, p)
    for a, p in alt_rep_of.items():
        union(a, p)
    for d in effective_directives:
        if d["relation"] in ("administratively_supersedes", "content_revision_of", "alias_of") and d.get("ordered_pair"):
            a, b = d["ordered_pair"]
            if a in by_id and b in by_id:
                union(a, b)

    eligible = [
        r["file_id"]
        for r in sorted(records, key=lambda x: x["file_id"])
        if r["readable"]
        and not r["sniff"].get("is_corrupt")
        and not r["sniff"].get("is_empty")
        and r["sniff"]["detected_kind"] not in ("zip", "tar", "gzip", "csv", "tsv", "xlsx")
        and metadata_map[r["file_id"]]["fields"]["doc_type"]["value"] not in ("admin_notes_and_manifests", "metadata_and_tables", "datasets_and_tables")
    ]
    def _pair_separated(a: str, b: str) -> bool:
        return frozenset((a, b)) in decision_separate_pairs

    similarity_candidates: List[Dict[str, Any]] = []
    for i in range(len(eligible)):
        for j in range(i + 1, len(eligible)):
            fa, fb = eligible[i], eligible[j]
            if find(fa) == find(fb) or _pair_separated(fa, fb):
                continue
            ma, mb = metadata_map[fa]["fields"], metadata_map[fb]["fields"]
            doi_a = str(ma["doi"]["value"] or "").strip().lower()
            doi_b = str(mb["doi"]["value"] or "").strip().lower()
            if doi_a and doi_b:
                if doi_a == doi_b:
                    union(fa, fb)
                continue
            ta, tb = normalize_label(str(ma["title"]["value"] or "")), normalize_label(str(mb["title"]["value"] or ""))
            sim = jaccard_similarity(token_map.get(fa, []), token_map.get(fb, []))
            sa, sb = _normalize_stem(by_id[fa]["filename"]), _normalize_stem(by_id[fb]["filename"])
            # Strong auto-union ONLY on identical non-generic title (with shared wording or same stem),
            # identical normalized stem + substantial overlap, or near-identical long text!
            # Moderate similarity (e.g. 9 independent reports sharing a lab template) stays separate as a review candidate!
            if len(ta) >= 12 and ta == tb and (sim >= 0.35 or (len(sa) >= 4 and sa == sb)):
                union(fa, fb)
                continue
            if len(sa) >= 4 and sa == sb and ((not token_map.get(fa) and not token_map.get(fb)) or sim >= 0.40):
                union(fa, fb)
                continue
            if sim >= 0.85 and len(token_map.get(fa, [])) >= 25 and len(token_map.get(fb, [])) >= 25:
                union(fa, fb)
                continue
            if sim >= 0.42:
                similarity_candidates.append({
                    "file_id_a": fa,
                    "file_id_b": fb,
                    "path_a": by_id[fa]["rel_path"],
                    "path_b": by_id[fb]["rel_path"],
                    "jaccard_similarity": round(sim, 3),
                    "note": "Shared template/wording candidate; kept as independent documents unless explicitly linked.",
                })

    doc_clusters: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        doc_clusters[find(r["file_id"])].append(r["file_id"])

    documents_out: List[Dict[str, Any]] = []
    file_version_info: Dict[str, Dict[str, Any]] = {}
    file_to_document: Dict[str, str] = {}
    alias_index: Dict[str, List[str]] = defaultdict(list)
    warnings: List[Dict[str, Any]] = []
    alias_seq = 0

    for d_idx, root in enumerate(sorted(doc_clusters.keys()), 1):
        doc_id = f"DOC-{d_idx:03d}"
        members = sorted(doc_clusters[root])
        for m in members:
            file_to_document[m] = doc_id

        admin_alias_of_map: Dict[str, str] = {}
        for d in effective_directives:
            if d["relation"] == "alias_of" and d.get("ordered_pair"):
                tgt, al_f = _proj_rep(d["ordered_pair"][0]), _proj_rep(d["ordered_pair"][1])
                if tgt in members and al_f in members and tgt != al_f and al_f not in exact_dup_of and al_f not in alt_rep_of:
                    admin_alias_of_map[al_f] = tgt

        substantive = [m for m in members if m not in exact_dup_of and m not in alt_rep_of and m not in admin_alias_of_map]
        if not substantive:
            substantive = [m for m in members if m not in exact_dup_of and m not in alt_rep_of]

        edges_by_sig: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        edges: List[Dict[str, Any]] = []
        aliases: List[Dict[str, Any]] = []
        seen_alias_vals: Set[Tuple[str, str]] = set()

        def add_edge(u: str, v: str, rel_name: str, sigs: List[str], diff_sum: Optional[Dict[str, Any]] = None) -> None:
            sig = (u, v, rel_name)
            if sig in edges_by_sig:
                for s_item in sigs:
                    if s_item not in edges_by_sig[sig]["signals"]:
                        edges_by_sig[sig]["signals"].append(s_item)
                return
            eobj: Dict[str, Any] = {"from_id": u, "to_id": v, "relation": rel_name, "signals": list(sigs)}
            if diff_sum is not None:
                eobj["diff_summary"] = diff_sum
            edges_by_sig[sig] = eobj
            edges.append(eobj)

        def reg_alias(val: str, target_fid: str, kind_a: str, src: str) -> None:
            nonlocal alias_seq
            lv = val.strip().lower()
            if not lv:
                return
            if (lv, target_fid) not in seen_alias_vals:
                seen_alias_vals.add((lv, target_fid))
                alias_seq += 1
                aliases.append({
                    "alias_id": f"ALS-{alias_seq:03d}",
                    "alias_value": val.strip(),
                    "target_file_id": target_fid,
                    "alias_kind": kind_a,
                    "source": src,
                })
            if doc_id not in alias_index[lv]:
                alias_index[lv].append(doc_id)
            bn = pathlib.PurePosixPath(lv).name
            if bn != lv and doc_id not in alias_index[bn]:
                alias_index[bn].append(doc_id)

        if doc_id not in alias_index[doc_id.lower()]:
            alias_index[doc_id.lower()].append(doc_id)
        for m in members:
            if doc_id not in alias_index[m.lower()]:
                alias_index[m.lower()].append(doc_id)
            mf = metadata_map[m]["fields"]
            for id_k in ("doi", "project_id"):
                iv = str(mf.get(id_k, {}).get("value") or "").strip().lower()
                if iv and doc_id not in alias_index[iv]:
                    alias_index[iv].append(doc_id)
            reg_alias(by_id[m]["rel_path"], m, "physical_path", "inventory")
            if m in exact_dup_of:
                sigs = ["sha256_byte_identity"] + same_byte_admin_notes.get((exact_dup_of[m], m), [])
                add_edge(exact_dup_of[m], m, "exact_duplicate_of", sigs)
                reg_alias(by_id[m]["filename"], exact_dup_of[m], "exact_duplicate_filename", "sha256_identity")
            elif m in alt_rep_of:
                add_edge(alt_rep_of[m], m, "alternate_representation_of", ["scientific_symbol_preserving_text_hash"])
                reg_alias(by_id[m]["filename"], alt_rep_of[m], "alternate_representation_filename", "normalized_text_identity")

        for d in effective_directives:
            if d["relation"] == "alias_of" and d.get("ordered_pair"):
                tgt, al_f = _proj_rep(d["ordered_pair"][0]), _proj_rep(d["ordered_pair"][1])
                if tgt in members:
                    lbl = d.get("alias_label") or by_id[al_f]["rel_path"]
                    reg_alias(lbl, tgt, "admin_registered_alias", f"{d['source_file']}@{d['source_locator']}")
                    if al_f != tgt and al_f in members and al_f not in exact_dup_of and al_f not in alt_rep_of:
                        add_edge(tgt, al_f, "alias_of", [f"P1_admin:{d['source_file']}@{d['source_locator']}"])

        superseded_by_map: Dict[str, List[str]] = defaultdict(list)
        supersedes_map: Dict[str, List[str]] = defaultdict(list)
        cycle_detected_in_doc = False

        def _reachable(start: str, target: str) -> bool:
            seen_r: Set[str] = set()
            stack = [start]
            while stack:
                cur = stack.pop()
                if cur == target:
                    return True
                if cur in seen_r:
                    continue
                seen_r.add(cur)
                stack.extend(supersedes_map.get(cur, []))
            return False

        for nw, ol, d in admin_sup_edges:
            if nw in members and ol in members and nw != ol:
                if _reachable(ol, nw):
                    cycle_detected_in_doc = True
                    continue
                if ol not in supersedes_map[nw]:
                    supersedes_map[nw].append(ol)
                    superseded_by_map[ol].append(nw)
                diff_sum = compute_text_diff_summary(texts.get(ol, ""), texts.get(nw, ""))
                add_edge(nw, ol, d["relation"], [f"P1:{d['source_file']}@{d['source_locator']}"], diff_sum=diff_sum)

        valid_sub = [m for m in substantive if by_id[m]["readable"] and not by_id[m]["sniff"].get("is_corrupt") and not by_id[m]["sniff"].get("is_empty")]

        p1_has_edges = any(nw in valid_sub and ol in valid_sub for nw, ol, _ in admin_sup_edges)
        maximal = [m for m in valid_sub if not superseded_by_map.get(m) and m not in admin_obsolete_proj]
        p1_marked_canonical = [m for m in maximal if m in admin_canonical_proj]

        if len(maximal) >= 2 and not p1_has_edges and len(p1_marked_canonical) != 1 and not cycle_detected_in_doc:
            p2_info: Dict[str, Tuple[int, Tuple[int, ...], str, Optional[Tuple[int, ...]], bool]] = {}
            for m in maximal:
                mf = metadata_map[m]["fields"]
                is_draft = bool(re.search(r"(draft|preliminary|wip|草稿|初稿)", (texts.get(m, "")[:1200] + " " + by_id[m]["filename"]), re.IGNORECASE))
                p2_info[m] = (
                    0 if is_draft else 1,
                    _parse_ver_tuple(mf["internal_version"]["value"]) or (0,),
                    str(mf["document_date"]["value"] or ""),
                    _parse_ver_tuple(by_id[m]["filename"]),
                    bool(re.search(r"(final|latest|定稿|最新)", by_id[m]["filename"].lower())),
                )
            for i in range(len(maximal)):
                for j in range(i + 1, len(maximal)):
                    a, b = maximal[i], maximal[j]
                    ka = (p2_info[a][0], p2_info[a][1], p2_info[a][2])
                    kb = (p2_info[b][0], p2_info[b][1], p2_info[b][2])
                    if ka != kb and (p2_info[a][1] != (0,) or p2_info[b][1] != (0,) or p2_info[a][2] != p2_info[b][2] or p2_info[a][0] != p2_info[b][0]):
                        nw, ol = (a, b) if ka > kb else (b, a)
                        if not _reachable(ol, nw):
                            if ol not in supersedes_map[nw]:
                                supersedes_map[nw].append(ol)
                                superseded_by_map[ol].append(nw)
                            diff_sum = compute_text_diff_summary(texts.get(ol, ""), texts.get(nw, ""))
                            add_edge(nw, ol, "content_revision_of", ["P2_internal_version_or_date"], diff_sum=diff_sum)

            maximal = [m for m in valid_sub if not superseded_by_map.get(m) and m not in admin_obsolete_proj]

        canonical_id: Optional[str] = None
        fork_conflict = False

        if cycle_detected_in_doc:
            fork_conflict = True
            canonical_id = None
        elif len(p1_marked_canonical) == 1:
            canonical_id = p1_marked_canonical[0]
            for other in maximal:
                if other != canonical_id and other not in supersedes_map[canonical_id]:
                    supersedes_map[canonical_id].append(other)
                    superseded_by_map[other].append(canonical_id)
                    diff_sum = compute_text_diff_summary(texts.get(other, ""), texts.get(canonical_id, ""))
                    add_edge(canonical_id, other, "administratively_supersedes", ["P1_mark_canonical"], diff_sum=diff_sum)
        elif len(maximal) == 1:
            canonical_id = maximal[0]
        elif len(maximal) >= 2:
            fork_conflict = True
            canonical_id = None
            for i in range(len(maximal)):
                for j in range(i + 1, len(maximal)):
                    diff_c = compute_text_diff_summary(texts.get(maximal[i], ""), texts.get(maximal[j], ""))
                    add_edge(maximal[i], maximal[j], "conflicts_with", ["undominated_partial_order_branches"], diff_sum=diff_c)

        if canonical_id:
            can_fname = by_id[canonical_id]["filename"].lower()
            can_fver = _parse_ver_tuple(can_fname) or (0,)
            can_final = bool(re.search(r"(final|latest|定稿|最新)", can_fname))
            for m in valid_sub:
                if m == canonical_id:
                    continue
                mfname = by_id[m]["filename"].lower()
                mfver = _parse_ver_tuple(mfname) or (0,)
                mfinal = bool(re.search(r"(final|latest|定稿|最新)", mfname))
                if (mfinal and not can_final) or (mfver > can_fver):
                    warnings.append({
                        "warning_code": "WARN_FILENAME_CONTRADICTS_CONTENT",
                        "document_id": doc_id,
                        "canonical_file": by_id[canonical_id]["rel_path"],
                        "misleading_file": by_id[m]["rel_path"],
                        "detail": "Filename hints ('final' or higher filename version) contradict higher-priority administrative notes or internal content markers.",
                    })

        for m in members:
            r = by_id[m]
            is_draft = bool(re.search(r"(draft|preliminary|wip|草稿|初稿)", (texts.get(m, "")[:1200] + " " + r["filename"]), re.IGNORECASE))
            sb_ids: List[str] = sorted(set(superseded_by_map.get(m, [])))
            if not r["readable"] or not r.get("authorized_for_processing", True) or r["sniff"].get("is_corrupt") or r["sniff"].get("is_empty"):
                vs, sb = "quarantined_or_unreadable", None
                sb_ids = []
            elif m in exact_dup_of:
                vs, sb = "exact_duplicate_alias", exact_dup_of[m]
                sb_ids = [exact_dup_of[m]]
            elif m in alt_rep_of:
                vs, sb = "alternate_representation_alias", alt_rep_of[m]
                sb_ids = [alt_rep_of[m]]
            elif m in admin_alias_of_map and m != canonical_id:
                vs, sb = "alternate_representation_alias", admin_alias_of_map[m]
                sb_ids = [admin_alias_of_map[m]]
            elif m in admin_obsolete_proj and not sb_ids:
                vs, sb = "obsolete_no_replacement", None
            elif fork_conflict and (m in maximal or cycle_detected_in_doc):
                vs, sb = "fork_conflict", None
            elif m == canonical_id:
                vs, sb = "canonical_current", None
            elif sb_ids:
                vs = "draft_or_preprint" if is_draft else "superseded"
                sb = sb_ids[0]
            else:
                vs, sb = ("draft_or_preprint" if is_draft else "superseded"), canonical_id
                sb_ids = [canonical_id] if canonical_id else []

            file_version_info[m] = {
                "document_id": doc_id,
                "version_status": vs,
                "canonical_file_id": canonical_id,
                "superseded_by": sb,
                "superseded_by_ids": sb_ids,
            }

        documents_out.append({
            "document_id": doc_id,
            "canonical_file_id": canonical_id,
            "canonical_path": by_id[canonical_id]["rel_path"] if canonical_id else None,
            "member_count": len(members),
            "fork_conflict": fork_conflict,
            "has_canonical": canonical_id is not None,
            "aliases": aliases,
            "members": [
                {
                    "file_id": m,
                    "rel_path": by_id[m]["rel_path"],
                    "content_id": (by_id[m]["sha256"] or "")[:16] or None,
                    "sha256_prefix": (by_id[m]["sha256"] or "")[:12],
                    "version_status": file_version_info[m]["version_status"],
                    "superseded_by": file_version_info[m]["superseded_by"],
                    "superseded_by_ids": file_version_info[m]["superseded_by_ids"],
                }
                for m in members
            ],
            "edges": edges,
        })

    return {
        "documents": documents_out,
        "file_version_info": file_version_info,
        "file_to_document": file_to_document,
        "alias_index": dict(alias_index),
        "exact_duplicate_groups": exact_duplicate_groups,
        "alternate_representation_groups": alternate_representation_groups,
        "admin_directives": effective_directives,
        "similarity_candidates": similarity_candidates,
        "decision_outcomes": decision_outcomes,
        "ambiguities": ambiguities,
        "warnings": warnings,
    }
