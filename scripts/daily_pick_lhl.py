#!/usr/bin/env python
# coding=utf-8
"""抓取「挽留」（抖音号 1714159372）当天发布的龙虎榜图文，下载图片。

与 daily_pick.py 的区别：
  - 博主固定为挽留（douyin_id/sec_uid 在 config/authors.json），
    输出/去重状态独立在 datas/daily/lhl/，
    不和擒牛正哥的 12:10 任务互相污染。
  - **本脚本不记 state**。「已发送」标记由 lhb-table skill 在表格发到
    Telegram 成功之后调用 `--mark-sent` 完成——避免发图失败却误记已推送。
  - 默认不投递图片；表格由 agent 读图整理后经 notify.py 发送。

用法：
    python scripts/daily_pick_lhl.py                # 当天（Asia/Shanghai）
    python scripts/daily_pick_lhl.py --date 2026-11-27
    python scripts/daily_pick_lhl.py --send-images  # 把原图先发到 Telegram（一般不需要）
    python scripts/daily_pick_lhl.py --mark-sent <aweme_id> [<aweme_id> ...]

输出：stdout 最后一行 JSON 摘要：
    {"ok":true,"date":"...","count":N,"works":[{aweme_id,desc,images,...}]}
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dyspider import authors as _authors  # noqa: E402
from dyspider import feed as _feed  # noqa: E402
from dyspider import state as _state  # noqa: E402

# 博主身份只在 config/authors.json 维护：本脚本只留「名字」选择器，
# douyin_id / sec_uid 从那里读。新增/更换固定博主只改 authors.json，不动这里。
AUTHOR_NAME = "挽留"

_A = _authors.load(AUTHOR_NAME)
SEC_UID = _A["sec_uid"]
TARGET_URL = f"https://www.douyin.com/user/{SEC_UID}"
DOUYIN_ID = _A.get("douyin_id") or ""

OUT_ROOT = os.path.join(ROOT, "datas", "daily", "lhl")
STATE_PATH = os.path.join(OUT_ROOT, "state.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_state():
    return _state.load(STATE_PATH, key="sent")


def save_state(state):
    _state.save(STATE_PATH, state, key="sent")


def fetch_works(pages=3):
    """拉作者最近几页作品。"""
    return _feed.fetch_works(TARGET_URL, pages, with_auth=False,
                             verbose="异常")


def download_image(url_list, dest):
    """下载并统一转成真正的 JPEG（CDN 实际返回 webp，必须解码重编码）。"""
    return _feed.download_image(url_list, dest, ua=UA)


def main(argv=None):
    ap = argparse.ArgumentParser(description=f"抓取{AUTHOR_NAME}当天的龙虎榜图文")
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD，默认今天")
    ap.add_argument("--pages", type=int, default=3, help="最多翻几页")
    ap.add_argument("--mark-sent", nargs="+", metavar="AWEME_ID",
                    help="把这些 aweme_id 标记为已发送（表格推送成功后调用）")
    ap.add_argument("--send-images", action="store_true",
                    help="把原图先发到 Telegram（一般不需要，表格才是交付物）")
    args = ap.parse_args(argv)

    if args.mark_sent:
        state = load_state()
        state["sent"] = list(dict.fromkeys(state["sent"] + args.mark_sent))
        save_state(state)
        print(json.dumps({"ok": True, "marked": args.mark_sent}, ensure_ascii=False))
        return 0

    today = args.date or time.strftime("%Y-%m-%d")
    log(f"目标博主 抖音号={DOUYIN_ID} sec_uid={SEC_UID}，日期={today}")

    try:
        works = fetch_works(args.pages)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"抓取失败: {type(e).__name__}: {e}"},
                         ensure_ascii=False))
        return 2

    log(f"拿到 {len(works)} 条作品")
    if not works:
        print(json.dumps({"ok": False, "error": "作品列表为空（可能被风控）"},
                         ensure_ascii=False))
        return 2

    state = load_state()
    sent = set(state["sent"])
    picked = []
    for w in works:
        ct = w.get("create_time") or 0
        day = time.strftime("%Y-%m-%d", time.localtime(ct))
        if day != today:
            continue
        if not (w.get("images") or []):
            continue
        if w.get("aweme_id") in sent:
            log(f"跳过已发送 {w.get('aweme_id')}")
            continue
        picked.append(w)

    picked.sort(key=lambda x: x.get("create_time") or 0)
    log(f"当天候选 {len(picked)} 条（图文，未发送）")

    results = []
    for w in picked:
        aid = str(w.get("aweme_id"))
        created = time.strftime("%Y-%m-%d %H:%M", time.localtime(w.get("create_time") or 0))
        work_dir = os.path.join(OUT_ROOT, today[:7], f"{today}_{aid}")
        os.makedirs(work_dir, exist_ok=True)

        images = []
        for idx, im in enumerate(w.get("images") or []):
            dest = os.path.join(work_dir, f"{idx:02d}.jpg")
            if os.path.exists(dest) and os.path.getsize(dest) > 2048:
                images.append(dest)
                continue
            if download_image(im.get("url_list") or [], dest):
                images.append(dest)
            else:
                log(f"  图 {idx} 下载失败")
                if os.path.exists(dest):
                    os.remove(dest)
            time.sleep(0.3)

        meta = {
            "aweme_id": aid,
            "desc": w.get("desc", ""),
            "created_at": created,
            "images": images,
            "url": f"https://www.douyin.com/note/{aid}",
            "author": (w.get("author") or {}).get("nickname", ""),
        }
        with open(os.path.join(work_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        results.append(meta)
        log(f"  {created} {aid} {len(images)} 张图 → {work_dir}")

    if args.send_images and results:
        try:
            from scripts.notify import send_images
            for meta in results:
                sent_n, errs = send_images(meta["images"],
                                           f"{meta['created_at']} {meta['desc']}".strip())
                meta["images_sent"] = sent_n
                if errs:
                    log(f"  图片投递告警: {errs}")
        except Exception as e:  # noqa: BLE001
            log(f"  图片投递失败: {e}")

    out = {
        "ok": True,
        "date": today,
        "works": results,
        "count": len(results),
        "out_root": OUT_ROOT,
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0 if results else 1


if __name__ == "__main__":
    sys.exit(main())
