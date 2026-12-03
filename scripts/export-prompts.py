#!/usr/bin/env python
# coding=utf-8
"""把 DSH 定时任务的 prompt 导出成本仓库里的 Markdown 文件。

为什么需要：prompt 只存在 ~/.dsh/storages/schedule.json，不在 git 里，
删任务就没了，也没法 code review 和 diff。这里把它dump 到 docs/prompts/，
让改动可见、可回溯。

用法：
    python scripts/export-prompts.py            # 导出全部带 prompt 的任务
    python scripts/export-prompts.py --check    # 只比对，不写文件；有漂移则退出码 1

约定：
    - 每个任务一个文件，文件名取「时间-角色」（如 12-10-主抓.md）
    - 文件头是 YAML 风格的元数据，`---` 之后是 prompt 正文（原样，不加代码围栏，
      因为 prompt 自身含 ``` 块，再包一层会破坏结构）
    - 文件名一旦定下就不要再改，否则 git 历史断掉
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "docs", "prompts")
SCHEDULE_PATH = os.path.expanduser("~/.dsh/storages/schedule.json")

# 任务 ID → 文件名。新增任务要在这里加一行，否则会落到 fallback 命名。
NAME_MAP = {
    "schedule-94130e96-cea0-4ac2-b794-514e8b3ea770": "12-10-主抓.md",
    "schedule-644cd233-77c3-44cc-aa6b-b27fd3d5c029": "12-45-补抓.md",
}


def log(msg):
    print(msg, flush=True)


def find_tasks(node):
    """递归找出所有带 prompt 的任务对象。"""
    found = []
    if isinstance(node, dict):
        if "prompt" in node and "id" in node and isinstance(node["prompt"], str):
            found.append(node)
        for value in node.values():
            found.extend(find_tasks(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(find_tasks(item))
    return found


def filename_for(task):
    task_id = task.get("id", "")
    if task_id in NAME_MAP:
        return NAME_MAP[task_id]
    # 兜底：用时间 + 净化后的标题，保证可读又不撞名
    rrule = task.get("rrule", "")
    m = re.search(r"T(\d{2})(\d{2})\d{2}", rrule)
    stamp = f"{m.group(1)}-{m.group(2)}" if m else task_id[-8:]
    title = re.sub(r'[\\/:*?"<>|\s]+', "-", task.get("title", "task")).strip("-")
    return f"{stamp}-{title}.md"


def render(task):
    task_id = task.get("id", "")
    title = task.get("title", "")
    rrule = task.get("rrule", "")
    scheduled = task.get("scheduledAtLocal") or task.get("scheduledAt") or ""
    status = task.get("status", "")
    updated = task.get("updatedAt") or ""
    prompt = task.get("prompt", "")

    header = [
        "<!--",
        "由 scripts/export-prompts.py 自动生成，不要手改本文件的正文。",
        "改 prompt 请用 schedule_edit，然后重跑脚本覆盖；手改会被下次导出冲掉。",
        "-->",
        "",
        f"# {title}",
        "",
        "| 字段 | 值 |",
        "|---|---|",
        f"| 任务 ID | `{task_id}` |",
        f"| 状态 | {status} |",
        f"| 下次触发 | {scheduled} |",
        f"| 最后更新 | {updated or '—'} |",
        f"| prompt 字数 | {len(prompt)} |",
        "",
        "**rrule**",
        "",
        "```",
        rrule,
        "```",
        "",
        "---",
        "",
        "## prompt 原文",
        "",
        "",
    ]
    return "\n".join(header) + prompt + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="导出 DSH 定时任务 prompt 到 docs/prompts/")
    ap.add_argument("--check", action="store_true",
                    help="只比对不写；与实际不一致时退出码 1（可用于 CI）")
    args = ap.parse_args(argv)

    if not os.path.exists(SCHEDULE_PATH):
        log(json.dumps({"ok": False, "error": f"找不到 {SCHEDULE_PATH}"}, ensure_ascii=False))
        return 2

    with open(SCHEDULE_PATH, encoding="utf-8") as f:
        data = json.load(f)

    tasks = find_tasks(data)
    if not tasks:
        log(json.dumps({"ok": False, "error": "schedule.json 里没有带 prompt 的任务"},
                       ensure_ascii=False))
        return 2

    os.makedirs(OUT_DIR, exist_ok=True)
    written, unchanged, drifted = [], [], []

    for task in tasks:
        name = filename_for(task)
        path = os.path.join(OUT_DIR, name)
        content = render(task)
        current = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                current = f.read()
        if current == content:
            unchanged.append(name)
            continue
        drifted.append(name)
        if not args.check:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(content)
            written.append(name)

    # 提示：仓库里有、但 schedule.json 里已经没有的任务文件（可能是任务被删了）
    known = {filename_for(t) for t in tasks}
    orphans = []
    if os.path.isdir(OUT_DIR):
        for entry in sorted(os.listdir(OUT_DIR)):
            if entry.endswith(".md") and entry not in known:
                orphans.append(entry)

    summary = {
        "ok": not (args.check and drifted),
        "out_dir": OUT_DIR,
        "tasks": len(tasks),
        "written": written,
        "unchanged": unchanged,
        "drifted": drifted,
        "orphans": orphans,
    }
    log(json.dumps(summary, ensure_ascii=False))
    if args.check and drifted:
        log("有漂移：文件与 schedule.json 不一致，重跑不带 --check 即可覆盖。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
