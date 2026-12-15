"""Physical source locations. No workbook execution, network or temp files."""
import csv
import io
import json
import math
import posixpath
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
import zlib


def numeric(x):
    try:
        n = float(str(x).strip().rstrip("%"))
        if math.isfinite(n):
            return n
    except (TypeError, ValueError):
        pass
    return None


def col(i):
    result = ""
    while i >= 0:
        result = chr(i % 26 + 65) + result
        i = i // 26 - 1
    return result


def cite(t, row, j, value):
    if t["sheet"]:
        coord = t["sheet"] + "!" + col(j) + str(row)
    else:
        coord, value = "row:" + str(row), t["lines"][row]
    return dict(source_file=t["source_file"], original_coordinate=coord, quote_or_value=value)


def table(name, sheet, physical, lines=None):
    nonempty = [(i, vals) for i, vals in physical if any(v.strip() for v in vals)]
    width = max((len(r) for _, r in nonempty), default=0)
    rows = [(i, r + [""]*(width-len(r))) for i, r in nonempty]
    start = next((k for k, (_, r) in enumerate(rows)
                  if (width == 1 or sum(bool(x) for x in r) >= 2)
                  and any(numeric(x) is not None for x in r)), len(rows))
    # Parameter/value sheets can start with text values before numeric settings.
    for k,(_,r) in enumerate(rows[:start]):
        if len(r)>1 and re.fullmatch(r"(?i)parameter|setting|参数",r[0].strip()):
            start = k+1
            break
    if start == len(rows) and len(rows) > 1:
        start = next((k+1 for k, (_, r) in enumerate(rows) if sum(map(bool, r)) >= 2), 1)
    header = [(i, r) for i, r in rows[:start] if width == 1 or sum(map(bool, r)) >= 2]
    headers = []
    for j in range(width):
        tokens = [r[j].strip() for _, r in header if r[j].strip()]
        headers.append(" ".join(dict.fromkeys(tokens)) or col(j))
    return dict(source_file=name, sheet=sheet, headers=headers, header_rows=rows[:start],
                rows=rows[start:], lines=lines or {})


def delimited(path, name):
    raw = path.read_text(encoding="utf-8-sig")
    lines = dict(enumerate(raw.splitlines(), 1))
    delim = max(",\t;|", key=lambda d: raw.count(d))
    reader = csv.reader(io.StringIO(raw), delimiter=delim)
    records = []
    for r in reader:
        records.append((reader.line_num, r))
    return table(name, "", records, lines)


def workbook(path, name, blockers):
    with zipfile.ZipFile(path) as z:
        book = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        targets = {r.get("Id"): posixpath.normpath(posixpath.join("xl", r.get("Target"))).lstrip("/")
                   for r in rels if r.get("TargetMode") != "External"}
        def rich(el):
            return "".join(t.text or "" for t in el.iterfind(".//{*}t"))
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            strings = [rich(s) for s in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        for sheet in book.iterfind(".//{*}sheet"):
            title = sheet.get("name")
            key = next(v for k, v in sheet.attrib.items() if k.endswith("}id") or k == "id")
            rows, formulas = [], {}
            previous = 0
            try:
                with z.open(targets[key]) as src:
                    for _, row in ET.iterparse(src):
                        if row.tag.split("}")[-1] != "row":
                            continue
                        vals = []
                        number = int(row.get("r", previous+1))
                        for c in row.findall("{*}c"):
                            addr = c.get("r", col(len(vals)) + str(number)).upper()
                            m = re.fullmatch(r"([A-Z]{1,3})([0-9]+)", addr)
                            if not m:
                                raise ValueError("invalid address " + addr)
                            if "r" not in row.attrib:
                                number = int(m[2])
                            j = 0
                            for letter in m[1]:
                                j = j*26 + ord(letter)-64
                            if int(m[2]) != number or j > 16384 or number <= previous:
                                raise ValueError("inconsistent coordinates " + addr)
                            v = c.findtext("{*}v", "")
                            if c.get("t") == "s":
                                v = strings[int(v)]
                            elif c.get("t") == "inlineStr":
                                v = rich(c)
                            elif c.get("t") == "e":
                                blockers.append(f"{name} {title}!{addr} Excel error {v}")
                            formula = c.find("{*}f")
                            if formula is not None:
                                formulas[addr] = formula.text
                                if not v:
                                    blockers.append(f"{name} {title}!{addr} formula lacks cached result")
                            if len(vals) < j:
                                vals.extend([""]*(j-len(vals)))
                            vals[j-1] = v
                        rows.append((number, vals))
                        previous = number
                        row.clear()
                t = table(name, title, rows)
                t["formulas"] = formulas
                yield t
            except (ValueError, KeyError, ET.ParseError, IndexError) as exc:
                blockers.append(f"{name} {title} unreadable sheet {exc}")


def json_leaves(x, path=""):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from json_leaves(v, path + "/" + k.replace("~", "~0").replace("/", "~1"))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from json_leaves(v, path + "/" + str(i))
    else:
        yield path, x


def pdf_pages(path):
    if shutil.which("pdftotext"):
        p = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
                           capture_output=True, timeout=90)
        if not p.returncode:
            return p.stdout.decode("utf8").removesuffix("\f").split("\f"), "pdftotext"
    for lib in ("pypdf", "PyPDF2"):
        try:
            module = __import__(lib)
            with path.open("rb") as f:
                return [p.extract_text() or "" for p in module.PdfReader(f).pages], lib
        except Exception:
            continue
    try:
        import fitz
        with fitz.open(str(path)) as pdf:
            return [p.get_text("text") for p in pdf], "PyMuPDF"
    except Exception:
        pass
    # Very limited fallback for literal text operators. Stream IDs are not pages.
    texts = []
    for m in re.finditer(rb"(?s)\bstream\r?\n(.*?)\r?\n?endstream", path.read_bytes()):
        data = m[1]
        try:
            data = zlib.decompress(data)
        except zlib.error:
            pass
        literals = re.findall(rb"\(((?:\\.|[^()\\])*)\)\s*Tj", data)
        texts.append("\n".join(v.decode("latin1") for v in literals))
    return texts, "unverified_stream"


def document(path, name, blockers):
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        pages, parser = pdf_pages(path)
        pages = [re.sub(r"(?im)^\s*---\s*Page\s+\d+\s*---\s*$","",s) for s in pages]
        if parser == "unverified_stream" or not pages or not any(re.search(r"\w", s) for s in pages):
            blockers.append(name + " needs_human_verification: PDF text unavailable or unverified, inspect original or OCR")
        for i, page in enumerate(pages, 1):
            label = "stream" if parser == "unverified_stream" else "page"
            if re.search(r"\w", page) is None:
                blockers.append(f"{name} {label} {i} needs_human_verification: no readable text")
            for n, line in enumerate(page.splitlines(), 1):
                if line.strip():
                    yield f"{label}:{i}/line:{n}", line
    elif suffix == ".json":
        yield from json_leaves(json.loads(path.read_text(encoding="utf-8-sig")))
    else:
        for i, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if line.strip():
                yield "line:" + str(i), line
