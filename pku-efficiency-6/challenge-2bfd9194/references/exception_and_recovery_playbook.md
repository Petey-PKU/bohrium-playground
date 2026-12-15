# Operation recipes · v6.0

Use the [sample plan](../templates/ops_plan_template.json) or edit a copy of `plan_draft.json`. Each row below is a JSON object in `operations`. All paths are relative, with `src` under input and `dst` under output. Specify exact file destinations without a trailing slash. Never target generated ledgers, the native result or an input path through a link.

| Operation | Additional fields and consequences |
|---|---|
| `copy`, `ingest`, `restore` | `src,dst`. Use `restore` for a requested recovery. Matching bytes and modes can be reused. Set `on_collision` to `error` for an exact mandatory destination. The default disambiguates with a digest suffix. Read back the actual path. |
| `alias` | `src,dst,canonical`. Byte-identical sources only. Use the copied output destination, or `input:dir/file.md` to name an input explicitly. The pointer is JSON at the specified path. |
| `redirect` | As for alias plus `reason,evidence`. A different source needs a directional independent ruling such as `admin.md[L3]`. Preserve the original in a separate copy. |
| `skip` | `src,reason,recovery`. Document denied or unresolved entries. Request only the missing access from an authorized owner. |
| `quarantine` | `src,dst,reason,recovery`. Only for readable and authorized bytes. Restrict access and request a verified replacement. |
| `extract_archive` | `src,dst`. Use a new directory. ZIP and TAR-family entries are checked before publication, then reconciled by name and digest. Limits include 5,000 entries and 200 MiB expanded. Never unpack flagged archives. |
| `bundle_archive` | `src_dir,dst`. Build a reproducible `.tar.gz` of an authorized output directory, with a `.sha256` sidecar outside it. Keep restricted and quarantined content separate. |
| `write_text` | `dst,content`. Write a new supporting artifact. |
| `render_preview` | `file,out_dir` with an authored output-relative file and preview directory. Example CLI below. |

Optional `metadata_overrides` maps input paths to fields. A field can be `null` to clear a catalog value or `{"value":"B7","source_file":"log.md","source_locator":"L3"}`. Cite the exact unit naming the target and value. `version_decisions` uses the array shape in the [authority guide](6dim_audit_and_version_rules.md). The plan records reviewed lineage and comparisons. A shared role override belongs in the work file before inspection.

```sh
python3 -B /skills/weekly-skill/scripts/lib_ops.py search --input /input --work /app/work --output /app/output --query "current protocol"
python3 -B /skills/weekly-skill/scripts/lib_ops.py diff --input /input --work /app/work --a old.md --b new.md
python3 -B /skills/weekly-skill/scripts/lib_ops.py render-preview --input /input --work /app/work --output /app/output --file report.docx --out-dir previews
```

A plan is a sequence of individually published operations. On interruption, preserve existing results, check free space and the last logged destination, and retry missing items with unchanged inputs. Verify the resulting catalog and all requested targets. Do not edit logs to force success. A collision, unresolved operation or missing preview must remain visible. Submit only authorized material to the intended audience.
