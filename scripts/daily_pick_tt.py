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

# 博主身份只在 config/authors.json 维护：本脚本只留「名字」选择器，
# douyin_id / sec_uid 从那里读。新增/更换固定博主只改 authors.json，不动这里。
AUTHOR_NAME = "天梯作手"


def load_author(name):
    """按名字读 config/authors.json 里的一条博主信息。"""
    path = os.path.join(ROOT, "config", "authors.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if name not in data:
        raise KeyError(f"config/authors.json 里没有博主「{name}」，请补上 sec_uid")
    return data[name]


_A = load_author(AUTHOR_NAME)
NICKNAME = AUTHOR_NAME
DOUYIN_ID = _A["douyin_id"]
SEC_UID = _A["sec_uid"]
TARGET_URL = f"https://www.douyin.com/user/{SEC_UID}"

OUT_ROOT = os.path.join(ROOT, "datas", "daily", "tt")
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
    state["pushed"] = state["pushed"][-200:]
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_PATH)


def fetch_works(pages=3):
    from utils.common_util import load_env
    from dy_apis.douyin_api import DouyinAPI

    auth = load_env()
    works, cursor = [], "0"
    for _ in range(pages):
        res = DouyinAPI.get_user_work_info(auth, TARGET_URL, cursor)
        if res.get("status_code") not in (0, None):
            log(f"接口异常 status_code={res.get('status_code')} msg={res.get('status_msg')}")
            break
        batch = res.get("aweme_list") or []
        works.extend(batch)
        if res.get("has_more") != 1:
            break
        cursor = str(res.get("max_cursor"))
        time.sleep(1.0)
    return works


def download_image(url_list, dest):
    """下载并统一转成真正的 JPEG（CDN 实际返回 webp，必须解码重编码）。"""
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

    state = load_state()
    pushed = set(state["pushed"])
    picked = []
    for w in works:
        ct = w.get("create_time") or 0
        if time.strftime("%Y-%m-%d", time.localtime(ct)) != today:
            continue
        if not (w.get("images") or []):
            continue
        if not args.force and str(w.get("aweme_id")) in pushed:
            log(f"跳过已推送 {w.get('aweme_id')}")
            continue
        picked.append(w)

    picked.sort(key=lambda x: x.get("create_time") or 0)
    log(f"当天候选 {len(picked)} 条（图文，未推送）")

    results = []
    for w in picked:
        aid = str(w.get("aweme_id"))
        ct = w.get("create_time") or 0
        created = time.strftime("%Y-%m-%d %H:%M", time.localtime(ct))
        # 天梯作手的作品 desc 基本都为空，留空会让归档文件变成「未命名」。
        # 用发文日期兜一个稳定标题，供 archive_transcript.py 命名使用。
        desc = (w.get("desc") or "").strip()
        if not desc:
            desc = "%d.%d图文" % (time.localtime(ct).tm_mon, time.localtime(ct).tm_mday)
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
            "desc": desc,
            "created_at": created,
            "images": images,
            "url": f"https://www.douyin.com/note/{aid}",
            "author": (w.get("author") or {}).get("nickname", NICKNAME),
            "work_dir": work_dir,
        }
        with open(os.path.join(work_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        results.append(meta)
        log(f"  {created} {aid} {len(images)} 张图 → {work_dir}")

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
            state["pushed"].extend(delivered)
            save_state(state)

    print(json.dumps(out, ensure_ascii=False))
    return 0 if results else 1


if __name__ == "__main__":
    sys.exit(main())
