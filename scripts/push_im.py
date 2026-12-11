#!/usr/bin/env python
# coding=utf-8
"""把抖音群聊的新消息推送到企业微信。

设计要点：
  - **只推增量**。靠 datas/im/push_state.json 记录每个会话已推送到的
    message_id 水位，重复跑不会刷屏。
  - **不推噪音**。sync（服务端后台同步）和 emoji（[表情]嗨）默认跳过，
    群里那些都是表情刷屏，推到企微没有意义。
  - **不写采集逻辑**。只读 datas/im/ 下 collect_im.py 已落盘的结果，
    采集和推送解耦——采集挂了不会影响推送状态，反之亦然。

用法：
    python scripts/push_im.py                  # 推所有群的新消息
    python scripts/push_im.py --dry-run        # 只打印，不发
    python scripts/push_im.py --group <cid>    # 只推指定群
    python scripts/push_im.py --bootstrap      # 首次运行：把现有消息标为已推，不发

输出：stdout 最后一行 JSON
    {"ok":true,"pushed":3,"skipped":17,"groups":1,"wecom":{"ok":true,...}}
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dyspider import im as _im  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IM_ROOT = os.path.join(ROOT, "datas", "im")
INDEX_PATH = os.path.join(IM_ROOT, "conversations.json")
STATE_PATH = os.path.join(IM_ROOT, "push_state.json")
#: 人工维护的群名映射。接口拿不到群标题，只能手填。
NAMES_PATH = os.path.join(IM_ROOT, "group_names.json")
#: 图片下载缓存目录，按 message_id 命名，重复跑不重复下载
MEDIA_DIR = os.path.join(IM_ROOT, "media")
#: 发言人昵称缓存：{sec_uid: nickname}。只对发言过的人查一次，缓存复用。
NICKNAMES_PATH = os.path.join(IM_ROOT, "nicknames.json")

#: 不推送的消息类型。sync 是服务端后台同步（本来就没正文），
#: emoji 是群里刷屏的大表情，两者推到企微都是噪音。
#: system 是入群/系统提示（如「加入了群聊，新成员可查看历史消息」，
#: awe_type=100140），推到企微纯属噪音。
SKIP_KINDS = {"sync", "emoji", "system"}

#: 单条正文上限（字符）。长文推送时截断并标注，完整内容仍在本地 json 里。
MAX_TEXT_CHARS = 1200


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_json(path, default):
    return _im.load_json(path, default)


def save_json(path, data):
    _im.save_json(path, data)


def format_messages(group_label, messages, nicknames=None, titles=None):
    return _im.format_messages(group_label, messages, nicknames, titles)


def ensure_images(message):
    return _im.ensure_images(message, MEDIA_DIR)


def _resolve_nicknames(groups):
    """对这批新消息里出现、且本地未缓存的发言人批量查昵称。

    只读不写 datas/ 的水位/消息；nicknames.json 是独立缓存，
    查不到（风控/接口异常）就跳过，推送回退 uid，不影响主流程。
    返回 {sec_uid: nickname}（含已缓存 + 本次新查到的）。
    """
    cache = load_json(NICKNAMES_PATH, {})
    if not isinstance(cache, dict):
        cache = {}

    # 收集所有待推消息里出现过的发言人 sec_uid
    wanted = set()
    for t in groups:
        for m in t["fresh"]:
            if m.get("is_self"):
                continue
            sec = m.get("sender_sec_uid") or ""
            if sec and sec not in cache:
                wanted.add(sec)
    if not wanted:
        log(f"昵称缓存命中 {len(cache)}，本轮无新发言人")
        return cache

    log(f"查询 {len(wanted)} 个新发言人昵称…")
    # 凭据失败/网络异常都不能阻断推送
    auth = None
    try:
        import dy_apis.douyin_api  # 先加载，避免循环导入
        from utils.common_util import load_env
        from dy_apis.im_nickname import query_nicknames
        auth = load_env()
        found = query_nicknames(auth, sorted(wanted))
    except Exception as e:  # noqa: BLE001
        log(f"昵称查询不可用，回退 uid: {type(e).__name__}: {e}")
        found = {}

    if found:
        cache.update(found)
        save_json(NICKNAMES_PATH, cache)
        log(f"查到 {len(found)} 个昵称，已缓存")
    return cache


def _resolve_titles(messages):
    """对本批消息的文字内容调 LLM 提炼小标题，返回 ``{段序号: 标题}``。

    段序号与 dyspider.im.format_messages 的分段一致：图片归到前一条文字，
    只有文字消息参与 LLM 提炼。失败返回 {}，渲染回退「时间 [昵称]」格式。
    """
    texts = []
    for m in messages:
        if m.get("kind") == "image":
            continue
        t = " ".join((m.get("text") or "").split())
        if t:
            texts.append(t[:600])
    if not texts:
        return {}
    try:
        from dy_apis.msg_title import summarize_titles
        titles = summarize_titles(texts)
    except Exception as e:  # noqa: BLE001
        log(f"标题提炼不可用，回退时间格式: {type(e).__name__}: {e}")
        return {}
    if titles:
        log(f"LLM 提炼 {len(titles)} 个小标题")
    else:
        log("标题提炼未返回，回退时间格式")
    return titles


def main(argv=None):
    ap = argparse.ArgumentParser(description="推送群聊新消息到企业微信")
    ap.add_argument("--group", action="append", default=[],
                    help="只推指定 conversation_id，可重复")
    ap.add_argument("--dry-run", action="store_true", help="只打印不发")
    ap.add_argument("--bootstrap", action="store_true",
                    help="把现有消息全部标为已推，不发送（首次接入时用）")
    ap.add_argument("--channel", action="append",
                    choices=["wecom", "telegram"],
                    default=None,
                    help="投递渠道，可重复传以同时发多个；默认 wecom。"
                         "图片只走 wecom；无 both（指代不明，用重复参数代替）")
    args = ap.parse_args(argv)
    channels = set(args.channel or ["wecom"])

    out = {"ok": False, "pushed": 0, "skipped": 0, "groups": 0,
           "images": 0, "wecom": None}

    index = load_json(INDEX_PATH, {})
    if not index:
        log("没有本地数据，先跑 scripts/collect_im.py")
        out["error"] = "no local data"
        print(json.dumps(out, ensure_ascii=False))
        return 1

    state = load_json(STATE_PATH, {})
    names = load_json(NAMES_PATH, {})
    wanted = set(args.group) if args.group else None

    tasks = []
    for cid, info in index.items():
        if wanted and cid not in wanted:
            continue
        msgs = load_json(os.path.join(IM_ROOT, cid, "messages.json"), [])
        if not msgs:
            continue
        water = int((state.get(cid) or {}).get("last_message_id") or 0)
        fresh = [m for m in msgs
                 if int(m.get("message_id") or 0) > water
                 and m.get("kind") not in SKIP_KINDS
                 and (m.get("text") or "").strip()]
        skipped = len([m for m in msgs if int(m.get("message_id") or 0) > water]) - len(fresh)

        # 水位永远取本群最大 id，与是否推送无关——否则噪音消息下次还会被扫到
        max_id = max((int(m.get("message_id") or 0) for m in msgs), default=0)
        tasks.append({
            "cid": cid,
            # 接口拿不到群名，靠 group_names.json 人工维护，缺失时退回 cid
            "label": names.get(cid) or cid,
            "fresh": fresh,
            "skipped": skipped,
            "max_id": max_id,
            "last_time": info.get("last_message_time_str", ""),
        })
        out["skipped"] += skipped

    out["groups"] = len(tasks)

    if args.bootstrap:
        for t in tasks:
            state[t["cid"]] = {"last_message_id": t["max_id"],
                               "raw_last_time": t["last_time"],
                               "bootstrapped_at": int(time.time())}
        save_json(STATE_PATH, state)
        out["ok"] = True
        out["bootstrapped"] = len(tasks)
        log(f"已把 {len(tasks)} 个群的现有消息标为已推（未发送）")
        print(json.dumps(out, ensure_ascii=False))
        return 0

    pending = [t for t in tasks if t["fresh"]]
    if not pending:
        log("没有新消息")
        out["ok"] = True
        print(json.dumps(out, ensure_ascii=False))
        return 0

    # 只对这批新消息里的新发言人查昵称（懒加载 + 缓存）
    nicknames = _resolve_nicknames(pending)

    sent_ok = True
    detail = None
    for t in pending:
        # 对本批文字提炼内容小标题（LLM 失败回退时间格式）
        titles = _resolve_titles(t["fresh"])
        body = format_messages(t["label"], t["fresh"], nicknames, titles)
        if args.dry_run:
            print("-" * 60)
            print(body)
            imgs = [m for m in t["fresh"] if m.get("kind") == "image"]
            if imgs:
                print(f"[dry-run] 该群另有 {len(imgs)} 张图片待下载解密")
            continue

        # 先发文字，再发图。文字失败就不发图，避免只剩一半。
        ok, detail = send(body, channels)
        if not ok:
            sent_ok = False
            log(f"{t['label']} 文字推送失败: {detail}")
            break

        img_msgs = [m for m in t["fresh"] if m.get("kind") == "image"]
        img_sent = 0
        if img_msgs and "wecom" in channels:
            paths = []
            for m in img_msgs:
                paths.extend(ensure_images(m))
            if paths:
                ok_img, img_detail = send_wecom_images(paths, f"{t['label']} 图片")
                if ok_img:
                    img_sent = len(paths)
                else:
                    # 图失败不回滚水位：文字已送达，重推会重复文字
                    log(f"{t['label']} 图片部分失败: {img_detail}")
        out["images"] = out.get("images", 0) + img_sent
        out["pushed"] += len(t["fresh"])
        state[t["cid"]] = {"last_message_id": t["max_id"],
                           "raw_last_time": t["last_time"],
                           "pushed_at": int(time.time())}
        save_json(STATE_PATH, state)   # 每群成功后立即落盘，失败不污染后续
        log(f"{t['label']}: 推送 {len(t['fresh'])} 条"
            + (f"、图片 {img_sent} 张" if img_sent else ""))

    if args.dry_run:
        out["ok"] = True
        out["pushed"] = sum(len(t["fresh"]) for t in pending)
    else:
        out["ok"] = sent_ok
        out["wecom"] = {"ok": sent_ok, "detail": detail}
    if channels != {"wecom"}:
        out["channel"] = sorted(channels)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


def send(text, channels):
    """复用 notify.py 的投递函数，避免重复实现企微/Telegram 细节。

    channels 是 set，可含 wecom / telegram；任一失败即返回失败并带出详情。
    """
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from notify import send_text, send_wecom_text

    results = []
    if "wecom" in channels:
        ok, detail = send_wecom_text(text, "markdown")
        results.append(ok)
        if not ok:
            return False, detail
    if "telegram" in channels:
        ok, detail = send_text(text, "markdown")
        results.append(ok)
        if not ok:
            return False, detail
    return all(results), "ok"


def send_wecom_images(paths, caption=""):
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from notify import send_wecom_images as _impl
    return _impl(paths, caption)


if __name__ == "__main__":
    raise SystemExit(main())
