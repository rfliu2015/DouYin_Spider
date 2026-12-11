# -*- coding: utf-8 -*-
"""把作品目录里的成稿归档到 datas/transcripts/，并维护机器可读索引。

命名规范（v2）：
    YYYY-MM-DD__博主__类型__标题__作品id.md
    - 用 `__`（双下划线）分隔字段，标题里带 `-` 也不会混淆
    - 作品 id 缺失时省略该段
    - 例：2026-12-07__天梯作手__午评__12.7图文__7716396368813960163.md

类型（--type，不传则按规则推断）：
    视频复盘 | 午评 | 复盘 | 图文 | 龙虎榜
    推断顺序：work_dir 在 datas/daily/lhl/ → 龙虎榜
             成稿名含「午评」 → 午评
             作品目录有 video.mp4 → 视频复盘
             其余 → 图文

索引：
    datas/transcripts/index.jsonl，每行一条 JSON：
    {date, author, type, title, aweme_id, url, path, bytes, archived_at, legacy}
    同一 (date, author, aweme_id) 视为同一份作品，重复归档只更新不追加。
    成稿 .md 本身保持纯净，不写 front matter——元数据全在索引里，
    这样 Telegram/微信投递和人工阅读都不会被 YAML 头污染。

用法：
    python scripts/archive_transcript.py <作品目录>
    python scripts/archive_transcript.py <作品目录> --type 午评
    python scripts/archive_transcript.py <作品目录> --src 复盘.md --type 复盘
    python scripts/archive_transcript.py <作品目录> --legacy      # 退回 v1 命名
"""
import argparse
import datetime
import json
import os
import re
import shutil
import sys
import time

ARCHIVE_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datas", "transcripts"
)
INDEX_NAME = "index.jsonl"

_BAD = re.compile(r'[\\/:*?"<>|\r\n\t]')

VALID_TYPES = ("视频复盘", "午评", "复盘", "图文", "龙虎榜")


def safe(s, fallback="未命名"):
    s = _BAD.sub("_", (s or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    s = s.replace("__", "_")          # 避免和字段分隔符冲突
    return s[:80] or fallback


def safe_field(s, fallback="未命名", limit=40):
    """字段值：不允许出现 __ 分隔符，截断更短。"""
    s = _BAD.sub("_", (s or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" ._")
    s = re.sub(r"_+", "_", s)
    return s[:limit] or fallback


def clean_title(title):
    """去掉尾部 #话题，保留正文标题。"""
    t = (title or "").strip()
    t = re.sub(r"(\s*#[^\s#]+)+\s*$", "", t).strip()
    return t or (title or "").strip()


def infer_type(work_dir, src_name, has_video):
    """推断稿件类型。

    先看成稿文件名（午评.md / 复盘.md / 表格.md 是脚本约定的固定名，最可靠），
    再看目录归属，最后才看有没有 video.mp4。
    """
    base = (src_name or "").replace(".md", "")
    wd = work_dir.replace("\\", "/").lower()

    if base == "表格" or "/daily/lhl/" in wd or "/lhl/" in wd:
        return "龙虎榜"
    if "午评" in base:
        return "午评"
    # 「复盘文字稿-修正版」是视频转写的默认文件名：有视频就是视频复盘，
    # 不能因为名字里带「复盘」就把视频稿归成图文复盘。
    if base == "复盘文字稿-修正版":
        return "视频复盘" if has_video else "复盘"
    if "复盘" in base:
        return "复盘"
    if "图文" in base:
        return "图文"
    if has_video:
        return "视频复盘"
    return "图文"


def read_info(work_dir):
    """兼容 feed_crawler 的 info.json 与 daily_pick_* 的 meta.json。"""
    for name in ("info.json", "meta.json"):
        p = os.path.join(work_dir, name)
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f), p
    return None, None


def meta_date(info, work_dir):
    ct = info.get("create_time") or 0
    if ct:
        return time.strftime("%Y-%m-%d", time.localtime(ct))
    ca = info.get("created_at")
    if ca:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", str(ca))
        if m:
            return m.group(1)
    m = re.match(r"(\d{4}-\d{2}-\d{2})", os.path.basename(work_dir))
    return m.group(1) if m else time.strftime("%Y-%m-%d")


def meta_aweme_id(info, work_dir):
    aid = str(info.get("aweme_id") or "").strip()
    if aid:
        return aid
    m = re.search(r"_(\d{15,})$", os.path.basename(work_dir))
    return m.group(1) if m else ""


def build_name(date, author, typ, title, aweme_id):
    parts = [date, safe_field(author), safe_field(typ, limit=12), safe_field(title)]
    if aweme_id:
        parts.append(str(aweme_id))
    return "__".join(parts) + ".md"


def load_index(index_path):
    """读索引，按 key 建 map。文件不存在或损坏时返回空 map。"""
    idx = {}
    if not os.path.isfile(index_path):
        return idx
    with open(index_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            k = record_key(rec)
            if k:
                idx[k] = rec
    return idx


def record_key(rec):
    return "|".join([
        str(rec.get("date") or ""),
        str(rec.get("author") or ""),
        str(rec.get("aweme_id") or rec.get("path") or ""),
    ])


def write_index(index_path, idx):
    """整体重写（含排序），先写临时文件再原子替换。"""
    recs = sorted(idx.values(), key=lambda r: (r.get("date") or "", r.get("author") or ""))
    tmp = index_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for rec in recs:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp, index_path)


def rel_path(path, root):
    try:
        return os.path.relpath(path, os.path.dirname(root)).replace("\\", "/")
    except Exception:  # noqa: BLE001
        return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="归档成稿到 datas/transcripts/ 并更新索引")
    ap.add_argument("work_dir", help="作品目录（含 info.json 或 meta.json）")
    ap.add_argument("--src", default="复盘文字稿-修正版.md",
                    help="成稿文件名（默认 复盘文字稿-修正版.md）")
    ap.add_argument("--type", default=None, choices=VALID_TYPES + (None,),
                    help="稿件类型；不传则按目录/成稿名推断")
    ap.add_argument("--root", default=ARCHIVE_ROOT, help="归档根目录")
    ap.add_argument("--legacy", action="store_true",
                    help="用 v1 命名 日期-博主-标题.md（不推荐，仅兼容旧脚本）")
    ap.add_argument("--no-index", action="store_true", help="不更新 index.jsonl")
    args = ap.parse_args(argv)

    work_dir = os.path.abspath(args.work_dir)
    src = os.path.join(work_dir, args.src)

    info, info_path = read_info(work_dir)
    if info is None:
        print(json.dumps({"ok": False, "error": f"缺 info.json / meta.json: {work_dir}"},
                         ensure_ascii=False))
        return 2
    if not os.path.isfile(src):
        print(json.dumps({"ok": False, "error": f"缺成稿: {src}"}, ensure_ascii=False))
        return 2

    date = meta_date(info, work_dir)
    author = safe(info.get("nickname") or info.get("author") or "未知博主")
    title = safe(clean_title(info.get("title") or info.get("desc") or "未命名"))
    aweme_id = meta_aweme_id(info, work_dir)
    has_video = os.path.isfile(os.path.join(work_dir, "video.mp4"))
    typ = args.type or infer_type(work_dir, args.src, has_video)

    os.makedirs(args.root, exist_ok=True)

    if args.legacy:
        name = f"{date}-{author}-{title}.md"
    else:
        name = build_name(date, author, typ, title, aweme_id)

    dest = os.path.join(args.root, name)

    # 同名不同内容：先认成为不同作品，用作品 id 再区分一次；
    # 仍冲突（无 id 且内容不同）就加时间戳，绝不覆盖已有归档。
    if os.path.exists(dest):
        same = False
        try:
            with open(dest, "rb") as a, open(src, "rb") as b:
                same = a.read() == b.read()
        except Exception:  # noqa: BLE001
            same = False
        if not same:
            stamp = aweme_id or time.strftime("%H%M%S")
            if args.legacy:
                dest = os.path.join(args.root, f"{date}-{author}-{title}-{stamp}.md")
            else:
                dest = os.path.join(
                    args.root, build_name(date, author, typ, title, f"{stamp}-{int(time.time())}"))

    shutil.copyfile(src, dest)

    if not args.no_index:
        index_path = os.path.join(args.root, INDEX_NAME)
        idx = load_index(index_path)
        rec = {
            "date": date,
            "author": author,
            "type": typ,
            "title": title,
            "aweme_id": aweme_id,
            "url": info.get("work_url") or info.get("url") or (
                f"https://www.douyin.com/video/{aweme_id}" if aweme_id else ""),
            "path": rel_path(dest, args.root),
            "bytes": os.path.getsize(dest),
            "archived_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "legacy": bool(args.legacy),
        }
        idx[record_key(rec)] = rec
        write_index(index_path, idx)

    print(json.dumps({
        "ok": True,
        "date": date,
        "author": author,
        "type": typ,
        "title": title,
        "aweme_id": aweme_id,
        "dest": dest,
        "bytes": os.path.getsize(dest),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
