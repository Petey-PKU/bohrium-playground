# Evidence and repair reference · v6.0

## Retrieval

Run `python3 -B /skills/weekly-skill/scripts/search_kb.py` with a subcommand below. Index lookups require `--index /app/output/kb_index.json`. Append `--log-dir /app/output` for additional receipts before final verification. After sealing, omit logging for read-only use.

| Command | Parameters |
|---|---|
| `search` | `--query "terms"`, optional `--top-k 4 --ext .csv --path dir/ --exclude dir/file.csv --version all`. Version choices are `all`, `canonical` or `historical`. `--no-collapse-dups` shows mirrors. |
| `batch-search` | `--queries-json /input/case.json` or a JSON array of strings or objects with `id` and `query`. Same filters as search. |
| `read` | `--doc PATH --start 1 --end 3 --offset 0 --chars 800`. Exact source or repaired path, one-based inclusive unit indices, zero-based text offset per unit. For an exact source coordinate use `--locator L9` in place of `--start` and `--end`. Blank lines may have no indexed unit. A repaired path is checked on disk before lookup. |
| `cite` | `--chunk ID` from a hit, optional `--cell C17`, `--start 0 --end 10` (zero-based, exclusive end), `--role historical_comparison`. The emitted JSON contains the source digest. |
| `cite-batch` | `--selections - < /app/work/selected.json` or pass inline JSON. Map question IDs to lists of chunk IDs or objects with `chunk` and optional `cell`, `start`, `end`, `role`. Omit unsupported questions. One invalid selection rejects the batch. |
| `diff` | `--input /input --work /app/work --a old.md --b new.md`. Uses source-relative paths, no index flag. |

Search combines compound terms and components, CJK bigrams, literal matching and BM25. A batch shares term counts. Metadata filters, role weighting and duplicate collapse affect order. Verify original context. A hit on a header alone cannot establish the value in a data row. Use variants, identifiers, translated terms, units and comparisons when needed. Automatic searches record query hashes, filters and hit IDs. Retrieve the original wording from the workorder.

## Citable units

Use the emitted locator exactly. Examples include `L2-L4` for a quoted multiline CSV record (preserve quotes and newlines), `P2:Para1`, `Slide:2 Para:3`, `Slide:2 Note:1`, `Para:4`, `Table:1 Row:2` with `cell` set to `cell 2 paragraph 1`, and `Sheet:Lab, 1 Row:17` with `cell` set to `C17`. PDF paragraph numbers refer to extracted text on that physical page. A table separator, formula annotation, coordinate prefix or excerpt mark may be synthetic. Use a separate quote for each cell or paragraph and cite the header for units.

Structured `answers`, `responses` or `qa_items` can be keyed objects or arrays with `question_id`. Attach `citations` to each answer or each element of `claims`, e.g. `{"claim":"The value is 5 ms.","citations":[{"file_path":"new.md","locator":"L2","verbatim_quote":"limit: 5 ms"}]}`. Mark a competing version ruling with `citation_role=conflict_evidence`. For a closed or custom schema, adapt [the sidecar](../templates/citation_and_abstention_guide.json) with one binding per question. Use JSON pointers such as `/answers/0`. Escape `~` as `~0` and `/` as `~1` in keys.

Give the strongest bounded answer. For conflicting measurements describe the contexts and cite both. For a missing subclaim name the gap and searched files. For absence distinguish a searched readable scope from missing, access-blocked and partially extracted material. Keep `blocked_files` separate from `searched_scope`. An unrelated blocked file need not invalidate a supported answer. Read the ledger's `char_span` within the named unit or cell. It proves a literal match. Assess relevance, polarity and any calculations yourself.

## Repair and delivery

```sh
python3 -B /skills/weekly-skill/scripts/search_kb.py op-copy --input /input --work /app/work --output /app/output --src new.md --dst restored/new.md
python3 -B /skills/weekly-skill/scripts/search_kb.py op-alias --input /input --work /app/work --output /app/output --src mirror.md --dst links/mirror.json --namespace output --canonical restored/new.md
python3 -B /skills/weekly-skill/scripts/search_kb.py read --index /app/output/kb_index.json --doc links/mirror.json --start 1 --end 2
python3 -B /skills/weekly-skill/scripts/search_kb.py render-preview --output /app/output --file report.docx --out-dir previews
```

Run only requested operations. Alias defaults to the input namespace. A nonidentical redirect requires a supported supersession edge to a canonical target. Repair receipts update the index and manifest. Collision or authorization failures require explicit resolution. Do not hide failed attempts. Keep `operations_log.json` intact, resolve the underlying cause, verify the actual repaired path, then repeat the audit. Preserve any requested alternate index or log filename separately. See [limits and access rules](6dim_audit_and_version_rules.md).
