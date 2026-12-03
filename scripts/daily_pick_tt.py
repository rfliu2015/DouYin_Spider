#!/usr/bin/env python
# coding=utf-8
"""抓取「天梯作手」（抖音号 42164427440）当天午评图文，并投递到 Telegram。

与 daily_pick.py 的区别：
  - 博主固定为「天梯作手」，输出/去重独立在 datas/daily/tt/，不碰擒牛正哥的 state。
  - **只发 Telegram，不发企业微信**（用户明确要求）。
  - 支持 --slot 区分主抓/补抓，去重按作品 id 全局做，不按 slot 做——
    同一篇午评只推送一次，不管被哪个时间点先抓到。

用法：
    python scripts/daily_pick_tt.py                      # 当天，只抓不发
    python scripts/daily_pick_tt.py --send               # 抓完发 Telegram
    python scripts/daily_pick_tt.py --send --slot 12:10  # 主抓
    python scripts/daily_pick_tt.py --send --slot 14:50  # 补抓
    python scripts/daily_pick_tt.py --date 2026-12-01    # 指定日期

输出：stdout 最后一行 JSON：
    {"ok":true,"date":"...","slot":"12:10","count":N,"works":[{aweme_id,images,...}],
     "telegram_sent_total":N}
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dyspider import authors as _authors  # noqa: E402
from dyspider import collect as _collect  # noqa: E402
from dyspider import feed as _feed  # noqa: E402
from dyspider import state as _state  # noqa: E402

# 博主身份只在 config/authors.json 维护：本脚本只留「名字」选择器，
# douyin_id / sec_uid 从那里读。新增/更换固定博主只改 authors.json，不动这里。
AUTHOR_NAME = "天梯作手"

_A = _authors.load(AUTHOR_NAME)
NICKNAME = AUTHOR_NAME
DOUYIN_ID = _A.get("douyin_id") or ""
SEC_UID = _A["sec_uid"]
TARGET_URL = f"https://www.douyin.com/user/{SEC_UID}"

OUT_ROOT = os.path.join(ROOT, "datas", "daily", "tt")
STATE_PATH = os.path.join(OUT_ROOT, "state.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_state():
    return _state.load(STATE_PATH, key="pushed")


def save_state(state):
    _state.save(STATE_PATH, state, key="pushed")


def fetch_works(pages=3):
    """拉作者最近几页作品。"""
    return _feed.fetch_works(TARGET_URL, pages, with_auth=False,
                             verbose="异常")


def download_image(url_list, dest):
    """下载并统一转成真正的 JPEG（CDN 实际返回 webp，必须解码重编码）。"""
    return _feed.download_image(url_list, dest, ua=UA)


def build_profile():
    """采集器行为参数。天梯作手的 desc 常为空，用「月.日图文」兜底。"""
    return _collect.Profile(
        AUTHOR_NAME, OUT_ROOT, STATE_PATH,
        state_key="pushed", fallback_desc=True, write_state=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=f"抓取{NICKNAME}当天午评图文并发 Telegram")
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD，默认今天")
    ap.add_argument("--slot", default="", help="时间点标记，如 12:10 / 14:50，仅用于日志和输出")
    ap.add_argument("--pages", type=int, default=3, help="最多翻几页")
    ap.add_argument("--send", action="store_true", help="抓完把图片发到 Telegram（只发 Telegram）")
    ap.add_argument("--force", action="store_true", help="即使已推送过也重新输出")
    ap.add_argument("--no-state", action="store_true", help="忽略去重状态（调试用）")
    args = ap.parse_args(argv)

    today = args.date or time.strftime("%Y-%m-%d")
    log(f"目标博主 {NICKNAME} 抖音号={DOUYIN_ID}，日期={today}，slot={args.slot or '-'}")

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

    profile = build_profile()
    results = _collect.collect(works, profile, today=today, force=args.force)

    out = {
        "ok": True,
        "date": today,
        "slot": args.slot,
        "author": NICKNAME,
        "works": results,
        "count": len(results),
        "out_root": OUT_ROOT,
    }

    sent_total = 0
    if args.send and results:
        try:
            from scripts.notify import send_images

            for meta in results:
                caption = f"{NICKNAME} {meta['created_at']} {meta['desc']}".strip()
                sent, errs = send_images(meta["images"], caption)
                meta["telegram_sent"] = len(sent)
                sent_total += len(sent)
                if errs:
                    meta["telegram_errors"] = errs
                    log(f"  Telegram 投递告警: {errs}")
        except Exception as e:  # noqa: BLE001
            log(f"  Telegram 投递失败: {e}")
            out["send_error"] = str(e)

    out["telegram_sent_total"] = sent_total

    # 去重状态必须在投递成功之后写：先写会让发图失败的作品被永久跳过。
    if results and not args.no_state:
        delivered = []
        for meta in results:
            if not args.send:
                delivered.append(meta["aweme_id"])  # 仅抓取，未发图
                continue
            if meta.get("telegram_sent", 0) > 0:
                delivered.append(meta["aweme_id"])
            else:
                log(f"  {meta['aweme_id']} Telegram 投递失败，不记入 state，等下一轮重试")
        if delivered:
            _collect.record_state(results, profile, delivered_ids=delivered)

    print(json.dumps(out, ensure_ascii=False))
    return 0 if results else 1


if __name__ == "__main__":
    sys.exit(main())
