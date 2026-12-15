# 本地可复现示例

以下为合成示例，不是正式资料或评分结果。用 POSIX shell 从 Skill 根目录运行。目录顺序产生 D01、D02、D03 三个 ID。

```sh
T=$(mktemp -d)
mkdir "$T/input"
printf '%s\n' '{"case_id":"demo","questions":{"Q1":"Compare exposure in new.md and old.md."}}' > "$T/input/case.json"
printf '%s\n' 'Use the local ruling. Cite each limit.' > "$T/input/task.md"
printf '%s\n' 'new.md supersedes old.md as canonical.' > "$T/input/admin.md"
printf '%s\n' 'Version: v2' 'exposure: 5 ms' > "$T/input/new.md"
printf '%s\n' 'Version: v1' 'exposure: 8 ms' > "$T/input/old.md"
chmod 644 "$T"/input/*
python3 -B -S scripts/run.py --input "$T/input" --work "$T/work" --output "$T/output"
python3 -B -S scripts/run.py --input "$T/input" --work "$T/work" --output "$T/output" --patch '{"answers":{"Q1":{"claims":[["Current exposure is 5 ms","D02:L2"],["Old exposure was 8 ms","D03:L2"]]}}}'
python3 -B -S "$T/output/search_kb.py" search --query exposure
python3 -B -S "$T/output/replay_verify.py" --input-dir "$T/input"
cat "$T/output/qa_report.md"
```

示例输出节选

```text
Case demo status completed audit True replay True pending []
Current exposure is 5 ms / Old exposure was 8 ms
```

看报告中 new.md 与 old.md 的第 2 行、版本标记和 admin.md 的第 1 行。改变原件后旧回放应失败。请用新目录重新建立索引。
