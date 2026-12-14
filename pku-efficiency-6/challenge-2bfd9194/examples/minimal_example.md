# Local example · restore a revision and link its mirror

Run the entire block in one POSIX shell from this package root. It creates a new demo directory. All documents and outputs in this example are illustrative.

```sh
set -eu
d=$(mktemp -d)
mkdir "$d/input" "$d/work" "$d/output"
printf '%s\n' '{"case_id":7,"searches":{"S":"limit"},"output_contract":{"required":["case_id","status","records"]}}' > "$d/input/case.json"
printf '%s\n' 'Restore the active revision, keep history, replace the mirror with a pointer and report the current limit.' > "$d/input/task.md"
printf '%s\n' 'Version: v2' 'limit: 5 ms' > "$d/input/new.md"
printf '%s\n' 'Version: v1' 'limit: 7 ms' > "$d/input/old.md"
printf '%s\n' 'new.md supersedes old.md.' > "$d/input/admin.md"
cp "$d/input/new.md" "$d/input/mirror.md"
python3 -B scripts/inspect_library.py --input "$d/input" --work "$d/work" --output "$d/output"
cat "$d/work/library_brief.md"
cp templates/ops_plan_template.json "$d/work/plan.json"
python3 -B scripts/lib_ops.py apply-plan --input "$d/input" --work "$d/work" --output "$d/output" --plan "$d/work/plan.json"
python3 -B - "$d/output" <<'PY'
from pathlib import Path
import json, sys
out = Path(sys.argv[1])
ops = json.loads((out/"operations_log.json").read_text())
records = [{k:r[k] for k in ("src","dst","src_sha256")} for r in ops if r.get("dst")]
summary = "Current limit 5 ms (new.md L2), previously 7 ms (old.md L2). Local ruling in admin.md L1."
result = dict(case_id=7, status="completed", records=records, searches={"S":summary},
              sources=["new.md","old.md","admin.md","mirror.md"], uncertainty=[],
              change_records=["Restored active revision and retained history","Verified mirror pointer in links/mirror.json"])
(out/"result.json").write_text(json.dumps(result, indent=2))
(out/"handover_report.md").write_text(summary+"\n\nSee metadata_catalog.csv and operations_log.json.\n")
PY
python3 -B scripts/audit_output.py --input "$d/input" --work "$d/work" --output "$d/output"
python3 -B "$d/output/replay_verify.py" --input-dir "$d/input" --output-dir "$d/output"
```

Illustrative output includes four records, the restored `active/new.md`, the pointer `links/mirror.json`, and one entry in `search_results.json`. The pointer records both hashes and the output namespace. Altering its target after verification should make replay fail.
