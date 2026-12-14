"""Local format regression tests. Expected values come from independent fixture bytes."""
import base64
import csv
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import formats


def small_pdf(*streams):
    """Only the lightweight fallback is under test. Omit xref, use real filtered streams."""
    kids = " ".join(f"{2*i + 3} 0 R" for i in range(len(streams)))
    data = (f"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
            f"2 0 obj << /Type /Pages /Count {len(streams)} /Kids [{kids}] >> endobj\n").encode()
    for i, stream in enumerate(streams):
        p = 2 * i + 3
        buf = base64.a85encode(zlib.compress(stream), adobe=True)
        data += (f"{p} 0 obj << /Type /Page /Parent 2 0 R /Contents {p+1} 0 R >> endobj\n"
                 f"{p+1} 0 obj << /Length {len(buf)} /Filter [/ASCII85Decode /FlateDecode] >>\n"
                 "stream\n").encode() + buf + b"\nendstream\nendobj\n"
    return data + b"%%EOF\n"


class FormatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "library"
        self.root.mkdir()

    def document(self, name, data):
        p = self.root / name
        p.write_bytes(data)
        return formats.extract_document(p)

    def package(self, name, parts):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as zf:
            for key, value in parts.items():
                zf.writestr(key, value)
        return formats.extract_document(path)

    def test_symlink_scope_includes_every_intermediate_component(self):
        root = self.root
        (root / "file").write_bytes(b"lab notes")
        (root / "alias").symlink_to("file")
        (root / "via_parent").symlink_to("../library/file")
        (root / "escape").symlink_to("../elsewhere")
        (root / "cycle").symlink_to("cycle")
        (root / "broken").symlink_to("missing")
        self.assertTrue(formats.inspect_permissions_and_symlink(root / "alias", root)["effective_readable"])
        for p in (root / "via_parent", root / "escape", root / "cycle", root / "broken", root.parent):
            with self.subTest(path=p.name):
                self.assertFalse(formats.inspect_permissions_and_symlink(p, root)["effective_readable"])

    def test_permissions_root_ancestor_link_and_special(self):
        folder = self.root / "locked"
        folder.mkdir()
        (folder / "data").write_bytes(b"lab notes")
        (self.root / "link").symlink_to("locked")
        (self.root / "copy").symlink_to("locked/data")
        os.mkfifo(self.root / "pipe")
        self.assertTrue(formats.inspect_permissions_and_symlink(self.root / "pipe", self.root)["is_special_device"])
        self.assertFalse(formats.extract_document(self.root / "pipe")["ok"])
        for locked in (folder, self.root):
            try:
                locked.chmod(0o600)
                for rel in ("locked/data", "copy", "link/data"):
                    self.assertFalse(formats.inspect_permissions_and_symlink(self.root / rel, self.root)["effective_readable"])
            finally:
                locked.chmod(0o700)

    def test_physical_lines_bom_endianness_and_gb18030(self):
        for encoding in ("utf-8-sig", "utf-32", "utf-16", "utf-16-be", "utf-16-le", "gb18030"):
            with self.subTest(encoding=encoding):
                doc = self.document("notes.txt", "title A\r\n记录 a\fB\rfinal".encode(encoding))
                self.assertEqual([u["text"] for u in doc["units"]], ["title A", "记录 a\fB", "final"])

    def test_csv_semicolons_embedded_punctuation_and_exact_quoted_lines(self):
        data = 'sample;note;other\rA;"x,y,y,y,y,y,y,\r2";"B\r3"\rC;D;E\r'
        doc = self.document("lab.csv", data.encode())
        self.assertEqual(doc["rows"][0]["other"], "B\n3")
        self.assertEqual(doc["units"][1]["text"], 'A;"x,y,y,y,y,y,y,\n2";"B\n3"')
        self.assertEqual([u["locator"] for u in doc["units"]], ["L1", "L2-L4", "L5"])

    def test_csv_large_duplicate_reserved_and_malformed(self):
        old = csv.field_size_limit()
        data = "a,a,a__2,,_locator\n1,2,3,4,5," + "x" * 150000
        doc = self.document("a.csv", data.encode())
        self.assertEqual(len(set(doc["headers"])), 5)
        self.assertEqual([doc["rows"][0][h] for h in doc["headers"]], list("12345"))
        self.assertEqual(doc["rows"][0]["_locator"], "L2")
        self.assertEqual(doc["rows"][0]["_extra_fields"], ["x" * 150000])
        bad = self.document("a.csv", b'id,note\nZ,"unfinished\nY,2\n')
        self.assertFalse(bad["ok"])
        self.assertIn("L2", bad["error"])
        self.assertEqual(csv.field_size_limit(), old)

    def test_sheet_column_identity_formula_cache_and_epoch(self):
        doc = self.package("series.xlsx", {
            "xl/workbook.xml": '<workbook xmlns:r="rel"><workbookPr date1904="1"/><sheets>'
                               '<sheet name="Data, A" r:id="a"/><sheet name="Lab" r:id="b"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="a" Target="worksheets/sheet9.xml"/>'
                                          '<Relationship Id="b" Target="/xl/worksheets/sheet2.xml"/></Relationships>',
            "xl/styles.xml": '<styleSheet><cellXfs><xf/><xf numFmtId="10"/></cellXfs></styleSheet>',
            "xl/sharedStrings.xml": '<sst><si><r><t>ra</t></r><rPh><t>ignore</t></rPh><r><t>te</t></r></si></sst>',
            "xl/worksheets/sheet9.xml": '<worksheet><row><c><v>id</v></c><c><v>temp</v></c>'
                                        '<c t="s"><v>0</v></c></row><row><c r="A17"><v>T4</v></c>'
                                        '<c r="C17" s="1"><f>1/4</f><v>0.25</v></c></row></worksheet>',
            "xl/worksheets/sheet2.xml": '<worksheet><row><c t="inlineStr"><is><t>label</t></is></c></row></worksheet>',
        })
        self.assertEqual([u["locator"] for u in doc["units"]],
                         ["Sheet:Data, A Row:1", "Sheet:Data, A Row:17", "Sheet:Lab Row:1"])
        cell = doc["units"][1]
        self.assertEqual(cell["col_map"], {"A": "T4", "C": "0.25"})
        self.assertEqual(cell["formulas"]["C17"]["expression"], "1/4")
        self.assertEqual((cell["date_epoch"], cell["num_format_ids"]["C17"]), ("1904", "10"))
        self.assertNotIn("temp", doc["rows"][0])
        self.assertEqual(doc["rows"][0]["rate"], "0.25")

    def test_xlsx_conflicting_addresses_and_negative_string_refs(self):
        for bad in ('<c r="A2"><v>2</v></c>', '<c t="s"><v>-1</v></c>', '<c r="A1"/><c r="A1"/>'):
            with self.subTest(cell=bad):
                doc = self.package("bad.xlsx", {
                    "xl/worksheets/sheet1.xml": f'<worksheet><row r="1">{bad}</row></worksheet>',
                    "xl/sharedStrings.xml": '<sst><si><t>misleading last string</t></si></sst>',
                })
                self.assertFalse(doc["ok"])
                self.assertEqual(doc["units"], [])

    def test_docx_structural_blank_breaks_and_table_paragraphs(self):
        doc = self.package("report.docx", {
            "word/document.xml": '<document><body><p/><sdt><sdtContent><p><t>1</t><tab/><t>25</t>'
                                  '<br/><t>mg</t></p></sdtContent></sdt><tbl><tr><tc><p><t>2</t></p>'
                                  '<p><t>25</t></p></tc><tc><p><t>mg</t></p></tc></tr></tbl></body></document>',
            "word/endnotes.xml": '<endnotes><p/><p><t>unverified</t></p></endnotes>',
        })
        self.assertEqual([u["locator"] for u in doc["units"]], ["Para:2", "Table:1 Row:1", "endnotes:Para:2"])
        self.assertEqual(doc["units"][0]["text"], "1\t25\nmg")
        self.assertEqual(doc["units"][1]["cell_paragraphs"], [["2", "25"], ["mg"]])
        self.assertNotIn("225", doc["full_text"])

    def test_pptx_slide_gap_preserved_and_notes_follow_relationship(self):
        doc = self.package("slides.pptx", {
            "ppt/presentation.xml": '<presentation xmlns:r="rel"><sldId r:id="A"/><sldId r:id="B"/></presentation>',
            "ppt/_rels/presentation.xml.rels": '<Relationships><Relationship Id="A" Target="slides/slide3.xml"/>'
                                                '<Relationship Id="B" Target="slides/slide1.xml"/></Relationships>',
            "ppt/slides/slide1.xml": '<sld><p/><p><t>data</t></p></sld>',
            "ppt/slides/_rels/slide1.xml.rels": '<Relationships><Relationship Id="N" '
                                                'Target="../notesSlides/notesSlide9.xml"/></Relationships>',
            "ppt/notesSlides/notesSlide9.xml": '<notes><p><t>14</t></p></notes>',
        })
        self.assertEqual(doc["status"], "partial")
        self.assertEqual([(u["locator"], u["text"]) for u in doc["units"]],
                         [("Slide:2 Para:2", "data"), ("Slide:2 Note:1", "14")])

    def test_office_size_limit_and_dtd(self):
        with mock.patch.object(formats, "MAX_XML_BYTES", 24):
            self.assertFalse(self.package("bad.docx", {"word/document.xml": "<p><t>oversized sample</t></p>"})["ok"])
        doc = self.package("bad.docx", {"word/document.xml": '<!DOCTYPE x [<!ENTITY x "extra">]><p>&x;</p>'})
        self.assertFalse(doc["ok"])

    def test_zip_crc_inventory_hash_and_private_member(self):
        doc = self.package("notes.zip", {"lab/μ.txt": b"mass 42"})
        self.assertEqual(doc["archive_entries"][0]["sha256"], hashlib.sha256(b"mass 42").hexdigest())
        self.assertEqual(doc["units"], [])
        damaged = (self.root / "notes.zip").read_bytes().replace(b"mass 42", b"mass 41")
        self.assertFalse(self.document("notes.zip", damaged)["ok"])
        hidden = self.package("notes.zip", {"lab/x.txt": b"x" * 65532 + b"DISCLOSURE_PROHIBITED"})
        self.assertFalse(hidden["ok"])
        self.assertEqual(hidden["archive_entries"], [])

    def test_archive_names_types_and_limits(self):
        link = zipfile.ZipInfo("alias")
        link.external_attr = 0o120777 << 16
        for members in ({"../x": "1"}, {"a\\x": "2"}, {"A": "1", "a": "2"},
                        {"a": "1", "a/x": "2"}, {"a/x": "2", "a": "1"}, {link: "3"}):
            with self.subTest(names=list(members)):
                self.assertFalse(self.package("bad.zip", members)["ok"])
        with mock.patch.object(formats, "MAX_ARCHIVE_MEMBERS", 1):
            self.assertFalse(self.package("many.zip", {"a": "", "b": ""})["ok"])
        with mock.patch.object(formats, "MAX_ARCHIVE_EXTRACT_BYTES", 4):
            self.assertFalse(self.package("large.zip", {"a": "111", "b": "22"})["ok"])

    def test_tar_hash_and_special_member(self):
        path = self.root / "lab.tar.gz"
        for special in (False, True):
            with tarfile.open(path, "w:gz") as archive:
                item = tarfile.TarInfo("file")
                item.size = 3
                archive.addfile(item, io.BytesIO(b"abc"))
                if special:
                    item = tarfile.TarInfo("special")
                    item.type = tarfile.FIFOTYPE
                    archive.addfile(item)
            doc = formats.extract_document(path)
            if special:
                self.assertFalse(doc["ok"])
            else:
                self.assertEqual(doc["archive_entries"][0]["sha256"], hashlib.sha256(b"abc").hexdigest())

    def test_pdf_filter_chain_text_operators_and_page_identity(self):
        pdf = small_pdf(b"BT (not evidence) /F1 12 Tf (Temperature) Tj ET",
                        b"BT [(7.4) -200 (dB)] TJ ET", b"BT <3432> Tj ET")
        self.assertEqual(formats._pure_python_pdf_pages(pdf), ["Temperature", "7.4 dB", "42"])
        with self.assertRaises(ValueError):
            formats._pure_python_pdf_pages(pdf.replace(b"/Catalog", b"/Catalog /Encoding /Identity-H"))
        protected = self.document("secret.pdf", pdf.replace(b"%%EOF", b"/Encrypt 9 0 R\n%%EOF"))
        self.assertEqual(protected["status"], "blocked")
        self.assertEqual(protected["units"], [])

    def test_pdf_per_page_recovery_and_ocr_budget(self):
        def backend(path, name, deadline):
            if name == "pdftotext":
                return ["First page title", "(cid:210)", "", "", "Last page confirmed"]
            return ["", "Page two via fallback", "", "", ""]

        with mock.patch.object(formats, "_pdf_backend", side_effect=backend), \
                mock.patch.object(formats, "_ocr_single_pdf_page", return_value=("OCR: candidate", True)) as ocr:
            path = self.root / "mixed.pdf"
            path.write_bytes(b"%PDF-1.4\n%%EOF")
            doc = formats._extract_pdf(path, ocr_budget_pages=1)
            self.assertEqual(ocr.call_count, 1)
            self.assertEqual(ocr.call_args.args[1], 3)
            self.assertEqual(doc["missing_text_pages"], [4])
            self.assertEqual(doc["ocr_succeeded_pages"], [3])
            self.assertEqual(doc["page_methods"][:2], ["pdftotext", "pymupdf"])
            self.assertEqual(doc["units"][-1]["locator"], "P5:Para1")
            self.assertEqual(doc["status"], "partial")

    def test_pdf_timeout_and_batch_deadline(self):
        with mock.patch.object(formats.shutil, "which", return_value="binary"), \
                mock.patch.object(formats.subprocess, "run", side_effect=subprocess.TimeoutExpired("mock", 1)) as runner:
            self.assertEqual(formats._ocr_single_pdf_page(self.root / "f.pdf", 3, float("inf")), ("", True))
            self.assertEqual(runner.call_count, 1)
            with mock.patch.object(formats, "_batch_end", 0):
                self.assertEqual(formats._ocr_single_pdf_page(self.root / "f.pdf", 3, float("inf")), ("", False))
            self.assertEqual(runner.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
