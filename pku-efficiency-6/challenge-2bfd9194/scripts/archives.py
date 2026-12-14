"""No-overwrite archive transfer with member-by-member source reconciliation."""
import gzip
import os
import shutil
import stat
import tarfile
import tempfile
import zipfile
from pathlib import Path

from catalog import file_path, require, save
from doc_extract import sha256_file
from formats import _inspect_archive
from integrity import safe_output, sums


def members(src, dst, forbidden):
    require(src.name.lower().endswith((".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2")),
            "Only ZIP and TAR archives supported")
    result = _inspect_archive(src)
    require(result["ok"], "Archive rejected: " + str(result.get("error")))
    rows = []
    for m in result["archive_entries"]:
        if m["is_dir"]:
            continue
        require(m["sha256"] and m["sha256"] not in forbidden, "Restricted archive member")
        rows.append(dict(member=m["name"], dst=dst + "/" + m["name"], sha256=m["sha256"]))
    require(rows, "Empty archive")
    return rows


def verify_extraction(out, dst, rows):
    folder = safe_output(out, dst)
    require(folder.is_dir(), f"Missing extracted directory {dst}")
    actual = {p.relative_to(out).as_posix(): sha256_file(p)
              for p in folder.rglob("*") if p.is_file()}
    require(actual == {r["dst"]: r["sha256"] for r in rows}, f"Extracted member set or hash mismatch in {dst}")


def extract(src, out, dst, rows):
    """Publish a complete directory or reuse a matching tree. Never merge over stale files."""
    folder = safe_output(out, dst)
    if not folder.exists():
        folder.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
            stage = Path(tmp) / "stage"
            stage.mkdir()
            is_zip = src.suffix.lower() == ".zip"
            with (zipfile.ZipFile(src) if is_zip else tarfile.open(src, "r:*")) as arc:
                for row in rows:
                    member = row["member"]
                    sink = safe_output(stage, member)
                    sink.parent.mkdir(parents=True, exist_ok=True)
                    stream = arc.open(member) if is_zip else arc.extractfile(member)
                    with stream, sink.open("xb") as fp:
                        shutil.copyfileobj(stream, fp)
                    require(sha256_file(sink) == row["sha256"], f"Member changed: {member}")
                    sink.chmod(0o600)
            os.rename(stage, folder)
    verify_extraction(out, dst, rows)


def inventory(out, src, dst, blocked):
    folder = safe_output(out, src)
    archive = file_path(out, dst)
    require(folder.is_dir() and folder not in archive.parents, "Bundle needs an independent source directory")
    rows = []
    for p in sorted(folder.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(out).as_posix()
        safe_output(out, rel)
        h = sha256_file(p)
        require(h not in blocked, f"Bundle would include a restricted or quarantined file: {rel}")
        rows.append(dict(member=p.relative_to(folder).as_posix(), sha256=h,
                         mode=stat.S_IMODE(p.stat().st_mode) & 0o666, size_bytes=p.stat().st_size))
    require(rows, "No files to bundle")
    return rows


def check_bundle(out, src, dst, blocked, receipt):
    path = file_path(out, dst)
    require(receipt["dst_sha256"] == sha256_file(path), f"Bundle digest mismatch: {dst}")
    require(file_path(out, dst + ".sha256").read_bytes() == sums([(receipt["dst_sha256"], path.name)]),
            f"Bundle checksum sidecar mismatch: {dst}")
    expected = inventory(out, src, dst, blocked)
    require(receipt["files_archived"] == len(expected), "Bundle count changed")
    with tarfile.open(path, "r:gz") as tf:
        import hashlib
        count = 0
        for m in tf:
            require(m.isfile() and count < len(expected), "Unexpected bundle member")
            h = hashlib.sha256()
            with tf.extractfile(m) as fp:
                for chunk in iter(lambda: fp.read(65536), b""):
                    h.update(chunk)
            require(dict(member=m.name, sha256=h.hexdigest(), mode=m.mode, size_bytes=m.size) == expected[count],
                    f"Bundle member mismatch at {m.name}")
            count += 1
        require(count == len(expected), "Missing bundle members")


def bundle(out, src, dst, blocked):
    rows = inventory(out, src, dst, blocked)
    sink = file_path(out, dst)
    sidecar = file_path(out, dst + ".sha256")
    sink.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=sink.parent) as td:
        tmp = Path(td) / "payload"
        with tmp.open("xb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w") as tf:
                for row in rows:
                    info = tarfile.TarInfo(row["member"])
                    info.size, info.mode = row["size_bytes"], row["mode"]
                    with (out / src / row["member"]).open("rb") as fp:
                        tf.addfile(info, fp)
        h = sha256_file(tmp)
        line = sums([(h, sink.name)])
        require(not sidecar.exists() or sidecar.read_bytes() == line, f"Occupied checksum sidecar: {dst}")
        if sink.exists():
            require(sha256_file(sink) == h, f"Occupied bundle: {dst}")
        else:
            tmp.chmod(0o600)
            os.link(tmp, sink)
    save(sidecar, line.decode())
    result = dict(dst_sha256=h, files_archived=len(rows), src_dir=src)
    check_bundle(out, src, dst, blocked, result)
    return result
