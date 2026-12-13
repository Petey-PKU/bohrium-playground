# Research Methods & Statistical Auditor (`methods-stats-auditor`)

A deterministic-first, evidence-anchored Agent Skill for **Research Methods & Statistical Peer Review** (`challenge-9e7302fd`).

## Architecture Overview

1. **Stage 1 (`scripts/stats_audit_engine.py`)**: Read-only manuscript & table ingestion (PDF/MD/TXT/JSON/CSV/TSV/OOXML), section segmentation, pure-Python analytical `statcheck` (`t`, `F`, `χ²`, `z`, `r`) with half-ULP rounding envelopes, CI bracketing/symmetry/p-alignment verification, exact `Decimal` `k/N` percentage and table Total conservation checks, cross-section `N` tracking, five-facet reporting signal scan, early honest `result.json`, and `/app/work/review_dossier.md`.
2. **Stage 2 (`scripts/stat_verify_cli.py`)**: Agent conducts deep full-text methodological review across all 5 core facets + 6 review dimensions, using `stat_verify_cli.py` for on-demand `statcheck`, `ci`, `pct`, `grim`, `adjust` (Bonferroni/BH FDR), and `power-n` checks, then writes `/app/work/review_overrides.json`.
3. **Stage 3 (`scripts/finalize_and_verify.py`, `scripts/replay_stats_audit.py`)**: Generates `result.json`, `review_checklist.json/.csv`, `statistical_verification_ledger.json`, `review_report.md`, `audit_log.jsonl`, `SHA256SUMS.txt`, `verification_report.json`, and copies standalone `replay_stats_audit.py` into `/app/output/`, enforcing 8 mandatory gates (`G1`–`G8`).

## Dependencies & Limits

- Python 3.9+ standard library only (zero external hard dependencies; optional `fitz`/`pypdf`/`pdftotext` auto-detected for PDFs).
- Scope boundary: Evaluates methods, variables, statistics, sample size/power, and results reporting strictly against supplied materials; does not perform literature search, language editing, or editorial accept/reject decisions.
