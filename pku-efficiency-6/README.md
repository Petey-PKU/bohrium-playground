# Research Library Skills (`pku-efficiency-6`)

Open-source Agent Skills for reproducible scientific file library management and version-aware, source-linked knowledge base QA.

## Included Skills

| Challenge | Skill Name | Directory | Core Capabilities |
|---|---|---|---|
| `challenge-2bfd9194` | `research-library-steward` | [`challenge-2bfd9194/`](./challenge-2bfd9194/SKILL.md) | Read-only permission/symlink/magic-byte audit, provenance-tagged metadata, SHA-256 + normalized-text dedup, 4-signal version DAG, non-destructive directory materialization, long-term archive handover, 8-gate independent replay verifier |
| `challenge-80dd5ddc` | `research-kb-grounded-qa` | [`challenge-80dd5ddc/`](./challenge-80dd5ddc/SKILL.md) | Coordinate-preserving multi-format chunking (PDF page+paragraph+OCR, MD/TXT/LaTeX section+line range, CSV/OOXML), offline bilingual BM25 + technical anchor dual-pool retriever, 1-to-1 claim citations, 5-tier honest uncertainty/abstention, 8-gate programmatic verbatim back-link verifier |

## Zero-Dependency Design
- **Core requirement**: Python 3.9+ standard library only (zero mandatory third-party packages, zero external API keys).
- **Automatic container accelerators**: Dynamically probes and utilizes `fitz` (PyMuPDF), `pypdf`, `pdftotext`, `pdftoppm + tesseract` OCR when present, with pure-stdlib fallbacks (including built-in OOXML `.docx`/`.xlsx`/`.pptx` XML parsing).

## Reproduce Local Adversarial Verification
```bash
PYTHONDONTWRITEBYTECODE=1 python3 local_tests/test_both_skills.py
```
This builds a synthetic 21-artifact adversarial research library (real multi-page PDF, scanned no-text PDF, corrupt/fake PDFs, OOXML `.docx`/`.xlsx`, Chinese & special-char filenames, basename collisions, exact SHA-256 duplicates, content-equivalent aliases, administrative version notes contradicting `FINAL_v3` + newer `mtime`, fork conflicts, wrong companion CSV labels, `chmod 000` files/dirs, broken symlinks, empty dirs, and zip-slip archives) and runs both Skills plus negative tamper/hallucination gate checks end-to-end.

## License
MIT License — see [`LICENSE`](./LICENSE).
