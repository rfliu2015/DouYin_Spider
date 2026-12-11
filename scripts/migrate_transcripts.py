# -*- coding: utf-8 -*-
"""把 datas/transcripts/ 里的 v1 命名文件迁移到 v2 规范，并补齐 index.jsonl。

v1：2026-12-07-天梯作手-12.7图文-7716484493666029155.md
v2：2026-12-07__天梯作手__复盘__12.7图文__7716484493666029155.md

为什么要迁移：v1 用 `-` 同时分隔日期/博主/标题/作品id，而博主名（中富金石-小鳄鱼爱复盘）
和标题本身都含 `-`，机器无法可靠切分；且同一天同一博主发多篇时只能靠作品 id 后缀区分，
无法判断哪篇是午评、哪篇是复盘。

类型判定不靠文件名猜——读正文前 15 行的标题（如「## 12.7日复盘·天梯作手（17:00）」），
比文件名可靠。

用法：
    python scripts/migrate_transcripts.py            # dry-run，只打印映射
    python scripts/migrate_transcripts.py --apply    # 实际改名 + 建索引
"""
import argparse
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from scripts.archive_transcript import (  # noqa: E402
    ARCHIVE_ROOT, INDEX_NAME, build_name, load_index, record_key, rel_path,
    safe_field, write_index,
)

# 已知博主，按长度降序匹配（「中富金石-小鳄鱼爱复盘」含连字符，必须优先于短名）
KNOWN_AUTHORS = [
    "中富金石-小鳄鱼爱复盘",
    "微笑老虎哥",
    "周期舵主y神",
    "止戈财经",
    "牛耳强趋",
    "天梯作手",
    "江澈",
    "挽留",
    "擒牛正哥",
]

# 正文标题里的关键词 → 类型
TYPE_HINTS = [
    ("龙虎榜", "龙虎榜"),
    ("午评", "午评"),
    ("复盘", "复盘"),
    ("前瞻", "复盘"),
    ("图文", "图文"),
]


def split_legacy(filename):
    """拆 v1 文件名 → (date, author, title, aweme_id)"""
    stem = filename[:-3] if filename.endswith(".md") else filename
    m = re.match(r"(\d{4}-\d{2}-\d{2})-(.+)$", stem)
    if not m:
        return None, None, None, None
    date, rest = m.group(1), m.group(2)

    author = None
    for a in sorted(KNOWN_AUTHORS, key=len, reverse=True):
        if rest.startswith(a + "-"):
            author = a
            rest = rest[len(a) + 1:]
            break
    if author is None:
        # 兜底：取第一个连字符前的内容
        if "-" in rest:
            author, rest = rest.split("-", 1)
        else:
            return date, None, None, None

    # 尾部作品 id（15 位以上纯数字）
    aweme_id = ""
    m2 = re.search(r"-(\d{15,})$", rest)
    if m2:
        aweme_id = m2.group(1)
        rest = rest[:m2.start()]

    return date, author, rest.strip(), aweme_id


def detect_type(path, fallback_title):
    """只认首行主标题，不要去扫正文。

    教训：先扫前 15 行会把「## 12.2日复盘…」误判成午评——因为正文第 3 行
    提到「我从 11.13 日午评就开始说了」。正文里出现的『午评』是引用，不是类型。
    """
    try:
        with open(path, encoding="utf-8") as f:
            first = f.readline().strip()
    except Exception:  # noqa: BLE001
        first = ""

    # 主标题形如 `## 12.7日复盘·天梯作手（17:00）` 或 `**12月2日前瞻**（…）`
    head = first.strip("#* 　\n")

    if "午评" in head:
        return "午评"
    if "龙虎榜" in head:
        return "龙虎榜"
    # 「口播文字稿」是视频转写，别被标题里的「梳理」骗成图文
    if any(k in head for k in ("口播", "文字稿")):
        return "视频复盘"
    if any(k in head for k in ("复盘", "前瞻", "展望")):
        return "复盘"
    if any(k in head for k in ("图文", "梳理", "方向")):
        return "图文"
    # 首行没有线索时再看文件名标题
    for kw, typ in TYPE_HINTS:
        if kw in (fallback_title or ""):
            return typ
    return "视频复盘"


def rebuild_index(root, index_path):
    """从目录里实际存在的 .md 重建索引（自愈用）。

    索引是派生数据，目录才是事实。任何「手删了文件 / 改名了没更新索引 /
    迁移中途中断」的情况，重跑这一步就恢复一致。
    """
    import shutil  # noqa: F401  (保持与本模块其它依赖一致的写法)

    old = load_index(index_path)
    by_path = {r.get("path"): r for r in old.values()}

    recs = {}
    for f in sorted(os.listdir(root)):
        if not f.endswith(".md"):
            continue
        full = os.path.join(root, f)
        stem = f[:-3]
        parts = stem.split("__")
        if len(parts) >= 3:
            date, author, typ = parts[0], parts[1], parts[2]
            mid = parts[3:-1] if len(parts) > 4 else (parts[3:4] if len(parts) > 3 else [])
            aweme_id = parts[-1] if len(parts) > 4 and parts[-1].isdigit() else ""
            title = "__".join(mid) if mid else typ
        else:
            d, a, t, aid = split_legacy(f)
            date, author, title, aweme_id = d or "", a or "未知博主", t or stem, aid or ""
            typ = detect_type(full, title)

        prev = by_path.get(rel_path(full, root)) or {}
        rec = {
            "date": date,
            "author": author,
            "type": typ,
            "title": title,
            "aweme_id": aweme_id,
            "url": prev.get("url") or (
                f"https://www.douyin.com/video/{aweme_id}" if aweme_id else ""),
            "path": rel_path(full, root),
            "bytes": os.path.getsize(full),
            "archived_at": prev.get("archived_at")
            or datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "legacy": True,
        }
        recs[record_key(rec)] = rec

    write_index(index_path, recs)
    return recs


def main(argv=None):
    ap = argparse.ArgumentParser(description="迁移 v1 归档到 v2 规范")
    ap.add_argument("--apply", action="store_true", help="实际改名（默认 dry-run）")
    ap.add_argument("--rebuild-index", action="store_true",
                    help="按目录实际文件重建 index.jsonl（自愈）")
    ap.add_argument("--root", default=ARCHIVE_ROOT)
    args = ap.parse_args(argv)

    root = args.root
    if not os.path.isdir(root):
        print(json.dumps({"ok": False, "error": f"目录不存在: {root}"}, ensure_ascii=False))
        return 2

    if args.rebuild_index:
        index_path = os.path.join(root, INDEX_NAME)
        recs = rebuild_index(root, index_path)
        print(json.dumps({"ok": True, "records": len(recs),
                          "index": index_path}, ensure_ascii=False))
        return 0

    files = sorted(f for f in os.listdir(root)
                   if f.endswith(".md") and "__" not in f)
    if not files:
        print(json.dumps({"ok": True, "migrated": 0, "msg": "没有待迁移的 v1 文件"},
                         ensure_ascii=False))
        return 0

    plan = []
    for f in files:
        src = os.path.join(root, f)
        date, author, title, aweme_id = split_legacy(f)
        if not date or not author:
            plan.append({"file": f, "skip": "文件名不符合 v1 规范"})
            continue
        typ = detect_type(src, title)
        new_name = build_name(date, author, typ, title, aweme_id)
        plan.append({
            "file": f,
            "date": date,
            "author": author,
            "type": typ,
            "title": title,
            "aweme_id": aweme_id,
            "new": new_name,
        })

    if not args.apply:
        print(json.dumps({"ok": True, "dry_run": True, "count": len(plan), "plan": plan},
                         ensure_ascii=False, indent=2))
        return 0

    index_path = os.path.join(root, INDEX_NAME)
    idx = load_index(index_path)
    done, skipped = [], []

    for p in plan:
        if p.get("skip"):
            skipped.append(p)
            continue
        src = os.path.join(root, p["file"])
        dst = os.path.join(root, p["new"])
        if os.path.exists(dst) and not os.path.samefile(src, dst):
            p["skip"] = "目标已存在"
            skipped.append(p)
            continue
        os.rename(src, dst)
        rec = {
            "date": p["date"],
            "author": p["author"],
            "type": p["type"],
            "title": p["title"],
            "aweme_id": p["aweme_id"],
            "url": (f"https://www.douyin.com/video/{p['aweme_id']}" if p["aweme_id"] else ""),
            "path": rel_path(dst, root),
            "bytes": os.path.getsize(dst),
            "archived_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "legacy": True,
        }
        idx[record_key(rec)] = rec
        done.append({"from": p["file"], "to": p["new"]})

    write_index(index_path, idx)
    print(json.dumps({
        "ok": True,
        "migrated": len(done),
        "skipped": skipped,
        "index_records": len(idx),
        "renames": done,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
