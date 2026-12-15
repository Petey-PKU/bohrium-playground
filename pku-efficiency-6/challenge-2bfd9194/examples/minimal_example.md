# 示例 · 恢复现行稿并保留历史

从本包根目录在同一 POSIX shell 中运行。所有资料与结果均为演示。

```sh
set -eu
d=$(mktemp -d)
mkdir "$d/input"
printf '%s\n' '{"case_id":7,"questions":{"Q1":"现行时长是多少？"}}' > "$d/input/case.json"
printf '%s\n' '将 `new.md` 恢复至 `active/new.md`。' '将 `old.md` 归档至 `history/`。' '为 `mirror.md` 创建别名指针 `links/mirror.json`。' > "$d/input/task.md"
printf '%s\n' '# 协议' '时长：5 ms' > "$d/input/new.md"
printf '%s\n' '# 协议' '时长：7 ms' > "$d/input/old.md"
printf '%s\n' 'new.md supersedes old.md.' > "$d/input/admin.md"
cp "$d/input/new.md" "$d/input/mirror.md"
python3 -B scripts/run.py --input "$d/input" --work "$d/work" --output "$d/output"
python3 -B scripts/run.py --input "$d/input" --work "$d/work" --output "$d/output" --patch '{"answers":{"Q1":{"answer":"现行时长为 5 ms。","evidence":["new.md[L2]","admin.md[L1]"]}}}'
python3 -B "$d/output/search_library.py" --query 'mirror.md 现行时长'
python3 -B "$d/output/replay_verify.py" --input-dir "$d/input"
cat "$d/output/handover_report.md"
```

示意结果包括 `active/new.md`、`history/old.md`、`links/mirror.json` 和管理公告的归档副本。交接报告显示旧稿 7 ms 和现行稿 5 ms 的来源。对应证据为 `old.md[L2]`、`new.md[L2]` 和 `admin.md[L1]`。指针文件与被指向的文件各有独立哈希。归档副本发生变动后，独立回放应失败。
