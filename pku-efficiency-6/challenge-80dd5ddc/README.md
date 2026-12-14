# Research KB Grounded QA · v5.0

Answer questions over mixed research files with a separate evidence trail for each claim. A reader can locate the version, inspect an exact quote and tell which parts of an answer remain unknown.

## Local setup

Use Python 3.9+ on a POSIX filesystem. Keep this package together. The scripts, templates and synthetic tests are included as source. No installation, network, external account or model key is required. Run the [example](examples/minimal_example.md) from this directory. For the complete local test suite run `python3 -B eval_kit/evaluate.py`. It creates disposable fixtures, including links and permission cases.

For a real case follow [SKILL.md](SKILL.md). On Harbor the skill root is `/skills/weekly-skill`. Elsewhere substitute its local path. Supply a read-only input directory with `case.json`, `task.md` and materials. Use fresh, private, separate work and output directories. Keep logs, caches and binaries outside the installed skill. Use one writer. When controls or materials change, preserve prior outputs and start a fresh run.

The standard library handles text, CSV, Office XML, archive inventory and simple PDF streams. Where already available, the tools try Poppler, PyMuPDF, pypdf or PyPDF2 for PDF text, Tesseract for OCR and LibreOffice or librsvg for rendered previews. These optional host tools are neither bundled nor required by the example. Use trusted, isolated readers. Report gaps if tools are absent or extraction is partial. Do not infer results from filenames or cached formulae alone.

## Working files and deliverables

1. `scripts/index_corpus.py` builds `library_manifest.json`, `kb_index.json`, `INPUT_SHA256SUMS.txt` and `operations_log.json` in output. Read the bounded `corpus_brief.md` and ranked `retrieval.json` in work. Review both controls for questions missed by the parser.
2. Use `scripts/search_kb.py` to search by version, inspect units and assemble one or many citations. Check surrounding context, table headers and contradiction evidence. Execute requested repairs and read back the repaired paths. See [commands, coordinates and abstention](references/citation_and_abstention_spec.md).
3. Author `result.json` and `qa_report.md`. Bind claims to their evidence, name missing evidence and distinguish conflicting values, absence and inaccessible sources. For closed answer types adapt [evidence_map.json content](templates/citation_and_abstention_guide.json) using exact JSON pointers. The original IDs and types must survive.
4. `scripts/verify_qa.py` checks contract shape, question coverage, literal spans, roles, search receipts, repairs and the rebuilt index. Inspect `citation_audit.json` for the evidence ledger and advisories.

## Acceptance and recovery

Check every requested field, destination, search and exception against both controls. Save a partial native result early. Keep any additional audit fields outside closed contracts. A verifier failure leaves the author's result intact. Inspect the named audit findings, correct the underlying artifacts, verify again and keep any unresolved limitations explicit.

Run the exported `replay_verify.py` with both input and output roots after the last edit. Keep a trusted copy of its digest separately. Replay checks sealed bytes and modes. Review scientific meaning, remaining access restrictions, completeness of prose-only requests and rendered pages manually. The file-level access filter and a limited check for literal protected identifiers in answers and reports cannot guarantee redaction of arbitrary free text or figures.

See the [evidence dictionary and limits](references/6dim_audit_and_version_rules.md) and the [manifest schema](templates/manifest_6dim_schema.json).
