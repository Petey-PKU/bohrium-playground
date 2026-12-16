#!/usr/bin/env python3
"""Locate source evidence without changing the input tree."""
import argparse
import csv
import importlib
import io
import json
import posixpath
import re
import shutil
import subprocess
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as XML


def record(doc, location, text, **fields):
    doc['records'].append(dict(location=location, text=text, **fields))


def decode(doc, raw):
    for enc in (['utf-8-sig'] if raw.startswith(b'\xef\xbb\xbf') else []) + [
            'utf-8', 'gb18030', 'latin-1']:
        try:
            text = raw.decode(enc)
        except UnicodeError:
            continue
        doc['encoding'] = enc
        if enc in ('gb18030', 'latin-1'):
            doc['warnings'].append(f'{enc} fallback; verify encoding')
        if '\ufffd' in text:
            doc['warnings'].append('replacement character U+FFFD present')
        return text


def lines(doc, text):
    for i, line in enumerate(io.StringIO(text, newline=None), 1):
        record(doc, 'L%d' % i, line.rstrip('\n'), line=i)


def delimited(doc, text, sep):
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=sep, strict=True)
    end = 0
    for row in reader:
        start, end = end + 1, reader.line_num
        if start == 1:
            header = row
        elif len(row) != len(header):
            doc['warnings'].append(f'L{start}: width differs from header')
        record(doc, f'L{start}-L{end}', '\t'.join(row), header=header, values=row,
               line_start=start, line_end=end, is_header=start == 1)


class Number(str):
    """Preserve significant and exponent digits exactly."""


def json_values(doc, text):
    def unique(pairs):
        if len(dict(pairs)) < len(pairs):
            doc['warnings'].append('duplicate JSON key; last value shown')
        return dict(pairs)

    def reject(value):
        raise ValueError(f'invalid JSON constant {value}')

    def visit(obj, ptr):
        if isinstance(obj, (dict, list)) and obj:
            entries = obj.items() if isinstance(obj, dict) else enumerate(obj)
            for key, child in entries:
                visit(child, ptr + '/' + str(key).replace('~', '~0').replace('/', '~1'))
        else:
            typ = {Number: 'number', str: 'string', bool: 'boolean', type(None): 'null',
                   dict: 'object', list: 'array'}[type(obj)]
            record(doc, ptr, str(obj) if isinstance(obj, str) else json.dumps(obj),
                   pointer=ptr, value=obj, value_type=typ)

    visit(json.loads(text, parse_float=Number, parse_int=Number, parse_constant=reject,
                     object_pairs_hook=unique), '')


def yaml_subset(text):
    """Indentation blocks and simple scalars only. Reject ambiguous constructs."""
    def scalar(s):
        if s.startswith('"'):
            return json.loads(s)
        if s.startswith("'") and re.fullmatch(r"'(?:''|[^'])*'", s):
            return s[1:-1].replace("''", "'")
        if not s or s[0] in "&*!|>{[%'\"@?" or re.search(r':(?:\s|$)|\s[&*!]\w', s):
            raise ValueError(f'unsupported YAML scalar {s[:24]!r}')
        if s.lower() in ('true', 'false', 'null', '~'):
            return {'true': True, 'false': False}.get(s.lower())
        if re.fullmatch(r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[Ee][+-]?\d+)?', s):
            return json.loads(s)
        return s

    def pair(s):
        return re.fullmatch(r"""("[^"]+"|'[^']+'|[^:'"\[\]{}&*!?|>]+):(?:\s+(.*))?""", s)

    # Strip comments outside quoted scalars. In particular, don't truncate a
    # literal evidence line such as 'Arm #2' or an escaped double quote.
    def uncomment(raw):
        quote, escaped = None, False
        for i, ch in enumerate(raw):
            if escaped:
                escaped = False
            elif quote:
                if ch == quote:
                    quote = None
                elif ch == '\\' and quote == '"':
                    escaped = True
            elif not i or raw[i - 1].isspace():
                if ch == '#':
                    return raw[:i].rstrip()
                if ch in "\"'":
                    quote = ch
        return raw.rstrip()

    tokens = []
    for n, raw in enumerate(io.StringIO(text, newline=None), 1):
        if re.match(r' *\t', raw):
            raise ValueError(f'tab indent L{n}')
        line = uncomment(raw)
        if not line or line == '---' and not tokens:
            continue
        if line in ('---', '...') or line.startswith('%'):
            raise ValueError(f'document marker L{n}')
        depth = len(line) - len(line.lstrip(' '))
        s = line[depth:]
        while s.startswith('- '):
            tokens.append((depth, '-'))
            value = s[1:].lstrip(' ')
            depth += len(s) - len(value)
            s = value
        tokens.append((depth, s))

    def block(i):
        depth, first = tokens[i]
        seq = first == '-'
        if not seq and not pair(first):
            return scalar(first), i + 1
        obj = [] if seq else {}
        while i < len(tokens) and tokens[i][0] == depth:
            s = tokens[i][1]
            if seq and s != '-':
                break
            i += 1
            value = None
            if not seq:
                m = pair(s)
                if not m:
                    raise ValueError('missing key')
                key = scalar(m[1].strip())
                if not isinstance(key, str) or key in obj:
                    raise ValueError('duplicate or non-string key')
                if m[2]:
                    obj[key] = scalar(m[2])
                    continue
            if i < len(tokens) and (tokens[i][0] > depth or
                                    (not seq and tokens[i] == (depth, '-'))):
                value, i = block(i)
            if seq:
                obj.append(value)
            else:
                obj[key] = value
        return obj, i

    if tokens:
        result, end = block(0)
        if end != len(tokens):
            raise ValueError('ambiguous YAML indentation or mixed blocks')
        return result


def yaml_values(doc, text):
    lines(doc, text)
    try:
        try:
            import yaml
        except ImportError:
            doc['method'] = 'yaml_subset'
            doc['warnings'].append('stdlib subset: simple scalars and block lists/maps only')
            data = yaml_subset(text)
        else:
            doc['method'] = 'yaml.safe_load'
            data = yaml.safe_load(text)
        json.dumps(data, allow_nan=False)
        doc['data'] = data
    except Exception as exc:
        doc.update(method='raw_lines', reliability='raw_only')
        doc['warnings'].append(f'YAML parse unavailable; using original lines: {exc}')


def xml(z, path):
    root = XML.fromstring(z.read(path))
    for node in root.iter():
        node.tag = node.tag.rsplit('}', 1)[-1]
    return root


def xlsx(doc, z):
    def rich(el):
        return ''.join(item.text or '' for item in el.iter('t'))

    sheets = doc['sheets'] = []
    rels = xml(z, 'xl/_rels/workbook.xml.rels')
    paths = {r.get('Id'): posixpath.normpath(posixpath.join('xl', r.get('Target'))).lstrip('/')
             for r in rels if r.get('TargetMode') != 'External' and r.get('Target')}
    strings = []
    if 'xl/sharedStrings.xml' in z.namelist():
        strings = [rich(si) for si in xml(z, 'xl/sharedStrings.xml').findall('si')]
    workbook = xml(z, 'xl/workbook.xml')
    for desc in workbook.findall('./sheets/sheet'):
        name = desc.get('name', '')
        if not name:
            doc['warnings'].append('missing worksheet name')
        rid = next((v for k, v in desc.attrib.items() if k.rsplit('}', 1)[-1] == 'id'), '')
        meta = dict(name=name, merged_cells=[], header_candidates=[])
        sheets.append(meta)
        try:
            sheet = xml(z, paths[rid])
            meta['merged_cells'] = [m.get('ref') for m in sheet.findall('./mergeCells/mergeCell')]
            if meta['merged_cells']:
                doc['warnings'].append(f'{name}: merged cells; check multi-row headings and anchors')
            for i, row in enumerate(sheet.findall('./sheetData/row'), 1):
                idx = int(row.get('r', i))
                if len(meta['header_candidates']) < 3 and row.find('c') is not None:
                    meta['header_candidates'].append(idx)
                col = 0
                for c in row.findall('c'):
                    ref = c.get('r', '')
                    if ref:
                        col = 0
                        for ch in re.match('[A-Z]+', ref).group():
                            col = col * 26 + ord(ch) - 64
                    else:
                        col += 1
                        ref, j = str(idx), col
                        while j:
                            j, k = divmod(j - 1, 26)
                            ref = chr(k + 65) + ref
                    loc = f'{name}!{ref}'
                    val = c.findtext('v') or None
                    if c.get('t') == 's':
                        try:
                            if int(val) < 0:
                                raise IndexError
                            val = strings[int(val)]
                        except (IndexError, ValueError, TypeError):
                            doc['warnings'].append(f'{loc}: invalid shared string')
                            val = None
                    elif c.get('t') == 'inlineStr':
                        val = rich(c)
                    formula = c.findtext('f')
                    verify = formula is not None and val is None
                    if verify:
                        doc['warnings'].append(f'{loc}: no cached formula result')
                    record(doc, loc, val if val is not None else ('=' + formula if verify else ''),
                           sheet=name, cell=ref, value=val, formula=formula,
                           cached_value=val if formula is not None else None,
                           needs_formula_verification=verify)
        except Exception as exc:
            doc['warnings'].append(f'{name}: incomplete worksheet: {exc}')
    if not sheets:
        raise ValueError('no worksheets')


def docx(doc, z):
    def paragraph(p):
        return ''.join(n.text or '' if n.tag == 't' else '\t' if n.tag == 'tab' else '\n'
                       for n in p.iter() if n.tag in ('t', 'tab', 'br', 'cr'))

    def blocks(node):
        for child in node:
            if child.tag in ('p', 'tbl'):
                yield child
            elif child.tag in ('sdt', 'sdtContent', 'customXml', 'ins'):
                yield from blocks(child)

    np = nt = 0
    for item in blocks(xml(z, 'word/document.xml').find('body')):
        if item.tag == 'p':
            np += 1
            record(doc, f'Para {np}', paragraph(item), paragraph=np)
        else:
            nt += 1
            for r, tr in enumerate(item.findall('tr'), 1):
                for c, tc in enumerate(tr.findall('tc'), 1):
                    ps = [paragraph(p) for p in tc.iter('p')]
                    record(doc, f'Table {nt} R{r} C{c}', '\n'.join(ps), paragraphs=ps,
                           table=nt, row=r, column=c)


def pdf_literal(data, i):
    depth, out = 1, bytearray()
    while i < len(data):
        ch, i = data[i], i + 1
        if ch == 92 and i < len(data):  # backslash
            ch, i = data[i], i + 1
            if ch in b'\r\n':
                i += int(ch == 13 and data[i:i + 1] == b'\n')
                continue
            if ch in b'01234567':
                octal = re.match(rb'[0-7]{1,3}', data[i - 1:i + 2])[0]
                ch = int(octal, 8) % 256
                i += len(octal) - 1
            elif ch in b'nrtbf':
                ch = b'\n\r\t\b\f'[b'nrtbf'.index(ch)]
        elif ch == 40:
            depth += 1
        elif ch == 41:
            depth -= 1
            if not depth:
                return bytes(out), i
        out.append(ch)
    raise ValueError('unterminated literal string')


def pdf_text(stream):
    def string(raw):
        if raw[:2] in (b'\xfe\xff', b'\xff\xfe'):
            return raw.decode('utf-16', 'replace')
        try:
            return raw.decode()
        except UnicodeError:
            return raw.decode('cp1252', 'replace')

    result, parts = [], []
    i = 0
    token = re.compile(rb'%[^\r\n]*|<<|[<(\[\]]|[A-Za-z]+|-?[\d.]+')
    while True:
        match = token.search(stream, i)
        if not match:
            break
        op, i = match[0], match.end()
        if op == b'(':
            raw, i = pdf_literal(stream, i)
            parts.append(string(raw))
        elif op == b'<':
            end = stream.index(b'>', i)
            digits = b''.join(stream[i:end].split())
            parts.append(string(bytes.fromhex((digits + b'0' * (len(digits) % 2)).decode())))
            i = end + 1
        elif op in (b'Tj', b'TJ'):
            result.append(''.join(parts))
            parts.clear()
        elif parts and op.startswith(b'-') and float(op) < -200:
            parts.append(' ')
        elif op == b'[' or op.isalpha():
            parts.clear()
    return '\n'.join(result)


def streams(raw, warnings):
    if not raw.lstrip().startswith(b'%PDF-') or b'%%EOF' not in raw[-2048:]:
        raise ValueError('bad PDF header or missing EOF')
    objects = {(m[1], m[2]): m[3] for m in re.finditer(
        rb'(\d+)\s+(\d+)\s+obj\b(.*?)\bendobj\b', raw, re.S)}
    refs = re.compile(rb'(\d+)\s+(\d+)\s+R\b')
    leaves = [key for key, obj in objects.items() if re.search(rb'/Type\s*/Page\b', obj)]
    if not leaves:
        raise ValueError('no accessible PDF pages (corrupt or unsupported object streams)')
    catalog = next((obj for obj in objects.values() if re.search(rb'/Type\s*/Catalog\b', obj)), b'')
    seen, order, leaf_keys = set(), [], set(leaves)

    def walk(key):
        if key in seen:
            raise ValueError('page tree cycle')
        seen.add(key)
        if key in leaf_keys:
            order.append(key)
        else:
            kids = re.search(rb'/Kids\s*\[(.*?)\]', objects[key], re.S)
            for child in refs.findall(kids[1]):
                walk(child)

    try:
        walk(refs.search(catalog.split(b'/Pages', 1)[1]).groups())
        if not order:
            raise ValueError('empty page tree')
    except (IndexError, KeyError, ValueError, AttributeError, TypeError, RecursionError):
        warnings.append('PDF page tree unavailable; using object order')
        order = leaves

    def content(key):
        obj = objects[key]
        m = re.search(rb'\bstream[ \t]*(?:\r\n?|\n)', obj)
        if not m or b'endstream' not in obj:
            raise ValueError('bad content stream')
        head = obj[:m.start()]
        data = obj[m.end():obj.rindex(b'endstream')]
        if b'/Filter' in head:
            if not re.search(rb'/Filter\s*\[?\s*/(?:FlateDecode|Fl)\b', head):
                raise ValueError('unsupported PDF stream filter')
            data = zlib.decompress(data)
        return pdf_text(data)

    pages = []
    for i, key in enumerate(order, 1):
        parts = []
        m = re.search(rb'/Contents\s*(\[.*?\]|\d+\s+\d+\s+R\b)', objects[key], re.S)
        keys = refs.findall(m[1]) if m else []
        if len(keys) == 1 and objects.get(keys[0], b'').lstrip().startswith(b'['):
            keys = refs.findall(objects[keys[0]])
        for k in keys:
            try:
                parts.append(content(k))
            except Exception as exc:
                warnings.append(f'Page {i}: incomplete text: {exc}')
        pages.append('\n'.join(parts))
    return pages


def pdf(doc, raw):
    warnings = doc['warnings']
    candidates = ['fitz', 'pypdf', 'PyPDF2']
    if shutil.which('pdftotext'):
        candidates.insert(0, 'pdftotext')
    for backend in candidates:
        try:
            if backend == 'pdftotext':
                run = subprocess.run(['pdftotext', '-layout', '-', '-'], input=raw,
                                     capture_output=True, timeout=25)
                if run.returncode:
                    raise ValueError(f'exit {run.returncode}')
                pages = run.stdout.decode('utf-8', 'replace').split('\f')
                if pages and not pages[-1].strip() and len(pages) > 1:
                    pages.pop()
            else:
                lib = importlib.import_module(backend)
                if backend == 'fitz':
                    source = lib.open(stream=raw, filetype='pdf')
                else:
                    source = lib.PdfReader(io.BytesIO(raw)).pages
                pages = []
                try:
                    for i in range(len(source)):
                        try:
                            page = source[i]
                            text = page.get_text() if backend == 'fitz' else page.extract_text()
                            pages.append(text or '')
                        except Exception as exc:
                            warnings.append(f'{backend} Page {i + 1}: {exc}')
                            pages.append('')
                finally:
                    if backend == 'fitz':
                        source.close()
            if any(p.strip() for p in pages):
                doc.update(method=backend, reliability='extracted_text')
                break
            warnings.append(f'{backend}: no nonblank text')
        except ImportError:
            continue
        except Exception as exc:
            warnings.append(f'{backend}: {exc}')
    else:
        doc.update(method='stdlib_stream', reliability='stdlib_stream_unverified')
        pages = streams(raw, warnings)
        warnings.append('Verify against original pages; basic Tj/TJ only, no font mapping or OCR')
    for i, text in enumerate(pages, 1):
        status = 'text' if text.strip() else 'no_text_or_image_only'
        if status != 'text':
            warnings.append(f'Page {i}: {status}')
        if '\ufffd' in text:
            warnings.append(f'Page {i}: replacement character U+FFFD')
        record(doc, f'Page {i}', text, page=i, page_status=status, lines=text.splitlines())


def read_file(root, file):
    """Read a regular file only; paths are confined to the specified input root."""
    doc = dict(path=str(file), status='blocked', method='none', reliability='unknown',
               warnings=[], error=None, records=[])
    root, path = Path(root).absolute(), Path(file)
    if path.is_absolute():
        try:
            path = path.relative_to(root)
        except ValueError:
            doc['error'] = 'outside input root'
            return doc
    doc['path'] = str(path)
    try:
        if '..' in path.parts or root.is_symlink():
            raise ValueError('parent traversal or symbolic root')
        file = root
        for part in path.parts:
            file = file / part
            if file.is_symlink():
                raise ValueError('symbolic link')
        if not file.is_file():
            raise ValueError('missing or nonregular file')
    except (ValueError, OSError) as exc:
        doc['error'] = str(exc)
        return doc
    ext = path.suffix.lower().lstrip('.')
    try:
        if ext not in ('txt', 'md', 'csv', 'tsv', 'json', 'yaml', 'yml', 'docx', 'xlsx', 'pdf'):
            doc.update(status='unsupported', error='unsupported extension')
            return doc
        doc.update(method=ext, reliability='decoded_text')
        raw = file.read_bytes()
        if ext == 'pdf':
            pdf(doc, raw)
        elif ext in ('xlsx', 'docx'):
            doc.update(method='ooxml', reliability='xml_values')
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                (xlsx if ext == 'xlsx' else docx)(doc, archive)
        else:
            text = decode(doc, raw)
            if ext in ('csv', 'tsv'):
                delimited(doc, text, ',' if ext == 'csv' else '\t')
            elif ext == 'json':
                json_values(doc, text)
            elif ext in ('yaml', 'yml'):
                yaml_values(doc, text)
            else:
                lines(doc, text)
        doc['status'] = 'partial' if doc['warnings'] else 'ok'
    except Exception as exc:
        doc.update(status='partial' if doc['records'] else 'unreadable_corrupt',
                   error=f'{type(exc).__name__}: {exc}')
        if not doc['records']:
            doc['reliability'] = 'unknown'
    return doc


def extract_all(root):
    root = Path(root).absolute()

    def walk(path):
        try:
            if not path.is_symlink() and path.is_dir():
                children = sorted(path.iterdir())
            else:
                yield read_file(root, path)
                return
        except OSError as exc:
            yield dict(path=str(path.relative_to(root)), status='blocked',
                       method='none', reliability='unknown', error=str(exc),
                       warnings=[], records=[])
            return
        for child in children:
            yield from walk(child)

    return list(walk(root))


HELP = """Default ROOT /input. File results: path relative to ROOT, status ok/partial
(warnings or incomplete)/unsupported/blocked/unreadable_corrupt, method (decoder),
reliability (decoded_text, xml_values, raw_only, extracted_text, stdlib_stream_unverified
or unknown), warnings[], error or null, optional encoding. No symlinks or '..'.
Each record has location and text. TXT/MD/YAML: line (1-based); YAML data if
parsed (safe_load if available, else block subset). CSV/TSV: header, values
(raw strings), is_header, inclusive physical line_start/line_end. JSON: leaf
pointer (root ""), value, value_type; numbers encoded as original strings.
XLSX: sheets list names, merged_cells and header_candidates (first three occupied
rows); records give sheet, cell, value, formula without '=', cached_value or null,
needs_formula_verification (missing cache). No recalculation or date formatting.
DOCX: body paragraph or table/row/column indices + paragraphs per cell. PDF: page,
page_status text/no_text_or_image_only, lines (index from 1); no OCR. Verify
unverified streams visually. Search uses record text only, not metadata.
Optional PDF order: pdftotext -layout (25 s), fitz, pypdf, PyPDF2, stdlib stream.
Review warnings locally. JSON to stdout; --format markdown prints per-file reports."""


def main():
    parser = argparse.ArgumentParser(description='Read and locate source evidence',
                                     epilog=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_subparsers(dest='mode', required=True)
    for name, desc in [('inventory', 'File list with record_count, without records/data'),
                       ('read', 'Single file object with records and optional data'),
                       ('search', 'File list, record_count, match_count, matching records only'),
                       ('extract-all', 'List of complete file objects')]:
        sub = modes.add_parser(name, help=desc, description=desc, epilog=HELP,
                               formatter_class=argparse.RawDescriptionHelpFormatter)
        if name == 'read':
            sub.add_argument('file', help='relative path or absolute path under root')
        else:
            if name == 'search':
                sub.add_argument('query', help='case-insensitive literal substring')
            sub.add_argument('directory', nargs='?', metavar='ROOT')
        sub.add_argument('--root', help='input root (overrides positional ROOT)')
        sub.add_argument('--format', choices=('json', 'markdown'), default='json')
    args = parser.parse_args()
    root = args.root or getattr(args, 'directory', None) or '/input'
    single = args.mode == 'read'
    docs = [read_file(root, args.file)] if single else extract_all(root)
    if args.mode in ('inventory', 'search'):
        for doc in docs:
            records = doc.pop('records')
            doc.pop('data', None)
            doc['record_count'] = len(records)
            if args.mode == 'search':
                doc['records'] = [r for r in records if args.query.casefold() in r['text'].casefold()]
                doc['match_count'] = len(doc['records'])
    if args.format == 'json':
        print(json.dumps(docs[0] if single else docs, ensure_ascii=True, indent=2))
    else:
        for doc in docs:
            print('##', doc['path'], '—', doc['status'])
            print('\n~~~json\n' + json.dumps(doc, ensure_ascii=False, indent=2) + '\n~~~\n')


if __name__ == '__main__':
    main()
