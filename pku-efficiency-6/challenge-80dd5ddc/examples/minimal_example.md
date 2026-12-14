# Local example · closed answers with separate evidence

Run in one POSIX shell from the package root. All inputs and results are illustrative. The two string answers must stay inside the native closed object. Their citations and search scope go into a sidecar.

```sh
set -eu
d=$(mktemp -d)
mkdir "$d/input" "$d/work" "$d/output"
cat > "$d/input/case.json" <<'JSON'
{
  "case_id":7,
  "questions":{"Q1":"What is the current limit and how did it change?","Q2":"What humidity limit was approved?"},
  "output_contract":{
    "type":"object","required":["case_id","status","responses"],"additionalProperties":false,
    "properties":{"case_id":{"type":"integer"},"status":{"type":"string"},
      "responses":{"type":"object","required":["Q1","Q2"],"additionalProperties":{"type":"string"}}}
  }
}
JSON
printf '%s\n' 'Answer both questions and document your evidence separately.' > "$d/input/task.md"
printf '%s\n' 'Version: v2' 'limit: 5 ms' > "$d/input/new.md"
printf '%s\n' 'Version: v1' 'limit: 7 ms' > "$d/input/old.md"
printf '%s\n' 'new.md supersedes old.md.' > "$d/input/admin.md"
python3 -B scripts/index_corpus.py --input "$d/input" --work "$d/work" --output "$d/output"
cat "$d/work/corpus_brief.md"
python3 -B scripts/search_kb.py search --index "$d/output/kb_index.json" --query 'limit' --version canonical --log-dir "$d/output"
python3 -B scripts/search_kb.py cite --index "$d/output/kb_index.json" --chunk D02:L2 --log-dir "$d/output"
cp templates/citation_and_abstention_guide.json "$d/output/evidence_map.json"
cat > "$d/output/result.json" <<'JSON'
{"case_id":7,"status":"completed","responses":{"Q1":"The limit changed from 7 ms to 5 ms.","Q2":"No approved humidity limit was found in the three supplied files."}}
JSON
cat > "$d/output/qa_report.md" <<'REPORT'
Q1. The local ruling (admin.md L1) replaces old.md (7 ms at L2) with new.md (5 ms at L2).
Q2. None of those three files specifies humidity. Request an approved environmental specification.
All three sources indexed and searched. No source files changed. See evidence_map.json.
REPORT
python3 -B scripts/verify_qa.py --input "$d/input" --work "$d/work" --output "$d/output"
python3 -B "$d/output/replay_verify.py" --input-dir "$d/input" --output-dir "$d/output"
```

The illustrative result has two string answers, three checked quotes for Q1 and a documented absence for Q2. `D02:L2` belongs to this fixture only. In a different collection copy the chunk ID shown by search or read. A quote of `5 ms` attributed to `old.md` should fail verification.
