#!/usr/bin/env python
# coding=utf-8
"""抓取指定博主当天发布的图文作品，下载图片到本地，供上层（DSH 定时任务）读取分析。

用途：每天 12:10 主抓 + 12:45 补抓，把「擒牛正哥」当天中午发的图文拉下来。

用法：
    python scripts/daily_pick.py                # 当天（Asia/Shanghai）
    python scripts/daily_pick.py --date 2026-11-16
    python scripts/daily_pick.py --max-age-hours 6   # 只认最近 6 小时内发的

输出：stdout 最后一行是 JSON 摘要，其余是给人看的日志。
    已推送过的作品记在 datas/daily/state.json，--no-state 可忽略去重。
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Windows 控制台默认 cp936，中文日志在这里会变成乱码，
# 上层（DSH 定时任务）按 UTF-8 读 stdout 就会解析失败。统一强制 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 博主身份只在 config/authors.json 维护：本脚本只留「名字」选择器，
# sec_uid 等信息从那里读。新增/更换固定博主只改 authors.json，不动这里。
AUTHOR_NAME = "擒牛正哥"


def load_author(name):
    """按名字读 config/authors.json 里的一条博主信息。"""
    path = os.path.join(ROOT, "config", "authors.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if name not in data:
        raise KeyError(f"config/authors.json 里没有博主「{name}」，请补上 sec_uid")
    return data[name]


_A = load_author(AUTHOR_NAME)
TARGET_SEC_UID = _A["sec_uid"]
TARGET_URL = f"https://www.douyin.com/user/{TARGET_SEC_UID}"

OUT_ROOT = os.path.join(ROOT, "datas", "daily")
STATE_PATH = os.path.join(OUT_ROOT, "state.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_state():
    if not os.path.exists(STATE_PATH):
        return {"pushed": []}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("pushed", [])
        return data
    except Exception as e:  # noqa: BLE001
        log(f"state.json 读取失败，按空处理: {e}")
        return {"pushed": []}


def save_state(state):
    os.makedirs(OUT_ROOT, exist_ok=True)
    # 只留最近 200 条，文件不会无限长
    state["pushed"] = state["pushed"][-200:]
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_PATH)


def fetch_works(pages=3):
    """拉作者最近几页作品。返回 (auth, works)。"""
    from utils.common_util import load_env
    from dy_apis.douyin_api import DouyinAPI

    auth = load_env()
    works, cursor = [], "0"
    for _ in range(pages):
        res = DouyinAPI.get_user_work_info(auth, TARGET_URL, cursor)
        if res.get("status_code") not in (0, None):
            log(f"接口返回异常 status_code={res.get('status_code')} msg={res.get('status_msg')}")
            break
        batch = res.get("aweme_list") or []
        works.extend(batch)
        if res.get("has_more") != 1:
            break
        cursor = str(res.get("max_cursor"))
        time.sleep(1.0)
    return auth, works


def download_image(url_list, dest):
    """下载并统一转成真正的 JPEG。

    抖音图片 CDN 实际返回 webp，扩展名直接写 .jpg 会让下游（read_image、
    Telegram 预览）按扩展名解码失败，所以这里必须解码后重编码。
    """
    import io

    import requests
    from PIL import Image

    for cand in url_list:
        try:
            resp = requests.get(
                cand,
                headers={"User-Agent": UA, "Referer": "https://www.douyin.com/"},
                timeout=30,
            )
            if not (resp.ok and len(resp.content) > 2048):
                continue
            with Image.open(io.BytesIO(resp.content)) as im:
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im.save(dest, "JPEG", quality=92)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def recent_history(works, days=6, exclude_ids=()):
    """给分析用的上下文：最近几个发文日的作品标题。

    单看今天一张图，看不出观点变化；有了前几天的标题，
    才有「昨天说什么、今天改口没有」这条线。
    """
    seen_days = {}
    for w in sorted(works, key=lambda x: x.get("create_time") or 0, reverse=True):
        ct = w.get("create_time") or 0
        day = time.strftime("%Y-%m-%d", time.localtime(ct))
        if w.get("aweme_id") in exclude_ids or day in seen_days:
            continue
        seen_days[day] = {
            "date": day,
            "time": time.strftime("%H:%M", time.localtime(ct)),
            "desc": w.get("desc", ""),
            "images": len(w.get("images") or []),
        }
        if len(seen_days) >= days:
            break
    return [seen_days[d] for d in sorted(seen_days, reverse=True)]


def main(argv=None):
    ap = argparse.ArgumentParser(description="抓取博主当天图文作品")
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD，默认今天")
    ap.add_argument("--max-age-hours", type=float, default=None,
                    help="只认最近 N 小时内发布的（覆盖 --date）")
    ap.add_argument("--pages", type=int, default=3, help="最多翻几页")
    ap.add_argument("--history-days", type=int, default=6,
                    help="在输出里附带最近几个发文日的标题（供跨天对比）")
    ap.add_argument("--no-state", action="store_true", help="忽略去重状态")
    ap.add_argument("--force", action="store_true", help="即使已推送过也重新输出")
    ap.add_argument("--send", action="store_true",
                    help="抓完直接把图片发到 Telegram 和企业微信群")
    ap.add_argument("--no-wecom", action="store_true",
                    help="只发 Telegram，跳过企业微信群")
    args = ap.parse_args(argv)

    today = (args.date or time.strftime("%Y-%m-%d"))
    log(f"目标博主 sec_uid={TARGET_SEC_UID}，日期={today}")

    try:
        auth, works = fetch_works(args.pages)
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
    pushed = set(state["pushed"])
    now = time.time()
    picked = []
    for w in works:
        ct = w.get("create_time") or 0
        day = time.strftime("%Y-%m-%d", time.localtime(ct))
        if args.max_age_hours is not None:
            if now - ct > args.max_age_hours * 3600 or ct > now + 300:
                continue
        elif day != today:
            continue
        if not (w.get("images") or []):
            continue
        if not args.force and w.get("aweme_id") in pushed:
            log(f"跳过已推送 {w.get('aweme_id')}")
            continue
        picked.append(w)

    picked.sort(key=lambda x: x.get("create_time") or 0)
    log(f"当天候选 {len(picked)} 条（图文）")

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
            ok = download_image(im.get("url_list") or [], dest)
            if ok:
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

    out = {
        "ok": True,
        "date": today,
        "works": results,
        "count": len(results),
        "out_root": OUT_ROOT,
    }
    # 跨天对比上下文：今天这批之外的最近几个发文日
    if args.history_days > 0:
        out["history"] = recent_history(
            works, days=args.history_days,
            exclude_ids={r["aweme_id"] for r in results},
        )
    if args.send and results:
        try:
            from scripts.notify import send_images, send_wecom_images

            for meta in results:
                # caption 必须带博主名：群里多个机器人混发，没有名字分不清是谁
                author = meta.get("author") or AUTHOR_NAME
                caption = f"{author} {meta['created_at']} {meta['desc']}".strip()
                sent, errs = send_images(meta["images"], caption)
                meta["telegram_sent"] = len(sent)
                if errs:
                    meta["telegram_errors"] = errs
                    log(f"  Telegram 投递告警: {errs}")
                if not args.no_wecom:
                    wsent, werrs = send_wecom_images(meta["images"], caption)
                    meta["wecom_sent"] = len(wsent)
                    if werrs:
                        meta["wecom_errors"] = werrs
                        log(f"  企业微信投递告警: {werrs}")
        except Exception as e:  # noqa: BLE001
            log(f"  图片投递失败: {e}")
            out["send_error"] = str(e)

    # 去重状态必须在「投递成功之后」才写。
    # 先写再发的话，一旦发图失败（网络抖动、通道故障），作品会被永久记为
    # 已推送，12:45 那轮直接跳过 —— 相当于当天的图直接丢了。
    if results and not args.no_state:
        delivered = []
        for meta in results:
            if not args.send:
                delivered.append(meta["aweme_id"])  # 没发，仅抓取
                continue
            tg_ok = meta.get("telegram_sent", 0) > 0
            wc_ok = args.no_wecom or meta.get("wecom_sent", 0) > 0
            if tg_ok or wc_ok:
                delivered.append(meta["aweme_id"])
            else:
                log(f"  {meta['aweme_id']} 全通道投递失败，不记入 state，等下一轮重试")
        if delivered:
            state["pushed"].extend(delivered)
            save_state(state)

    print(json.dumps(out, ensure_ascii=False))
    return 0 if results else 1


if __name__ == "__main__":
    sys.exit(main())
