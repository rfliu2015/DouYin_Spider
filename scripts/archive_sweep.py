# -*- coding: utf-8 -*-
"""归档巡检：扫作品目录，把还没进 index.jsonl 的成稿补归档，并回填旧记录的作品 id。

为什么需要：归档目前靠各定时任务的 prompt 里「记得调用 archive_transcript」。
只要哪一轮 agent 漏跑、或推送失败后提前结束，那份稿子就永远不在归档里——
而它其实已经写在工作目录了。这个脚本把「记得归档」变成「事后必然补上」。

去重为什么要靠内容哈希：
    早期归档（v1 命名）没有记录 aweme_id，只靠 (date, author, aweme_id) 判重
    会把「已经归档过」的稿子判成新的，一跑 --apply 就整批重复入库。
    实测就撞上了：28 份「待补」里有 10 份其实是旧的、只是索引缺 id。
    所以这里先拿正文 md5 跟归档目录逐份比对，命中即视为同一份。

回填：
    md5 命中旧记录时，把作品 id / url / 类型补进那条记录，索引因此自愈。

扫描范围：
    datas/daily/**          （daily_pick / daily_pick_tt / daily_pick_lhl 的作品目录）
    datas/feed/media/**     （feed_crawler --one 的作品目录）

用法：
    python scripts/archive_sweep.py             # dry-run，只列出将补哪些
    python scripts/archive_sweep.py --apply     # 实际补归档
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from scripts.archive_transcript import (  # noqa: E402
    ARCHIVE_ROOT, INDEX_NAME, infer_type, load_index, meta_aweme_id, meta_date,
    read_info, record_key, rel_path, write_index,
)

DEFAULT_SRCS = ["复盘文字稿-修正版.md", "午评.md", "复盘.md", "表格.md", "图文.md"]
SCAN_ROOTS = [os.path.join("datas", "daily"), os.path.join("datas", "feed", "media")]


def md5_of(path):
    h = hashlib.md5()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:  # noqa: BLE001
        return ""


def archived_hashes(root):
    """归档目录里每个 .md 的 md5 → 文件相对路径。"""
    out = {}
    if not os.path.isdir(root):
        return out
    for f in os.listdir(root):
        if not f.endswith(".md"):
            continue
        p = os.path.join(root, f)
        out[md5_of(p)] = rel_path(p, root)
    return out


def find_work_dirs():
    found = []
    for rel in SCAN_ROOTS:
        base = os.path.join(ROOT, rel)
        if not os.path.isdir(base):
            continue
        for dirpath, _dirnames, filenames in os.walk(base):
            hits = [f for f in filenames if f in DEFAULT_SRCS]
            if hits:
                found.append((dirpath, hits))
    return found


def main(argv=None):
    ap = argparse.ArgumentParser(description="把漏归档的成稿补进 datas/transcripts/")
    ap.add_argument("--apply", action="store_true", help="实际归档（默认 dry-run）")
    args = ap.parse_args(argv)

    index_path = os.path.join(ARCHIVE_ROOT, INDEX_NAME)
    idx = load_index(index_path)
    hashes = archived_hashes(ARCHIVE_ROOT)

    # path → record 反查，用于回填
    by_path = {r.get("path"): r for r in idx.values()}

    todo, backfills = [], []
    for work_dir, hits in find_work_dirs():
        info, _ = read_info(work_dir)
        if info is None:
            continue

        src_name = hits[0]
        src = os.path.join(work_dir, src_name)
        h = md5_of(src)
        aweme_id = meta_aweme_id(info, work_dir)
        typ = infer_type(work_dir, src_name, os.path.isfile(os.path.join(work_dir, "video.mp4")))
        date = meta_date(info, work_dir)
        author = info.get("nickname") or info.get("author") or ""

        hit_path = hashes.get(h)
        if hit_path:
            # 内容已在归档里 → 要么跳过，要么回填 id
            rec = by_path.get(hit_path)
            if rec is not None and not rec.get("aweme_id") and aweme_id:
                rec["aweme_id"] = aweme_id
                rec["url"] = info.get("work_url") or info.get("url") or (
                    f"https://www.douyin.com/video/{aweme_id}")
                backfills.append({"path": hit_path, "aweme_id": aweme_id})
            continue

        todo.append({
            "work_dir": work_dir,
            "src": src_name,
            "type": typ,
            "author": author,
            "date": date,
            "aweme_id": aweme_id,
        })

    if not args.apply:
        print(json.dumps({
            "ok": True, "dry_run": True,
            "to_archive": len(todo), "to_backfill": len(backfills),
            "todo": todo, "backfills": backfills,
        }, ensure_ascii=False, indent=2))
        return 0

    done, failed = [], []
    for item in todo:
        cmd = [sys.executable, os.path.join(ROOT, "scripts", "archive_transcript.py"),
               item["work_dir"], "--src", item["src"], "--type", item["type"]]
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        try:
            res = json.loads(proc.stdout.strip().splitlines()[-1])
        except Exception:  # noqa: BLE001
            res = {"ok": False, "error": (proc.stderr or proc.stdout or "")[-300:]}
        if res.get("ok"):
            done.append(res["dest"])
        else:
            failed.append({"work_dir": item["work_dir"], "error": res.get("error")})

    # 回填要重新读一次索引：上面每次 archive 都会重写 index.jsonl
    if backfills:
        idx2 = load_index(index_path)
        by_path2 = {r.get("path"): r for r in idx2.values()}
        for bf in backfills:
            rec = by_path2.get(bf["path"])
            if rec is not None and not rec.get("aweme_id"):
                rec["aweme_id"] = bf["aweme_id"]
                if not rec.get("url"):
                    rec["url"] = f"https://www.douyin.com/video/{bf['aweme_id']}"
                # key 变了，重建
                idx2.pop(record_key({**rec, "aweme_id": ""}), None)
                idx2[record_key(rec)] = rec
        write_index(index_path, idx2)

    print(json.dumps({
        "ok": not failed,
        "archived": len(done),
        "backfilled": len(backfills),
        "failed": failed,
        "dests": done,
    }, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
