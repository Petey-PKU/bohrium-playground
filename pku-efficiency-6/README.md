# Research Library Skills · PKU Academic Efficiency 6 · v6.0

Both skills take a read-only directory containing `case.json`, `task.md` and the actual research materials. The first run inventories the collection and performs authorized operations. Review the evidence and any outstanding questions before handing over the results. Use the same work and output directories to apply a JSON patch.

| Skill | What it delivers | Start here |
|---|---|---|
| [Research Library Steward](./challenge-2bfd9194/SKILL.md) | Verified copies, recovery records, version relationships, a searchable catalog and a handover report | [Example](./challenge-2bfd9194/examples/minimal_example.md) · [Usage](./challenge-2bfd9194/README.md) |
| [Research KB Grounded QA](./challenge-80dd5ddc/SKILL.md) | Answers with source coordinates, version evidence, explicit gaps and an offline search index | [Example](./challenge-80dd5ddc/examples/minimal_example.md) · [Usage](./challenge-80dd5ddc/README.md) |

## Offline checks

Run these commands from this directory on a POSIX system with Python 3.9 or later. The tests create synthetic inputs in temporary directories.

```sh
python3 -B -S challenge-2bfd9194/eval_kit/evaluate.py
python3 -B -S challenge-80dd5ddc/eval_kit/evaluate.py
```

Keep the work directory private. Search indexes may contain authorized excerpts. Share them only with recipients who have the corresponding access rights. Some scanned documents require external OCR tools. Verify the interpretation of conflicting records, calculations and citations before use.

[MIT License](../LICENSE)
