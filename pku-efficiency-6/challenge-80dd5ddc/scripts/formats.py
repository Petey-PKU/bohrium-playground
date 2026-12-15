#!/usr/bin/env python3
"""v6.0 read-only physical evidence units. Extraction is bounded and never executes documents."""

from __future__ import annotations

import base64
import csv
import posixpath
import datetime as dt
import difflib
import hashlib
import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants & detection rules
# ---------------------------------------------------------------------------

EXTRACTOR_VERSION = "6.0"
MAX_TEXT_EXTRACT_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_EXTRACT_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 5000

TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".xml", ".html", ".htm",
    ".tex", ".bib", ".py", ".r", ".sh", ".sql", ".log", ".env", ".svg",
}
ARCHIVE_TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp"}
EDITABLE_PREVIEW_EXTS = {".xlsx", ".docx", ".pptx", ".odt", ".ods", ".odp", ".svg", ".html"}

MAGIC_SIGNATURES: List[Tuple[bytes, str, set]] = [
    (b"%PDF-", "pdf", {".pdf"}),
    (b"PK\x03\x04", "zip_or_ooxml", {".zip", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".jar", ".epub"}),
    (b"\x1f\x8b", "gzip", {".gz", ".tgz"}),
    (b"BZh", "bzip2", {".bz2", ".tbz2"}),
    (b"\xfd7zXZ\x00", "xz", {".xz", ".txz"}),
    (b"\x89PNG\r\n\x1a\n", "png", {".png"}),
    (b"\xff\xd8\xff", "jpeg", {".jpg", ".jpeg"}),
    (b"II*\x00", "tiff", {".tif", ".tiff"}),
    (b"MM\x00*", "tiff", {".tif", ".tiff"}),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole2_office", {".doc", ".xls", ".ppt"}),
]

ADMIN_NOTE_RE = re.compile(
    r"(?i)(supersed|replaces?\b|obsolete|deprecated|canonical|authoritative|official\s+version|"
    r"alias|redirect|rename[ds]?|version\s+note|changelog|errata|corrigendum|retract\w*|"
    r"替代|取代|作废|废弃|失效|现行|正式版|权威版本|唯一有效|别名|更名|版本说明|勘误|修订说明)"
)
DISCLOSURE_PROHIBITED_RE = re.compile(
    r"(?i)(disclosure[_ ]prohibited(?![\"\x27]?\s*[:=]\s*[\"\x27]?(?:false|no|0)\b)|authorized[_ ]for[_ ]disclosure[\"\x27]?\s*[:=]\s*[\"\x27]?(?:false|no|0)\b|"
    r"do\s+not\s+disclose|not\s+for\s+public\s+disclosure|strictly\s+confidential|"
    r"embargoed\s+do\s+not\s+release|prohibited\s+from\s+disclosure|redacted\s+confidential|"
    r"禁止外传|严禁披露|不可公开|保密不得泄露|(?:禁止|不得|严禁|不可|禁止对外)(?:披露|公开|外传|泄露|分享)|仅限内部传阅)"
)
RESTRICTED_SENSITIVITY_RE = re.compile(
    r"(?i)(internal\s+only|owner\s+only|confidential|restricted|private\s+key|pii|"
    r"内部资料|仅限内部|受限访问|机密)"
)
SUPERSEDED_STATUS_RE = re.compile(
    r"(?i)(?:status|状态)\s*[:：]\s*[^\n]*(?:retract|supersed|obsolete|deprecated|unapproved\s+draft|do\s+not\s+use|作废|废弃|已替代|草稿)"
)
CANONICAL_STATUS_RE = re.compile(
    r"(?i)(?:status|状态)\s*[:：]\s*[^\n]*(?:approved\s+canonical|canonical\s+current|authoritative|现行有效|唯一权威|正式版)"
)

# Longest-first case-insensitive units + scientific notation + compound units
_UNITS_ALT = (
    r"µm|μm|µs|μs|µg|μg|nm/h|mg/l|ug/l|mol/l|mmol/l|cm\^-1|°c|mmol|kpa|mpa|ghz|mhz|khz|kev|mev|"
    r"rpm|ppm|ppb|bar|min|ms|us|ns|hz|mm|cm|nm|um|mg|kg|ml|mol|mv|ma|mw|kw|gw|"
    r"na|pa|ua|ev|db|hr|%|s|h|m|g|l|k|c|v|a|w"
)
NUMERIC_PAIR_RE = re.compile(
    rf"(?i)(?<![A-Za-z0-9_])([A-Za-z\u4e00-\u9fff][A-Za-z0-9_\-\u4e00-\u9fff\s]{{0,32}}?)\s*[:=：]\s*"
    rf"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?:\s*(?:{_UNITS_ALT})(?![A-Za-z0-9_/]))?)"
)


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_text_scientific(text: str) -> str:
    """Whitespace-normalized NFC text (preserves case for mW vs MW and superscripts 10² vs 102)."""
    norm = unicodedata.normalize("NFC", text or "")
    return re.sub(r"\s+", " ", norm).strip()


def normalize_text_hash(text: str) -> str:
    """Scientific-safe normalized hash (candidate review only, never automatic dedup)."""
    norm = normalize_text_scientific(text)
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def safe_relpath(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


MAX_ROWS = 100000
MAX_XML_BYTES = 16 * 1024 * 1024
MAX_PDF_PAGES = 250
MAX_DECOMPRESSED = 500  # max compressed-to-expanded ratio for large members
_batch_end = float("inf")


def begin_extraction_batch(seconds=90):
    """Cap time spent waiting on optional PDF/OCR commands across one audit."""
    global _batch_end
    _batch_end = time.monotonic() + seconds


def _utf16_order(sample):
    if len(sample) > 1:
        for offset, order in [(1, "le"), (0, "be")]:
            if (sample[offset::2].count(0) >= len(sample) * .18 and
                    sample[1 - offset::2].count(0) < len(sample) * .04):
                return "utf-16-" + order


def detect_magic(head, ext):
    ext = ext.lower()
    if not head:
        return "empty", False
    for sig, label, suffixes in MAGIC_SIGNATURES:
        if head.startswith(sig):
            return label, bool(ext) and ext not in suffixes
    if head.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")) or _utf16_order(head) or b"\x00" not in head:
        return "text", ext in {".pdf", ".docx", ".xlsx", ".pptx", ".zip", ".png", ".jpg", ".jpeg"}
    return "binary", ext in TEXT_EXTS


def _dir_allowed(st):
    return stat.S_ISDIR(st.st_mode) and any(st.st_mode & bits == bits for bits in (0o500, 0o050, 0o005))


def _confined_stat(path, root, info):
    """Walk every component, including link targets. A '..' in a relative symlink
    may go up one in-scope directory, but never leave the root and return.
    """
    path, root = path.absolute(), root.absolute()
    try:
        parts = list(path.relative_to(root).parts)
    except ValueError:
        parts = list(path.relative_to(root.resolve(strict=True)).parts)
    if ".." in parts:
        raise ValueError("ERR_PATH_TRAVERSAL")
    raw_root = Path(root).absolute()
    cur = root = root.resolve(strict=True)
    st = cur.stat()
    hops = 0
    while parts:
        if not _dir_allowed(st):
            raise ValueError(f"ERR_ANCESTOR_PERMISSION_DENIED_MODE_{stat.S_IMODE(st.st_mode):04o}")
        if cur != root and st.st_mode & 0o077 == 0:
            info["owner_only_ancestor"] = True
        part = parts.pop(0)
        if part == "..":
            if cur == root:
                raise ValueError("ERR_SYMLINK_ESCAPE")
            cur = cur.parent
            st = cur.stat()
            continue
        child = cur / part
        current = child.lstat()
        if not stat.S_ISLNK(current.st_mode):
            cur, st = child, current
            continue
        hops += 1
        if hops > 40:
            raise ValueError("ERR_SYMLINK_LOOP")
        link = os.readlink(child)
        if not parts and not info["is_symlink"]:
            info.update(is_symlink=True, symlink_target=link)
        dest = Path(link)
        if dest.is_absolute():
            try:
                dest = dest.relative_to(root)
            except ValueError:
                try:
                    dest = dest.relative_to(raw_root)
                except ValueError:
                    raise ValueError("ERR_SYMLINK_ESCAPE")
            cur = root
            st = cur.stat()
        parts[:0] = dest.parts
    return cur, st


def _check_ancestors_readable(path, input_root):
    try:
        _confined_stat(path, input_root, {"is_symlink": False})
    except (OSError, RuntimeError, ValueError) as exc:
        return str(exc)


def restricted_path(rel, restrictions):
    """A name may denote a basename, a root-relative path, a directory or a glob."""
    import fnmatch
    for item in restrictions:
        rule = unicodedata.normalize("NFC", item.rstrip("/")).casefold()
        text = unicodedata.normalize("NFC", rel).casefold()
        if (text == rule or text.startswith(rule + "/") or
                "/" not in rule and rule in text.split("/") or fnmatch.fnmatchcase(text, rule)):
            return True
    return False


def inspect_permissions_and_symlink(path: Path, input_root: Path, deny=(), task="") -> Dict[str, Any]:
    info = dict(is_symlink=False, symlink_target=None, symlink_broken=False, symlink_escape=False,
                is_dir=False, is_regular_file=False, is_special_device=False, stat_mode=None,
                mode_octal=None, owner_read_bit=False, effective_readable=False, owner_only_mode=False,
                owner_only_0600=False, owner_only_ancestor=False, unreadable_reason=None,
                size_bytes=0, mtime_iso=None)
    try:
        target, st = _confined_stat(Path(path), Path(input_root), info)
        directory, regular = stat.S_ISDIR(st.st_mode), stat.S_ISREG(st.st_mode)
        mode = stat.S_IMODE(st.st_mode)
        private = mode & 0o077 == 0 and bool(mode & 0o400)
        info.update(is_dir=directory, is_regular_file=regular, is_special_device=not (directory or regular),
                    stat_mode=mode, mode_octal=f"{mode:04o}", size_bytes=st.st_size,
                    owner_read_bit=bool(mode & 0o400), owner_only_mode=private, owner_only_0600=private)
        try:
            info["mtime_iso"] = dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).replace(microsecond=0).isoformat()
        except (OSError, ValueError, OverflowError):
            pass
        if deny or task:
            from workorder import prose_denies
            rel = Path(path).absolute().relative_to(Path(input_root).absolute()).as_posix()
            physical = target.relative_to(Path(input_root).resolve()).as_posix()
            if (restricted_path(rel, deny) or restricted_path(physical, deny)
                    or prose_denies(task, rel, directory=directory)[0] or prose_denies(task, physical, directory=directory)[0]
                    or (deny and regular and st.st_nlink > 1)):
                raise ValueError("ERR_POLICY_NO_READ")
        if info["is_special_device"]:
            raise ValueError("ERR_SPECIAL_FILE_NON_REGULAR")
        if not mode & 0o444 or (directory and not _dir_allowed(st)):
            raise ValueError(f"ERR_PERMISSION_DENIED_MODE_{mode:04o}")
        if directory:
            with os.scandir(target) as entries:
                next(entries, None)
        else:
            # Avoid opening a FIFO/device. Do not read content during policy checks.
            fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            try:
                if not os.path.samestat(os.fstat(fd), st):
                    raise ValueError("ERR_FILE_CHANGED")
            finally:
                os.close(fd)
        info["effective_readable"] = True
    except (OSError, ValueError, RuntimeError) as exc:
        err = str(exc)
        if isinstance(exc, FileNotFoundError) and info["is_symlink"]:
            info["symlink_broken"] = True
            err = "ERR_BROKEN_SYMLINK"
        info["symlink_escape"] = err == "ERR_SYMLINK_ESCAPE"
        info["unreadable_reason"] = err if err.startswith("ERR_") else "ERR_OS_READ_DENIED"
    link = info.get("symlink_target")
    if link and (os.path.isabs(link) or info["symlink_escape"]):
        info["symlink_target"] = "sha256:" + sha256_bytes(os.fsencode(link))
    return info


def _failure(method, error, status="failed", **extra):
    return dict(ok=False, status=status, method=method, error=error, units=[], full_text="", **extra)


def _result(method, units, warnings=(), **extra):
    """A partial result may contain individually readable units. Missing scope is explicit."""
    if not units:
        return _failure(method, "ERR_EMPTY_OR_UNREADABLE", warnings=list(warnings), **extra)
    return dict(ok=True, status="partial" if warnings else "complete", method=method,
                error=warnings[0] if warnings else None, warnings=list(warnings)[:25],
                units=units, full_text="\n".join(u["text"] for u in units), **extra)


def _decode_bytes(data: bytes) -> Tuple[str, str]:
    for bom, enc in [((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"), "utf-32"),
                     ((b"\xff\xfe", b"\xfe\xff"), "utf-16"), (b"\xef\xbb\xbf", "utf-8-sig")]:
        if data.startswith(bom):
            return data.decode(enc), enc
    order = _utf16_order(data[:4096])
    if order:
        return data.decode(order), order
    if b"\x00" in data:
        raise ValueError("ERR_BINARY_TEXT")
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise ValueError("ERR_TEXT_ENCODING")


def _text(path):
    text, enc = _decode_bytes(path.read_bytes())
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip() or "\0" in text:
        raise ValueError("ERR_EMPTY_OR_BINARY_TEXT")
    if text.count("\n") >= MAX_ROWS:
        raise ValueError("ERR_PHYSICAL_LINE_LIMIT")
    return text, enc


def _extract_text_lines(path):
    text, enc = _text(path)
    lines = text.removesuffix("\n").split("\n")
    units = [dict(unit_id=f"L{i}", locator=f"L{i}", line_start=i, line_end=i, text=s)
             for i, s in enumerate(lines, 1)]
    return _result("text:" + enc, units, ["WARN_GUESSED_LATIN1"] if enc == "latin-1" else [],
                   line_count=len(lines))


def _detect_csv_delimiter(sample_lines, ext):
    if ext == ".tsv":
        return "\t"
    # Prefer consistent field counts beginning with the header, excluding quoted punctuation.
    scores = {}
    for sep in (",", ";", "\t", "|"):
        widths = []
        try:
            for row in csv.reader(io.StringIO("\n".join(sample_lines[:12])), delimiter=sep, strict=True):
                if row:
                    widths.append(len(row))
        except csv.Error:
            pass
        if widths and widths[0] > 1:
            scores[sep] = (widths.count(widths[0]), widths[0])
    return max(scores, key=scores.get) if scores else ","


def _unique_headers(values):
    taken = {"_locator", "_row", "_formulas", "_sheet", "_extra_fields"}
    for index, value in enumerate(values, 1):
        name = value.strip() or f"_column_{index}"
        key, n = name, 1
        while key in taken:
            n += 1
            key = name + "__" + str(n)
        taken.add(key)
        yield key


def _extract_csv(path):
    text, enc = _text(path)
    lines = text.removesuffix("\n").split("\n")
    units, rows, headers = [], [], []
    warnings = ["WARN_GUESSED_LATIN1"] if enc == "latin-1" else []
    previous = csv.field_size_limit(10 * 1024 * 1024)
    try:
        sep = _detect_csv_delimiter(lines, path.suffix.lower())
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
        start = 1
        for i, cells in enumerate(reader, 1):
            end = reader.line_num
            loc = f"L{start}" if start == end else f"L{start}-L{end}"
            if len(cells) > 16384:
                raise csv.Error("column limit")
            if cells and not headers:
                headers = list(_unique_headers(cells))
            elif cells:
                row = {k: v.strip() for k, v in zip(headers, cells)}
                row["_locator"] = loc
                if len(cells) > len(headers):
                    row["_extra_fields"] = cells[len(headers):]
                if len(cells) != len(headers):
                    warnings.append("WARN_CSV_RAGGED:" + loc)
                rows.append(row)
            units.append(dict(unit_id=loc, locator=loc, line_start=start, line_end=end, row_index=i,
                              text="\n".join(lines[start - 1:end]), cells=cells))
            start = end + 1
    except csv.Error:
        # A malformed tail might contain disclosure rules. Do not expose an apparently public prefix.
        return _failure("csv:" + enc, "ERR_CSV_PARSE:L" + str(start), "partial" if units else "failed",
                        line_count=len(lines), headers=[], rows=[])
    finally:
        csv.field_size_limit(previous)
    return _result("csv:" + enc, units, warnings, line_count=len(lines), headers=headers, rows=rows, delimiter=sep)


def _archive_members(container, office=False):
    """A common streaming preflight for ZIP, TAR and Office XML parts."""
    zipped = isinstance(container, zipfile.ZipFile)
    seen, implicit_dirs = {}, set()
    total = xml_size = 0
    for num, member in enumerate(container.infolist() if zipped else container, 1):
        if num > MAX_ARCHIVE_MEMBERS:
            raise ValueError("ERR_ARCHIVE_MEMBER_LIMIT")
        if zipped:
            name, size, directory = member.filename, member.file_size, member.is_dir()
            mode = stat.S_IFMT(member.external_attr >> 16)
            if mode and mode != (stat.S_IFDIR if directory else stat.S_IFREG):
                raise ValueError("ERR_ARCHIVE_SYMLINK_OR_SPECIAL")
            if member.flag_bits & 1:
                raise ValueError("ERR_ARCHIVE_ENCRYPTED_MEMBER")
            if member.orig_filename != name:
                raise ValueError("ERR_ARCHIVE_AMBIGUOUS_NAME")
            if size > max(1024 * 1024, member.compress_size * MAX_DECOMPRESSED):
                raise ValueError("ERR_ARCHIVE_RATIO_LIMIT")
        else:
            name, size, directory = member.name, member.size, member.isdir()
            if not (member.isfile() or directory) or member.issparse():
                raise ValueError("ERR_ARCHIVE_SYMLINK_OR_SPECIAL")
        total += size
        if size < 0 or total > MAX_ARCHIVE_EXTRACT_BYTES or (directory and size):
            raise ValueError("ERR_ARCHIVE_SIZE_LIMIT")
        if office and name.lower().endswith((".xml", ".rels")):
            xml_size += size
            if size > MAX_XML_BYTES or xml_size > MAX_TEXT_EXTRACT_BYTES:
                raise ValueError("ERR_OFFICE_SIZE_LIMIT")
        key = unicodedata.normalize("NFC", name.removesuffix("/")).casefold()
        parts = key.split("/")
        if (len(parts) > 128 or re.search(r"[\\:\x00-\x1f\x7f]", name) or
                any(not p or p in {".", ".."} or p.endswith((" ", ".")) for p in parts)):
            raise ValueError("ERR_ARCHIVE_PATH_TRAVERSAL")
        if key in seen or (key in implicit_dirs and not directory):
            raise ValueError("ERR_ARCHIVE_DUPLICATE_OR_CONFLICT")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if seen.get(parent) is False:
                raise ValueError("ERR_ARCHIVE_PARENT_IS_FILE")
            implicit_dirs.add(parent)
        seen[key] = directory
        yield member, dict(name=name, size_bytes=size, is_dir=directory, is_symlink=False, sha256=None)


def _inspect_archive(path):
    """Return exact member hashes after a complete read, including ZIP CRC checks."""
    method = "archive:verified_inventory"
    zipped = path.name.lower().endswith(".zip")
    if not zipped and not path.name.lower().endswith(ARCHIVE_TAR_SUFFIXES):
        return _failure("compressed:single_stream", "WARN_CONTENT_NOT_EXTRACTED", "binary_asset")
    entries = []
    try:
        with (zipfile.ZipFile(path) if zipped else tarfile.open(path, "r:*")) as src:
            for obj, entry in _archive_members(src):
                if not entry["is_dir"]:
                    digest, count, tail = hashlib.sha256(), 0, b""
                    with (src.open(obj) if zipped else src.extractfile(obj)) as fh:
                        for buf in iter(lambda: fh.read(65536), b""):
                            count += len(buf)
                            if count > entry["size_bytes"]:
                                raise ValueError("ERR_ARCHIVE_LENGTH")
                            digest.update(buf)
                            probe = tail + buf
                            if DISCLOSURE_PROHIBITED_RE.search(probe.replace(b"\x00", b"").decode("utf-8", errors="ignore")):
                                raise ValueError("ERR_ARCHIVE_DISCLOSURE_PROHIBITED")
                            tail = probe[-256:]
                    if count != entry["size_bytes"]:
                        raise ValueError("ERR_ARCHIVE_LENGTH")
                    entry["sha256"] = digest.hexdigest()
                entries.append(entry)
        # A filename or member size isn't a quotation. Keep only inventory metadata.
        return dict(ok=True, status="inventory_only", method=method, error=None, archive_entries=entries,
                    full_text="", units=[])
    except Exception as exc:
        err = str(exc) if str(exc).startswith("ERR_ARCHIVE") else "ERR_CORRUPT_ARCHIVE"
        return _failure(method, err, "blocked", archive_entries=[])


def _tag(el):
    return el.tag.rsplit("}", 1)[-1]


def _xml(zf, part):
    if zf.getinfo(part).file_size > MAX_XML_BYTES:
        raise ValueError("ERR_OFFICE_SIZE_LIMIT")
    data = zf.read(part)
    if b"<!DOCTYPE" in data.replace(b"\x00", b""):
        raise ValueError("ERR_OFFICE_DTD")
    return ET.fromstring(data)


def _relationships(zf, part):
    base, file = posixpath.split(part)
    name = posixpath.join(base, "_rels", file + ".rels")
    if name not in zf.namelist():
        return {}
    rels = {}
    for el in _xml(zf, name):
        rid, target = el.get("Id"), el.get("Target", "")
        if not rid or not target or el.get("TargetMode") == "External":
            continue
        if rid in rels:
            raise ValueError("ERR_AMBIGUOUS_RELATIONSHIP")
        rels[rid] = posixpath.normpath(posixpath.join(base, target)).lstrip("/")
    return rels


def _rid(el):
    return next((v for k, v in el.attrib.items() if k.endswith("}id")), None)


def _col_letters_to_idx(letters):
    n = 0
    for char in letters.upper():
        n = n * 26 + ord(char) - 64
    return n - 1


def _idx_to_col_letters(idx):
    n, letters = idx + 1, ""
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _rich(el):
    # Exclude phonetic ruby annotations.
    return "".join(t.text or "" for child in el if _tag(child) in {"r", "t"}
                   for t in child.iter() if _tag(t) == "t")


def _extract_xlsx_xml(path):
    units, rows, headers, warnings = [], [], [], []
    with zipfile.ZipFile(path) as zf:
        names = {entry["name"] for _, entry in _archive_members(zf, office=True)}
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = [_rich(el) for el in _xml(zf, "xl/sharedStrings.xml") if _tag(el) == "si"]
        styles = []
        if "xl/styles.xml" in names:
            for el in _xml(zf, "xl/styles.xml"):
                if _tag(el) == "cellXfs":
                    styles = [style.get("numFmtId", "0") for style in el]
        sheets, epoch = {}, "1900"
        if "xl/workbook.xml" in names:
            rels = _relationships(zf, "xl/workbook.xml")
            for el in _xml(zf, "xl/workbook.xml").iter():
                if _tag(el) == "workbookPr" and el.get("date1904") in ("true", "1"):
                    epoch = "1904"
                if _tag(el) == "sheet":
                    sheet = el.get("name")
                    if not sheet or sheet in sheets:
                        raise ValueError("ERR_AMBIGUOUS_SHEET")
                    sheets[sheet] = rels.get(_rid(el))
                    if el.get("state", "visible") != "visible":
                        warnings.append("WARN_HIDDEN_WORKSHEET")
        if not sheets:
            warnings.append("WARN_WORKBOOK_ORDER_UNAVAILABLE")
            sheets = {Path(n).stem: n for n in sorted(names) if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)}
        for sheet, target in sheets.items():
            if target not in names:
                warnings.append("ERR_XLSX_MISSING_SHEET")
                continue
            column_names = {}
            previous = 0
            for row in _xml(zf, target).iter():
                if _tag(row) != "row":
                    continue
                cells = [c for c in row if _tag(c) == "c"]
                explicit = [c.get("r") for c in cells if c.get("r")]
                if any(not re.fullmatch("[A-Za-z]{1,3}[1-9][0-9]{0,6}", ref) for ref in explicit):
                    raise ValueError("ERR_XLSX_BAD_CELL")
                refs = {int(re.search(r"\d+$", ref)[0]) for ref in explicit}
                number = int(row.get("r", next(iter(refs), previous + 1)))
                if (refs and refs != {number}) or not previous < number <= 1048576:
                    raise ValueError("ERR_XLSX_ROW_CONFLICT")
                previous = number
                values, formulas, formats = {}, {}, {}
                col = -1
                for c in cells:
                    letter = re.sub(r"\d+$", "", c.get("r", "")).upper() or _idx_to_col_letters(col + 1)
                    idx = _col_letters_to_idx(letter)
                    if idx >= 16384 or idx <= col:
                        raise ValueError("ERR_XLSX_COLUMN_CONFLICT")
                    col = idx
                    ref = letter + str(number)
                    kind = c.get("t")
                    value = ""
                    for child in c:
                        if _tag(child) == "v" and child.text:
                            value = child.text
                            if kind == "s":
                                if not value.isdigit() or int(value) >= len(shared):
                                    raise ValueError("ERR_XLSX_STRING_REFERENCE")
                                value = shared[int(value)]
                            elif kind == "b":
                                value = {"0": "FALSE", "1": "TRUE"}[value]
                            elif kind == "e":
                                warnings.append("WARN_XLSX_ERROR_CELL")
                        if _tag(child) == "is":
                            value = _rich(child)
                        if _tag(child) == "f":
                            formulas[ref] = dict(expression=child.text, kind=child.get("t", "normal"),
                                                 shared_id=child.get("si"))
                    if ref in formulas and not value:
                        warnings.append("WARN_FORMULA_WITHOUT_CACHE")
                        if formulas[ref]["expression"]:
                            value = "=" + formulas[ref]["expression"]
                    if value:
                        values[letter] = value
                        style = int(c.get("s", "0"))
                        if 0 <= style < len(styles) and styles[style] != "0":
                            formats[ref] = styles[style]
                if not values:
                    continue
                loc = f"Sheet:{sheet} Row:{number}"
                if not column_names:
                    column_names = dict(zip(values, _unique_headers(values.values())))
                    headers.extend(k for k in column_names.values() if k not in headers)
                else:
                    record = {column_names.get(k, "_unlabeled_" + k): v for k, v in values.items()}
                    record.update(_sheet=sheet, _row=number, _locator=loc)
                    if formulas:
                        record["_formulas"] = formulas
                    rows.append(record)
                units.append(dict(unit_id=f"{sheet}:R{number}", locator=loc, sheet=sheet, row=number,
                                  text=" | ".join(values.values()), col_map=values, column_headers=column_names,
                                  formulas=formulas, num_format_ids=formats, date_epoch=epoch,
                                  cells_ref=[f"{k}{number}={v}" for k, v in values.items()]))
                if len(units) > MAX_ROWS:
                    raise ValueError("ERR_OFFICE_ROW_LIMIT")
    return _result("xlsx:ooxml_xml", units, warnings, sheets=list(sheets), headers=headers, rows=rows)


def _para_text(para):
    return "".join(el.text or "" if _tag(el) == "t" else
                   {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "‑"}.get(_tag(el), "")
                   for el in para.iter()).strip()


def _blocks(node):
    for child in node:
        if _tag(child) in {"sdt", "sdtContent", "customXml", "ins"}:
            yield from _blocks(child)
        elif _tag(child) not in {"del", "moveFrom"}:
            yield child


def _extract_docx_xml(path):
    units, warnings = [], []
    with zipfile.ZipFile(path) as zf:
        names = {entry["name"] for _, entry in _archive_members(zf, office=True)}
        doc = _xml(zf, "word/document.xml")
        body = next((el for el in doc.iter() if _tag(el) == "body"), doc)
        p = table = 0
        if any(_tag(el) in {"txbxContent", "drawing", "pict", "altChunk", "del", "moveFrom"} for el in body.iter()):
            warnings.append("WARN_DOCX_VISUAL_OR_REVISION_REVIEW")
        for block in _blocks(body):
            if _tag(block) == "p":
                p += 1
                text = _para_text(block)
                if text:
                    units.append(dict(unit_id=f"Para{p}", locator=f"Para:{p}", paragraph_index=p, text=text))
            elif _tag(block) == "tbl":
                table += 1
                for i, tr in enumerate((el for el in _blocks(block) if _tag(el) == "tr"), 1):
                    paragraphs = []
                    for cell in _blocks(tr):
                        if _tag(cell) == "tc":
                            ps = []
                            for item in _blocks(cell):
                                if _tag(item) == "p":
                                    ps.append(_para_text(item))
                                if _tag(item) == "tbl":
                                    warnings.append("WARN_DOCX_NESTED_TABLE")
                            paragraphs.append(ps)
                    cells = [" / ".join(filter(None, ps)) for ps in paragraphs]
                    if any(cells):
                        units.append(dict(unit_id=f"T{table}R{i}", locator=f"Table:{table} Row:{i}",
                                          table_index=table, row=i, cells=cells, cell_paragraphs=paragraphs,
                                          text=" | ".join(cells)))
        for part in sorted(names):
            if re.fullmatch(r"word/(header|footer|footnotes|endnotes)\d*\.xml", part):
                label = Path(part).stem
                ps = (el for el in _xml(zf, part).iter() if _tag(el) == "p")
                for i, para in enumerate(ps, 1):
                    text = _para_text(para)
                    if text:
                        units.append(dict(unit_id=f"{label}_P{i}", locator=f"{label}:Para:{i}",
                                          paragraph_index=i, part=label, text=text))
    return _result("docx:ooxml_xml", units, warnings)


def _extract_pptx_xml(path):
    units, warnings = [], []
    with zipfile.ZipFile(path) as zf:
        names = {entry["name"] for _, entry in _archive_members(zf, office=True)}
        pres = "ppt/presentation.xml"
        slides = []
        if pres in names:
            rels = _relationships(zf, pres)
            slides = [rels.get(_rid(e)) for e in _xml(zf, pres).iter() if _tag(e) == "sldId"]
        if not slides:
            warnings.append("WARN_SLIDE_ORDER_FROM_FILENAME")
            slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                            key=lambda n: int(re.search(r"\d+", n)[0]))

        def add(part, kind):
            root = _xml(zf, part)
            if any(_tag(el) in {"pic", "chart", "oleObj", "blip"} for el in root.iter()):
                warnings.append("WARN_SLIDE_VISUAL_CONTENT")
            paras = (el for el in root.iter() if _tag(el) == "p")
            for i, para in enumerate(paras, 1):
                text = _para_text(para)
                if text:
                    units.append(dict(unit_id=f"S{idx}{kind[0]}{i}", locator=f"Slide:{idx} {kind}:{i}",
                                      slide=idx, paragraph_index=i, part=part, text=text))

        for idx, sf in enumerate(slides, 1):
            if sf not in names:
                warnings.append(f"ERR_SLIDE_MISSING:{idx}")
                continue
            before = len(units)
            add(sf, "Para")
            if len(units) == before:
                warnings.append(f"WARN_SLIDE_NO_TEXT:{idx}")
            notes = [n for n in _relationships(zf, sf).values() if n.startswith("ppt/notesSlides/")]
            if len(notes) == 1 and notes[0] in names:
                add(notes[0], "Note")
            elif notes:
                warnings.append("WARN_AMBIGUOUS_SLIDE_NOTES")
        if any(n.startswith("ppt/notesSlides/notesSlide") and n.endswith(".xml") for n in names):
            if not any(" Note:" in u["locator"] for u in units):
                warnings.append("WARN_UNRESOLVED_SLIDE_NOTES")
    return _result("pptx:ooxml_xml", units, warnings)


def _split_paragraphs(page_text):
    return [s.strip() for s in re.split(r"\n[ \t]*\n+", page_text) if s.strip()]


def _is_garbage_pdf_text(text):
    s = text.strip()
    if not s or re.search(r"(?i)\(cid:\d+\)|[\x00-\x08\x0b\x0e-\x1f\ufffd\ue000-\uf8ff]", s):
        return True
    return sum(ch.isalnum() for ch in s) < len(s.split()) * .4


def _pure_python_pdf_pages(raw):
    """Last resort for conventional page trees and simple Type1 text only."""
    if not raw.startswith(b"%PDF-") or re.search(rb"/(?:Encrypt|ObjStm|Identity-[HV]|CIDFont\w*|ToUnicode)\b", raw):
        raise ValueError("ERR_UNSUPPORTED_PDF_ENCODING")
    obj_map = {}
    for m in re.finditer(rb"(?<!\d)(\d{1,10})\s+\d+\s+obj\b(.*?)endobj", raw, flags=re.S):
        oid = int(m[1])
        if oid in obj_map or len(obj_map) > 20000:
            raise ValueError("ERR_PDF_OBJECTS")
        obj_map[oid] = m[2]

    remaining = MAX_TEXT_EXTRACT_BYTES

    def _decompress_stream(obj):
        nonlocal remaining
        match = re.search(rb"stream(?:\r\n?|\n)(.*?)\r?\n?endstream", obj, re.S)
        if not match:
            return b""
        data = match[1]
        filters = re.search(rb"/Filter\s*(\[[^\]]*\]|/\w+)", obj[:match.start()])
        if filters:
            for name in re.findall(rb"/(\w+)", filters[1]):
                if name in (b"ASCII85Decode", b"A85"):
                    data = base64.a85decode(data.strip(), adobe=True)
                elif name in (b"FlateDecode", b"Fl"):
                    stream = zlib.decompressobj()
                    data = stream.decompress(data, remaining + 1)
                    if not stream.eof:
                        raise ValueError("ERR_PDF_FLATE")
                elif name == b"ASCIIHexDecode":
                    data = bytes.fromhex(data.strip().rstrip(b">").decode("ascii"))
                else:
                    raise ValueError("ERR_PDF_FILTER")
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("ERR_PDF_SIZE")
        return data

    def _decode_pdf_literal(b: bytes) -> str:
        out = bytearray()
        i, n = 0, len(b)
        while i < n:
            ch = b[i]
            if ch == 92 and i + 1 < n:
                nxt = b[i + 1]
                esc_map = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12, ord("("): 40, ord(")"): 41, ord("\\"): 92}
                if nxt in esc_map:
                    out.append(esc_map[nxt])
                    i += 2
                    continue
                if 48 <= nxt <= 55:
                    oct_str = bytes([nxt])
                    j = i + 2
                    while j < min(i + 4, n) and 48 <= b[j] <= 55:
                        oct_str += bytes([b[j]])
                        j += 1
                    out.append(int(oct_str, 8) & 0xFF)
                    i = j
                    continue
                if nxt in (10, 13):
                    i += 2
                    continue
            out.append(ch)
            i += 1
        if out.startswith(b"\xfe\xff"):
            return out[2:].decode("utf-16-be", errors="replace")
        try:
            return out.decode("utf-8")
        except UnicodeDecodeError:
            return out.decode("latin-1", errors="replace")

    def _extract_stream_text(stream_bytes):
        # Consume nested literal strings as a single token. Emit only text-showing
        # operands, never resource names, comments or annotations inside BT..ET.
        i, n = 0, len(stream_bytes)
        chunks, current, tokens, array = [], [], [], None
        active = False
        while i < n:
            ch = stream_bytes[i]
            if ch in b" \t\r\n\0\f":
                i += 1
                continue
            if ch == 37:
                end = stream_bytes.find(b"\n", i)
                i = n if end < 0 else end + 1
                continue
            if ch == 40:
                j, depth = i + 1, 1
                while j < n and depth:
                    c = stream_bytes[j]
                    if c == 92:
                        j += 1
                    else:
                        depth += (c == 40) - (c == 41)
                    j += 1
                if depth:
                    raise ValueError("ERR_PDF_STRING")
                value = _decode_pdf_literal(stream_bytes[i + 1:j - 1])
                i = j
            elif ch == 60 and stream_bytes[i:i+2] != b"<<":
                end = stream_bytes.index(b">", i)
                buf = re.sub(rb"\s+", b"", stream_bytes[i + 1:end])
                bval = bytes.fromhex((buf + (b"0" if len(buf) % 2 else b"")).decode())
                value = bval[2:].decode("utf-16-be") if bval.startswith(b"\xfe\xff") else bval.decode("latin-1")
                i = end + 1
            else:
                j = i + 1
                while j < n and stream_bytes[j] not in b" \t\r\n\0\f[]<>()/%":
                    j += 1
                op = stream_bytes[i:j]
                i = j
                if op in (b"BT", b"ET", b"T*", b"Td", b"TD", b"Tm", b"'", b'"') and current:
                    chunks.append("".join(current))
                    current = []
                if op in (b"BT", b"ET"):
                    active = op == b"BT"
                if op == b"[":
                    array = []
                elif op == b"]" and array is not None:
                    tokens = ["".join(array)]
                    array = None
                    continue
                elif array is not None and re.fullmatch(rb"-\d+(?:\.\d+)?", op) and float(op) <= -120:
                    array.append(" ")
                if active and op in (b"Tj", b"TJ", b"'", b'"') and tokens:
                    current.append(tokens[-1])
                tokens = []
                continue
            if array is not None:
                array.append(value)
            else:
                tokens = [value]
        return "\n".join(chunks)

    page_objs: List[int] = []
    pages_kids: Dict[int, List[int]] = {}
    root_pages: Optional[int] = None
    for oid, body in obj_map.items():
        if re.search(rb"/Type\s*/Pages\b", body):
            km = re.search(rb"/Kids\s*\[(.*?)\]", body, flags=re.S)
            if km:
                pages_kids[oid] = [int(x) for x in re.findall(rb"(\d+)\s+\d+\s+R", km.group(1))]
            if b"/Parent" not in body:
                root_pages = oid

    def _walk_pages(oid: int, seen: set):
        if oid in seen:
            raise ValueError("ERR_PDF_PAGE_TREE")
        seen.add(oid)
        if oid in pages_kids:
            for k in pages_kids[oid]:
                _walk_pages(k, seen)
        elif oid in obj_map and re.search(rb"/Type\s*/Page\b(?!s)", obj_map[oid]):
            page_objs.append(oid)

    if root_pages is not None:
        _walk_pages(root_pages, set())
    if not page_objs or len(page_objs) > MAX_PDF_PAGES:
        raise ValueError("ERR_PDF_PAGE_TREE")

    pages_text: List[str] = []
    for poid in page_objs:
        body = obj_map.get(poid, b"")
        content_refs: List[int] = []
        arr_m = re.search(rb"/Contents\s*\[(.*?)\]", body, flags=re.S)
        if arr_m:
            content_refs = [int(x) for x in re.findall(rb"(\d+)\s+\d+\s+R", arr_m.group(1))]
        else:
            single_m = re.search(rb"/Contents\s+(\d+)\s+\d+\s+R", body)
            if single_m:
                content_refs = [int(single_m.group(1))]
        parts = []
        for cid in content_refs:
            if cid in obj_map:
                sb = _decompress_stream(obj_map[cid])
                if sb:
                    t = _extract_stream_text(sb)
                    if t:
                        parts.append(t)
        pages_text.append("\n\n".join(parts))

    return pages_text


def _external(cmd, deadline):
    timeout = min(deadline, _batch_end) - time.monotonic()
    if timeout <= 0:
        raise TimeoutError("extraction deadline")
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=min(timeout, 20), check=False)


def _ocr(path, deadline):
    languages = _external(["tesseract", "--list-langs"], deadline)
    codes = [s for s in ("eng", "chi_sim", "chi_tra") if s in languages.stdout.split()]
    flags = ["-l", "+".join(codes)] if codes else []
    res = _external(["tesseract", str(path.absolute()), "stdout", *flags], deadline)
    return res.stdout.strip() if res.returncode == 0 else ""


def _ocr_single_pdf_page(path, page_num, deadline):
    if time.monotonic() >= min(deadline, _batch_end) or not (shutil.which("pdftoppm") and shutil.which("tesseract")):
        return "", False
    try:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "page"
            res = _external(["pdftoppm", "-png", "-singlefile", "-scale-to", "2400",
                             "-f", str(page_num), "-l", str(page_num), str(path.absolute()), str(dest)], deadline)
            if res.returncode == 0 and dest.with_suffix(".png").is_file():
                return _ocr(dest.with_suffix(".png"), deadline), True
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "", True


def _pdf_backend(path, name, deadline):
    if name == "pdftotext":
        if not shutil.which(name):
            return []
        res = _external([name, "-layout", "-l", str(MAX_PDF_PAGES + 1), str(path.absolute()), "-"], deadline)
        if res.returncode:
            if "password" in res.stderr.lower():
                raise PermissionError()
            return []
        return res.stdout.removesuffix("\f").split("\f") if res.stdout else []
    if name == "stdlib":
        return _pure_python_pdf_pages(path.read_bytes())
    pages = []
    if name == "pymupdf":
        import fitz
        with fitz.open(str(path)) as doc:
            if doc.is_encrypted:
                raise PermissionError()
            for page in doc:
                if time.monotonic() >= deadline or len(pages) > MAX_PDF_PAGES:
                    raise TimeoutError()
                pages.append(page.get_text("text") or "")
    else:
        reader = __import__(name).PdfReader(str(path))
        if reader.is_encrypted:
            raise PermissionError()
        for page in reader.pages:
            if time.monotonic() >= deadline or len(pages) > MAX_PDF_PAGES:
                raise TimeoutError()
            pages.append(page.extract_text() or "")
    return pages


def _extract_pdf(path, ocr_budget_pages=8, ocr_budget_sec=45.0):
    with path.open("rb") as f:
        if not f.read(5) == b"%PDF-":
            return _failure("pdf", "ERR_CORRUPT_PDF:bad_header", page_count=0)
        f.seek(max(0, path.stat().st_size - 8192))
        tail = f.read()
    if re.search(rb"/Encrypt\b", tail):
        return _failure("pdf", "ERR_ENCRYPTED_PDF", "blocked", page_count=0)
    warnings = [] if b"%%EOF" in tail else ["WARN_PDF_MISSING_EOF"]
    pages, methods = [], []
    deadline = min(_batch_end, time.monotonic() + 25)
    for name in ("pdftotext", "pymupdf", "pypdf", "PyPDF2", "stdlib"):
        if name != "stdlib" and time.monotonic() >= deadline:
            continue
        if pages and (name == "stdlib" or not any(_is_garbage_pdf_text(t) for t in pages)):
            break
        try:
            texts = _pdf_backend(path, name, deadline)
        except PermissionError:
            return _failure("pdf:" + name, "ERR_ENCRYPTED_PDF", "blocked", page_count=0)
        except Exception:
            continue
        if len(texts) > MAX_PDF_PAGES:
            return _failure("pdf:" + name, "ERR_PDF_PAGE_LIMIT")
        if not texts:
            continue
        if not pages:
            pages, methods = texts, [name] * len(texts)
        elif len(texts) == len(pages):
            for i, new in enumerate(texts):
                if _is_garbage_pdf_text(pages[i]) and not _is_garbage_pdf_text(new):
                    pages[i], methods[i] = new, name
        else:
            warnings.append("WARN_PDF_BACKEND_PAGE_COUNT_CONFLICT")
    if not pages:
        return _failure("pdf", "ERR_PDF_CORRUPT_OR_UNSUPPORTED", page_count=0)
    units, missing, attempted, succeeded = [], [], [], []
    deadline = min(_batch_end, time.monotonic() + ocr_budget_sec)
    for i, text in enumerate(pages, 1):
        if _is_garbage_pdf_text(text):
            text = ""
            if len(attempted) < ocr_budget_pages:
                found, tried = _ocr_single_pdf_page(path, i, deadline)
                if tried:
                    attempted.append(i)
                if not _is_garbage_pdf_text(found):
                    text = found
                    methods[i - 1] = "tesseract_ocr"
                    succeeded.append(i)
            if not text:
                missing.append(i)
                methods[i - 1] = "missing"
        elif len(text.strip()) < 12:
            warnings.append(f"WARN_PDF_SPARSE_PAGE:{i}")
        for j, para in enumerate(_split_paragraphs(text), 1):
            loc = f"P{i}:Para{j}"
            units.append(dict(unit_id=loc, locator=loc, page=i, paragraph_index=j, text=para,
                              source_method=methods[i - 1]))
    if missing:
        warnings.insert(0, f"WARN_PARTIAL_PDF_MISSING_PAGES:{missing}")
    if succeeded:
        warnings.append("WARN_OCR_CHECK_AGAINST_IMAGE")
    extra = dict(page_count=len(pages), missing_text_pages=missing, ocr_attempted_pages=attempted,
                 ocr_succeeded_pages=succeeded, page_methods=methods)
    method = "pdf:" + "+".join(dict.fromkeys(methods))
    if not units:
        return _failure(method, "ERR_SCANNED_OR_EMPTY_PDF_NO_TEXT_LAYER", **extra)
    return _result(method, units, warnings, **extra)


def extract_document(path: Path) -> Dict[str, Any]:
    """Read a policy-checked source. Return an explicit status for every failed format."""
    try:
        path = Path(path)
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o444:
            return _failure("stat", "ERR_NOT_READABLE_REGULAR", "blocked")
        if st.st_size > MAX_TEXT_EXTRACT_BYTES:
            return _failure("stat", "WARN_LARGE_FILE_HASH_ONLY", "hash_only_large")
        with path.open("rb") as f:
            head = f.read(4096)
        if not head:
            return _failure("stat", "ERR_EMPTY_FILE")
        ext = path.suffix.lower()
        magic, mismatch = detect_magic(head, ext)
        if magic == "pdf":
            return _extract_pdf(path)
        if ext in {".xlsx", ".pptx", ".docx"}:
            return {".xlsx": _extract_xlsx_xml, ".pptx": _extract_pptx_xml, ".docx": _extract_docx_xml}[ext](path)
        if ext in {".zip", ".gz", ".bz2", ".xz"} or path.name.lower().endswith(ARCHIVE_TAR_SUFFIXES):
            return _inspect_archive(path)
        if ext in IMAGE_EXTS and magic in {"png", "jpeg", "tiff"}:
            if shutil.which("tesseract"):
                txt = _ocr(path, time.monotonic() + 20)
                if not _is_garbage_pdf_text(txt):
                    return _result("image:tesseract_ocr", [dict(unit_id="OCR:1", locator="OCR:1", text=txt)],
                                   ["WARN_OCR_CHECK_AGAINST_IMAGE"])
            return _failure("image", "WARN_IMAGE_NO_TEXT", "binary_asset")
        if magic == "text" and not mismatch:
            return _extract_csv(path) if ext in (".csv", ".tsv") else _extract_text_lines(path)
        if mismatch:
            return _failure("signature", "ERR_MAGIC_MISMATCH")
        return _failure("binary:" + magic, "WARN_UNSUPPORTED_TYPE", "binary_asset")
    except Exception as exc:
        code = str(exc)
        if not re.fullmatch(r"ERR_[A-Z_]{1,64}", code):
            code = "ERR_EXTRACTION:" + type(exc).__name__
        return _failure("exception", code)
