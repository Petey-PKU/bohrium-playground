# Self-Contained Synthetic Evaluation Kit (`eval_kit/`) — Challenge 2

> **Notice**: All fixtures in `eval_kit/` are synthetic local verification cases used to validate QA invariants, all 5 support statuses, 10 negative controls (`B01–B10`), and programmatically computed retrieval/verification ablation metrics. They do NOT contain hidden official test cases or prepared formal answers.

## Included Files
- `build_fixture.py` — Generates temporary multi-version synthetic research KB (multi-page PDF, XLSX with blank row gap jumping to row 20, misleading `FINAL_v3` + newer mtime trap, CSV alias table, partial-order fork conflict memos, `chmod 000` restricted file, colliding `Q1` across `questions` + `searches`, Chinese cross-lingual alias query).
- `expected_invariants.json` — Pass criteria for `B01–B10` negative controls and all 5 support statuses.
- `evaluate.py` — Runs full Stage 1 -> `evidence_id` Stage 3 -> independent `replay_qa.py`, executes ALL 10 negative controls (`B01–B10`), verifies 3-run deterministic reproducibility, and computes real retrieval/citation/version/abstention ablation metrics directly from output artifacts.
- `scoring_guide.md` — Reusable 16-rubric QA audit checklist.

## Run
```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py
```
