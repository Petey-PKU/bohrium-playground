# Research Library Steward · v5.0

Prepare a research handover in which another person can trace an archived file, a recovered path or a catalog field back to the supplied materials.

## Local setup

Use Python 3.9+ on a POSIX filesystem. Keep this package together. The scripts, templates and synthetic tests are included as source. No installation, network, external account or model key is required. Run the [example](examples/minimal_example.md) from this directory. For the complete local test suite run `python3 -B eval_kit/evaluate.py`. It creates disposable fixtures, including links and permission cases.

For a real case follow [SKILL.md](SKILL.md). On Harbor the skill root is `/skills/weekly-skill`. Elsewhere substitute its local path. Supply a read-only input directory with `case.json`, `task.md` and materials. Use fresh, private, separate work and output directories. Keep logs, caches and binaries outside the installed skill. Use one writer. When controls or materials change, preserve prior outputs and start a fresh run.

The standard library handles text, CSV, Office XML, archive inventory and simple PDF streams. Where already available, the tools try Poppler, PyMuPDF, pypdf or PyPDF2 for PDF text, Tesseract for OCR and LibreOffice or librsvg for rendered previews. These optional host tools are neither bundled nor required by the example. Use trusted, isolated readers. Report gaps if tools are absent or extraction is partial. Do not infer results from filenames or cached formulae alone.

## Working files and deliverables

1. `scripts/inspect_library.py` builds the six-dimension inventory, a bounded `library_brief.md`, `library_audit.json` and a reviewable `plan_draft.json` in work. The manifest and readable-source checksum list go to output. Explicit source paths and some grouped destinations can seed the draft. Review all proposals, especially prose, aliases and owner-only retention.
2. `scripts/lib_ops.py apply-plan` uses your approved [operation plan](templates/ops_plan_template.json). It writes the actual files and pointers, `metadata_catalog.csv`, `library_manifest.json`, `operations_log.json` and `search_results.json`. Reconcile exact destinations and collision paths. For archive checks, restoration, metadata changes and alternatives see [operation recipes](references/exception_and_recovery_playbook.md).
3. Author `result.json` and `handover_report.md` with the source-to-output mapping, evidence for current and historical versions, findings, changes and recovery needs. `scripts/audit_output.py` checks these against input evidence and operation records, produces `audit_report.json` and seals the directory.

## Acceptance and recovery

Check every requested field, destination, search and exception against both controls. Save a partial native result early. Keep any additional audit fields outside closed contracts. A verifier failure leaves the author's result intact. Inspect the named audit findings, correct the underlying artifacts, verify again and keep any unresolved limitations explicit.

Run the exported `replay_verify.py` with both input and output roots after the last edit. Keep a trusted copy of its digest separately. Replay checks sealed bytes and modes. Review scientific meaning, remaining access restrictions, completeness of prose-only requests and rendered pages manually. The file-level access filter and a limited check for literal protected identifiers in answers and reports cannot guarantee redaction of arbitrary free text or figures.

See the [evidence dictionary and limits](references/6dim_audit_and_version_rules.md) and the [manifest schema](templates/manifest_6dim_schema.json).
