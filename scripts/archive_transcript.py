# -*- coding: utf-8 -*-
"""把作品目录里的成稿备份一份到 datas/transcripts/，命名为 日期-博主名-视频名.md

日期 = 视频的发表日期（info.json 的 create_time，本地时区）
博主 = info.json 的 nickname
视频名 = title 去掉尾部话题标签

用法：
    python scripts/archive_transcript.py <作品目录>
    python scripts/archive_transcript.py <作品目录> --src 复盘文字稿-修正版.md
"""
import argparse
import json
import os
import re
import shutil
import sys
import time

ARCHIVE_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datas", "transcripts"
)

_BAD = re.compile(r'[\\/:*?"<>|\r\n\t]')


def safe(s, fallback="未命名"):
    s = _BAD.sub("_", (s or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:80] or fallback


def clean_title(title):
    """去掉尾部 #话题，保留正文标题。"""
    t = (title or "").strip()
    t = re.sub(r"(\s*#[^\s#]+)+\s*$", "", t).strip()
    return t or (title or "").strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description="备份成稿到 datas/transcripts/")
    ap.add_argument("work_dir", help="作品目录（含 info.json 或 meta.json）")
    ap.add_argument("--src", default="复盘文字稿-修正版.md", help="成稿文件名")
    ap.add_argument("--root", default=ARCHIVE_ROOT, help="备份根目录")
    args = ap.parse_args(argv)

    work_dir = os.path.abspath(args.work_dir)
    src = os.path.join(work_dir, args.src)

    # 两种作品目录并存：feed_crawler 写 info.json，daily_pick_* 写 meta.json。
    # 字段名也不同（create_time/nickname/title vs created_at/author/desc），这里统一兼容。
    info_path = None
    for name in ("info.json", "meta.json"):
        p = os.path.join(work_dir, name)
        if os.path.isfile(p):
            info_path = p
            break

    if info_path is None:
        print(json.dumps({"ok": False, "error": f"缺 info.json / meta.json: {work_dir}"},
                         ensure_ascii=False))
        return 2
    if not os.path.isfile(src):
        print(json.dumps({"ok": False, "error": f"缺成稿: {src}"}, ensure_ascii=False))
        return 2

    with open(info_path, encoding="utf-8") as f:
        info = json.load(f)

    ct = info.get("create_time") or 0
    if ct:
        date = time.strftime("%Y-%m-%d", time.localtime(ct))
    elif info.get("created_at"):
        # meta.json 的 created_at 已经是 "YYYY-MM-DD HH:MM" 本地时间串
        m = re.match(r"(\d{4}-\d{2}-\d{2})", str(info["created_at"]))
        date = m.group(1) if m else time.strftime("%Y-%m-%d")
    else:  # 兜底：用目录名的前 10 位或当天
        m = re.match(r"(\d{4}-\d{2}-\d{2})", os.path.basename(work_dir))
        date = m.group(1) if m else time.strftime("%Y-%m-%d")

    author = safe(info.get("nickname") or info.get("author") or "未知博主")
    title = safe(clean_title(info.get("title") or info.get("desc") or "未命名"))

    os.makedirs(args.root, exist_ok=True)
    dest = os.path.join(args.root, f"{date}-{author}-{title}.md")

    # 同一博主一天可能发多篇，而 daily_pick_tt 生成的兜底标题（如「12.1图文」）
    # 会让文件名完全相同 —— 直接覆盖会把当天更早的稿子冲掉。这里同名时
    # 用作品 id 做后缀区分；只有内容完全一致才视为同一份、不重复写。
    if os.path.exists(dest):
        same = False
        try:
            with open(dest, "rb") as a, open(src, "rb") as b:
                same = a.read() == b.read()
        except Exception:  # noqa: BLE001
            same = False
        if not same:
            aweme_id = str(info.get("aweme_id") or "").strip()
            if not aweme_id:
                m = re.search(r"_(\d{15,})$", os.path.basename(work_dir))
                aweme_id = m.group(1) if m else time.strftime("%H%M%S")
            dest = os.path.join(args.root, f"{date}-{author}-{title}-{aweme_id}.md")

    shutil.copyfile(src, dest)

    print(json.dumps({
        "ok": True,
        "date": date,
        "author": author,
        "title": title,
        "dest": dest,
        "bytes": os.path.getsize(dest),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
