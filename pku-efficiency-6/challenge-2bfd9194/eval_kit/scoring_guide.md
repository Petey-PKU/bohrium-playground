# Reusable 16-Rubric Self-Audit Checklist (`research-library-steward`)

1. **任务完成度 (15)**: All `case.json` + `task.md` requirements, `output_contract` fields, required files, searches, and recovery actions resolved with zero placeholders (`requirement_coverage.json` + Gate G7).
2. **结果正确性 (15)**: 4-entity identity accurate; partial-order admin directives respected without fake edges; actual document content prevails over wrong labels; alias-forwarding search hits canonical file.
3. **结果完整性 (5)**: Covers all 6 mandatory elements (magic-byte file types, provenance metadata, materialized hierarchy, SHA-256 + symbol-safe content aliases, partial-order version lineage, 4-tuple permissions & provenance).
4. **结果可核验性 (5)**: `replay_verify.py --output-dir . --input-dir /input` independently confirms file conservation, `SHA256SUMS.txt`, dual-hashed `.alias.json` pointers, and cross-artifact consistency.
5. **质量增益 / 效率增益 / 增益可验证性 (25)**: Computed dynamically via `eval_kit/evaluate.py` comparing naive filename/mtime baseline against real Skill output artifacts.
6. **新增能力 / 方法改进 / 创新证据 (15)**: Verified via `A01–A20` regressions proving real restore execution, exact custom paths, template-sharing independence, intent-aware search, disclosure isolation, and native contract conformance.
7. **可靠体验 (10)**: Fixed `/skills/weekly-skill/scripts/...` commands, incremental atomic checkpoints, global OCR budget, symlink confinement, non-widening permissions, 3-run deterministic reproducibility.
8. **生态贡献 (10)**: Self-contained pure-text package (`SKILL.md`, `README.md`, templates actively loaded at runtime, JSON schema, playbooks, minimal example, runnable `eval_kit/`).
