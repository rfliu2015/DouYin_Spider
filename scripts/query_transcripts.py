# -*- coding: utf-8 -*-
"""按日期 / 博主 / 类型检索已归档的稿件，供「多博主观点整合」使用。

索引来源：datas/transcripts/index.jsonl
索引缺失或与实际不符时，先跑：
    python scripts/migrate_transcripts.py --rebuild-index

用法：
    # 某一天所有博主的稿子（整合观点最常用）
    python scripts/query_transcripts.py --date 2026-12-07

    # 某一天，只要视频复盘
    python scripts/query_transcripts.py --date 2026-12-07 --type 视频复盘

    # 某博主最近 7 天的稿子
    python scripts/query_transcripts.py --author 天梯作手 --since 2026-12-01

    # 连正文一起输出（整合时直接喂给模型）
    python scripts/query_transcripts.py --date 2026-12-07 --with-body

    # 按标题/正文关键词搜
    python scripts/query_transcripts.py --keyword 昇腾 --with-body

输出：stdout 最后一行是 JSON 汇总；加了 --with-body 时正文在 JSON 的
`documents[].body` 里，不打印到 stderr。
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCHIVE_ROOT = os.path.join(ROOT, "datas", "transcripts")
INDEX_PATH = os.path.join(ARCHIVE_ROOT, "index.jsonl")


def load_index():
    if not os.path.isfile(INDEX_PATH):
        return []
    recs = []
    with open(INDEX_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                recs.append(json.loads(line))
            except Exception:  # noqa: BLE001
                continue
    return recs


def main(argv=None):
    ap = argparse.ArgumentParser(description="检索已归档的复盘稿件")
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD")
    ap.add_argument("--since", help="起始日期（含）YYYY-MM-DD")
    ap.add_argument("--until", help="结束日期（含）YYYY-MM-DD")
    ap.add_argument("--author", help="博主名（模糊匹配）")
    ap.add_argument("--type", dest="typ", help="类型：视频复盘/午评/复盘/图文/龙虎榜")
    ap.add_argument("--keyword", help="在标题和正文里搜关键词")
    ap.add_argument("--with-body", action="store_true", help="输出正文全文")
    ap.add_argument("--limit", type=int, default=0, help="最多返回几条，0=不限")
    args = ap.parse_args(argv)

    recs = load_index()
    if not recs:
        print(json.dumps({"ok": False,
                          "error": "索引为空，先跑 python scripts/migrate_transcripts.py --rebuild-index"},
                         ensure_ascii=False))
        return 2

    picked = []
    for r in recs:
        d = r.get("date") or ""
        if args.date and d != args.date:
            continue
        if args.since and d < args.since:
            continue
        if args.until and d > args.until:
            continue
        if args.author and args.author.lower() not in (r.get("author") or "").lower():
            continue
        if args.typ and (r.get("type") or "") != args.typ:
            continue

        full = os.path.join(ROOT, "datas", r["path"])
        body = ""
        if os.path.isfile(full):
            with open(full, encoding="utf-8") as f:
                body = f.read()
        else:
            continue  # 索引里有、磁盘上没有 → 干脆不返回

        if args.keyword and args.keyword not in (r.get("title") or "") + body:
            continue

        rec = dict(r)
        if args.with_body:
            rec["body"] = body
        picked.append(rec)

    picked.sort(key=lambda r: (r.get("date") or "", r.get("author") or ""))
    if args.limit > 0:
        picked = picked[:args.limit]

    print(json.dumps({
        "ok": True,
        "count": len(picked),
        "dates": sorted({r.get("date") for r in picked}),
        "authors": sorted({r.get("author") for r in picked}),
        "documents": picked,
    }, ensure_ascii=False))
    return 0 if picked else 1


if __name__ == "__main__":
    sys.exit(main())
