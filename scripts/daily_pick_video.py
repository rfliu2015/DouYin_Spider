#!/usr/bin/env python
# coding=utf-8
"""抓取指定博主当天发布的视频作品（供定时任务转写用）。

与 daily_pick.py 的区别：
  - daily_pick.py 只抓「图文」，本脚本只抓「视频」。
  - 走 feed_crawler 的下载/落盘逻辑，产出与 `feed_crawler.py --one` 同构的作品目录
    （含 info.json / video.mp4 / detail.txt），这样 douyin-transcript skill 之后
    的 transcribe_work_dir() 与 archive_transcript.py 都能直接吃。
  - 去重状态独立在 datas/daily/vid_<slug>/state.json，按作品 id 全局去重。
  - 博主不固定：按 --unique-id 运行时解析（search_some_user），不走
    config/authors.json，也不该被改成固定博主或移除 --unique-id。
    (待补充：daily_pick_video.py 如何读取 authors.json)
    当前缓存目录里的 88081649493 / CZZYS 只是去重状态目录名，不是配置。

用法：
    python scripts/daily_pick_video.py --unique-id CZZYS                # 当天，只抓
    python scripts/daily_pick_video.py --unique-id CZZYS --dry-run      # 只看有没有
    python scripts/daily_pick_video.py --unique-id CZZYS --pages 2

输出：stdout 最后一行 JSON：
    {"ok":true,"date":"...","author":"...","count":N,
     "works":[{aweme_id,desc,created_at,work_dir,video,url}]}
"""
import argparse
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 注意导入顺序：dy_apis.douyin_api 与 builder.auth 互相引用。
# 先从 dy_apis 方向导入，dauyin_api 才能拿到 builder.auth 里的 DouyinAuth；
# 反过来（先 builder.auth）会触发 partially initialized 循环导入。
import dy_apis.douyin_api  # noqa: E402,F401

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def slugify(s):
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", (s or "").strip())
    return s.strip("_")[:40] or "author"


def resolve_user(auth, unique_id):
    """把抖音号（unique_id）解析成 user_info。"""
    from dy_apis.douyin_api import DouyinAPI

    res = DouyinAPI.search_some_user(auth, unique_id, 10)
    for item in res or []:
        u = item.get("user_info") or {}
        # 必须精确等于抖音号，不能按昵称模糊命中
        if (u.get("unique_id") or "").lower() == unique_id.lower():
            return u
    return None


def fetch_works(auth, sec_uid, pages=3):
    from dy_apis.douyin_api import DouyinAPI

    url = f"https://www.douyin.com/user/{sec_uid}"
    works, cursor = [], "0"
    for _ in range(pages):
        res = DouyinAPI.get_user_work_info(auth, url, cursor)
        if res.get("status_code") not in (0, None):
            log(f"接口异常 status_code={res.get('status_code')} msg={res.get('status_msg')}")
            break
        works.extend(res.get("aweme_list") or [])
        if res.get("has_more") != 1:
            break
        cursor = str(res.get("max_cursor"))
        time.sleep(1.0)
    return works


def main(argv=None):
    ap = argparse.ArgumentParser(description="抓取指定博主当天视频作品")
    ap.add_argument("--unique-id", required=True, help="抖音号，如 CZZYS")
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD，默认今天")
    ap.add_argument("--pages", type=int, default=3, help="最多翻几页")
    ap.add_argument("--dry-run", action="store_true", help="只列清单，不下载、不写 state")
    ap.add_argument("--force", action="store_true", help="即使已处理过也重新输出")
    ap.add_argument("--no-state", action="store_true", help="忽略去重状态")
    args = ap.parse_args(argv)

    from utils.common_util import load_env

    today = args.date or time.strftime("%Y-%m-%d")
    auth = load_env()

    user = resolve_user(auth, args.unique_id)
    if not user:
        print(json.dumps({"ok": False, "error": f"找不到抖音号 {args.unique_id} 对应的账号"},
                         ensure_ascii=False))
        return 2

    nickname = user.get("nickname") or args.unique_id
    sec_uid = user.get("sec_uid")
    out_root = os.path.join(ROOT, "datas", "daily", f"vid_{slugify(args.unique_id)}")
    state_path = os.path.join(out_root, "state.json")
    log(f"目标博主 {nickname} 抖音号={args.unique_id}，日期={today}")

    def load_state():
        if not os.path.exists(state_path):
            return {"pushed": []}
        try:
            with open(state_path, encoding="utf-8") as f:
                d = json.load(f)
            d.setdefault("pushed", [])
            return d
        except Exception as e:  # noqa: BLE001
            log(f"state.json 读取失败，按空处理: {e}")
            return {"pushed": []}

    def save_state(st):
        os.makedirs(out_root, exist_ok=True)
        st["pushed"] = st["pushed"][-200:]
        tmp = state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, state_path)

    try:
        works = fetch_works(auth, sec_uid, args.pages)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"抓取失败: {type(e).__name__}: {e}"},
                         ensure_ascii=False))
        return 2

    log(f"拿到 {len(works)} 条作品")
    if not works:
        print(json.dumps({"ok": False, "error": "作品列表为空（可能被风控）"}, ensure_ascii=False))
        return 2

    state = load_state()
    pushed = set(state["pushed"])
    picked = []
    for w in works:
        ct = w.get("create_time") or 0
        if time.strftime("%Y-%m-%d", time.localtime(ct)) != today:
            continue
        # 只收视频：图集（images 非空 / aweme_type=68）交给 daily_pick_tt 那套
        if w.get("images"):
            continue
        if not (w.get("video") or {}).get("play_addr"):
            continue
        if not args.force and str(w.get("aweme_id")) in pushed:
            log(f"跳过已处理 {w.get('aweme_id')}")
            continue
        picked.append(w)

    picked.sort(key=lambda x: x.get("create_time") or 0)
    log(f"当天视频候选 {len(picked)} 条")

    results = []
    for w in picked:
        aid = str(w.get("aweme_id"))
        ct = w.get("create_time") or 0
        created = time.strftime("%Y-%m-%d %H:%M", time.localtime(ct))
        desc = (w.get("desc") or "").strip()
        if not desc:
            desc = "%d.%d复盘" % (time.localtime(ct).tm_mon, time.localtime(ct).tm_mday)

        if args.dry_run:
            results.append({"aweme_id": aid, "desc": desc, "created_at": created,
                            "work_dir": None, "video": None,
                            "url": f"https://www.douyin.com/video/{aid}"})
            log(f"  [dry-run] {created} {aid} {desc[:30]}")
            continue

        # 复用 feed_crawler 的单条采集 CLI，产出与 `--one` 完全同构的作品目录
        # （info.json / video.mp4 / detail.txt），下游 transcribe / archive 直接可用。
        work_dir = None
        try:
            import subprocess

            proc = subprocess.run(
                [sys.executable, os.path.join(ROOT, "feed_crawler.py"), "--one", aid],
                cwd=ROOT, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=900,
            )
            tail = (proc.stdout or "").strip().splitlines()[-3:]
            for ln in tail:
                log("    " + ln)
            if proc.returncode != 0:
                log(f"  下载返回码 {proc.returncode}")
        except Exception as e:  # noqa: BLE001
            log(f"  下载失败 {aid}: {type(e).__name__}: {e}")

        # 定位刚下载的目录
        media_root = os.path.join(ROOT, "datas", "feed", "media")
        if os.path.isdir(media_root):
            for author_dir in os.listdir(media_root):
                cand = os.path.join(media_root, author_dir)
                if not os.path.isdir(cand):
                    continue
                for d in os.listdir(cand):
                    if d.endswith("_" + aid):
                        work_dir = os.path.join(cand, d)
                        break
                if work_dir:
                    break

        video = os.path.join(work_dir, "video.mp4") if work_dir else None
        results.append({
            "aweme_id": aid,
            "desc": desc,
            "created_at": created,
            "work_dir": work_dir,
            "video": video if (video and os.path.exists(video)) else None,
            "url": f"https://www.douyin.com/video/{aid}",
        })
        log(f"  {created} {aid} → {work_dir}")

    out = {
        "ok": True,
        "date": today,
        "author": nickname,
        "unique_id": args.unique_id,
        "count": len(results),
        "works": results,
        "out_root": out_root,
    }

    if results and not args.dry_run and not args.no_state:
        state["pushed"].extend([r["aweme_id"] for r in results])
        save_state(state)

    print(json.dumps(out, ensure_ascii=False))
    return 0 if results else 1


if __name__ == "__main__":
    sys.exit(main())
