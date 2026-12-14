"""Hash-linked render of an authored, authorized editable artifact."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from formats import EDITABLE_PREVIEW_EXTS, sha256_file
from integrity import safe_output, atomic_write, strict_loads


def _pdf(p):
    if not p.is_file() or not 128 <= p.stat().st_size <= 100 * 1024 * 1024:
        return False
    data = p.read_bytes()
    return data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:] and (
        re.search(rb"/Type\s*/Page\b", data) is not None or b"/ObjStm" in data)


def _authorized(root, digest):
    path = safe_output(root, "library_manifest.json")
    if not path.exists():
        return True
    records = strict_loads(path.read_bytes())["dimensions"]["2_metadata_fields"]["files"]
    return not any(r["sha256"] == digest and r["disclosure_prohibited"] for r in records)


def render(output_root, file, out_dir="previews"):
    root = Path(output_root).resolve()
    src = safe_output(root, file)
    dest = safe_output(root, out_dir)
    if not src.is_file() or src.suffix.lower() not in EDITABLE_PREVIEW_EXTS:
        raise ValueError("expected an editable output file")
    digest = sha256_file(src)
    if not _authorized(root, digest):
        raise ValueError("Protected input cannot be rendered for export")
    record = dict(op="render_preview", source_file=file, source_sha256=digest, pdf_preview=None,
                  preview_sha256=None, status="unavailable", reason="No supported renderer", renderer=None)
    office = shutil.which("soffice") or shutil.which("libreoffice")
    svg = shutil.which("rsvg-convert") if src.suffix.lower() == ".svg" else None
    if not svg and not office:
        return record
    record["renderer"] = Path(svg or office).name
    try:
        with tempfile.TemporaryDirectory(dir=root) as td:
            temp = Path(td)
            pdf = temp / (src.stem + ".pdf")
            command = ([svg, "-f", "pdf", "-o", str(pdf), str(src)] if svg else
                       [office, "-env:UserInstallation=" + (temp / "profile").as_uri(),
                        "--headless", "--convert-to", "pdf", "--outdir", td, str(src)])
            run = subprocess.run(command, timeout=60, capture_output=True)
            if run.returncode or not _pdf(pdf) or sha256_file(src) != digest:
                raise ValueError("no valid new PDF or source changed")
            target = dest / f"{src.name}.{digest[:12]}.pdf"
            rel = target.relative_to(root).as_posix()
            safe_output(root, rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and sha256_file(target) != sha256_file(pdf):
                target = dest / f"{src.name}.{digest[:12]}.{sha256_file(pdf)[:12]}.pdf"
                rel = target.relative_to(root).as_posix()
                safe_output(root, rel)
            if not target.exists():
                atomic_write(target, pdf.read_bytes())
            if sha256_file(target) != sha256_file(pdf):
                raise ValueError("render target collision")
            record.update(status="ok", reason="", pdf_preview=rel, preview_sha256=sha256_file(target))
    except (subprocess.TimeoutExpired, ValueError, OSError) as exc:
        record.update(status="failed", reason=type(exc).__name__)
    return record


def check_previews(output_root, ops):
    root = Path(output_root)
    exempt, verified, errors = set(), set(), []
    for e in ops:
        if not isinstance(e, dict) or e.get("status") != "ok":
            continue
        if e.get("op") in ("copy", "quarantine", "restore", "ingest"):
            exempt.add(e.get("dst"))
        if e.get("op") == "extract_archive":
            exempt.update(m.get("dst") for m in e.get("extracted_files", []) if isinstance(m, dict))
        if e.get("op") != "render_preview":
            continue
        try:
            src, pdf = (safe_output(root, e[k]) for k in ("source_file", "pdf_preview"))
            if (not e.get("renderer") or not _pdf(pdf) or sha256_file(src) != e["source_sha256"]
                    or sha256_file(pdf) != e["preview_sha256"] or not _authorized(root, e["source_sha256"])
                    or not pdf.name.startswith(f"{src.name}.{e['source_sha256'][:12]}.")):
                raise ValueError("invalid render provenance")
            verified.add(e["source_file"])
        except (KeyError, ValueError, TypeError, OSError):
            errors.append("Invalid source or PDF render record")
    for p in root.rglob("*"):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and p.suffix.lower() in EDITABLE_PREVIEW_EXTS and rel not in exempt | verified:
            errors.append("Missing verified PDF preview for " + rel)
    return errors
