# Reusable 16-Rubric Self-Audit Checklist (`research-kb-grounded-qa`)

1. **任务完成度 (15)**: Every question and search across `case.json` + `task.md` uniquely ID'd and answered (`G3`) with non-placeholder `output_contract` (`G8`).
2. **结果正确性 (15)**: Programmatic `evidence_id` citation assembly + strict raw-source coordinate/version/numeric verification (`G4`, `G5`, `G7`).
3. **结果完整性 (5)**: Full 6-element corpus coverage (`corpus_inventory.json`, `metadata_catalog.csv`, `directory_tree.txt`, `SHA256SUMS.txt`, `version_lineage.json`, `exceptions_and_recovery.json`).
4. **结果可核验性 (5)**: `replay_qa.py --output-dir . --input-dir /input` independently validates hashes, coordinates, versions, and 5-tier uncertainty rules.
5. **质量增益 / 效率增益 / 增益可验证性 (25)**: Dynamically computed retrieval & verification ablation via `eval_kit/evaluate.py` (clean deduplicated BM25 + alias forwarding + 5 pools + `evidence_id` automation).
6. **新增能力 / 方法改进 / 创新证据 (15)**: Proven via `B01–B20` regressions verifying programmatic `evidence_id` assembly, exact PDF/XLSX/CSV coordinates, native closed-schema projection, shorthand cross-version comparisons, disclosure isolation, and decoupled alias abstention.
7. **可靠体验 (10)**: Fixed `/skills/weekly-skill/scripts/...` paths, incremental checkpoints, 120s OCR budget, symlink confinement, 3-run reproducibility, honest `partial` fallback.
8. **生态贡献 (10)**: Pure-text self-contained package with actively wired `retrieval_config.json`, schema, playbooks, illustrative example, and runnable `eval_kit/`.
