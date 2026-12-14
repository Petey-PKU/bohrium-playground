# Self-Contained Offline Evaluation Kit (`eval_kit/`, v3.0)

> **Notice**: All fixtures in `eval_kit/` are synthetic local verification cases used to validate QA invariants, all 5 support statuses, 20 regressions & negative controls (`B01–B20`), and programmatically computed retrieval/verification ablation metrics. They do NOT contain hidden official test cases or prepared formal answers.

## Contents
- `build_fixture.py` — Pure-text generator creating a multi-version, multi-format synthetic knowledge base (Markdown, real multi-page PDF, sparse XLSX with `<row r="20">`, fork-conflict memos, `chmod 000` restricted file, bilingual alias table).
- `expected_invariants.json` — Pass criteria for `B01–B20` regressions and all 5 support statuses.
- `scoring_guide.md` — Mapping of verification checks to the competition evaluation dimensions.
- `evaluate.py` — Runs the 2-command `kb_index_and_retrieve.py` -> `verify_and_finalize_qa.py` -> independent `replay_qa.py` pipeline, executes all 20 regressions (`B01–B20`), verifies 3-run clean-directory determinism, and computes metrics dynamically from output artifacts.

## Run Locally
```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py
```
