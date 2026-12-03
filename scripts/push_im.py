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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IM_ROOT = os.path.join(ROOT, "datas", "im")
INDEX_PATH = os.path.join(IM_ROOT, "conversations.json")
STATE_PATH = os.path.join(IM_ROOT, "push_state.json")
#: 人工维护的群名映射。接口拿不到群标题，只能手填。
NAMES_PATH = os.path.join(IM_ROOT, "group_names.json")
#: 图片下载缓存目录，按 message_id 命名，重复跑不重复下载
MEDIA_DIR = os.path.join(IM_ROOT, "media")

#: 不推送的消息类型。sync 是服务端后台同步（本来就没正文），
#: emoji 是群里刷屏的大表情，两者推到企微都是噪音。
SKIP_KINDS = {"sync", "emoji"}

#: 单条正文上限（字符）。长文推送时截断并标注，完整内容仍在本地 json 里。
MAX_TEXT_CHARS = 1200


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:  # noqa: BLE001
        log(f"{os.path.basename(path)} 读取失败，按空处理: {e}")
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def format_messages(group_label, messages):
    """把一批消息渲染成企微 markdown。图片消息只留占位，由图片通道另发。"""
    lines = [f"### 📩 {group_label}", ""]
    for m in messages:
        t = m.get("time", "")[5:16]          # 12-03 08:31
        kind = m.get("kind", "")
        text = " ".join((m.get("text") or "").split())
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS] + "…（已截断，完整内容见本地）"
        who = "我" if m.get("is_self") else f"uid{m.get('sender_uid')}"
        if kind == "image":
            # 图片正文是加密 URL，没有可读内容；正文里只留一行，图另发
            lines.append(f"> {t} [{who}]\n> [图片]")
        elif kind in ("share", "card"):
            lines.append(f"> {t} [{who}]\n> {text}")
        elif kind == "system":
            lines.append(f"> {t} {text}")
        else:
            lines.append(f"> {t} [{who}]\n> {text}")
        lines.append("")
    return "\n".join(lines).strip()


def ensure_images(message):
    """按需下载并解密图片，返回本地路径列表（失败返回空）。

    图片对同一条消息只下一次：已存在同名文件就直接复用。
    文件名用 message_id，天然唯一且可追溯。
    """
    from dy_apis.douyin_im import download_image

    path = os.path.join(MEDIA_DIR, f"{message.get('message_id')}.png")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return [path]

    media = message.get("media") or {}
    obj = {"resource_url": {"skey": media.get("skey", ""),
                            **{k: [v] for k, v in (media.get("urls") or {}).items()
                               if v}}}
    try:
        data = download_image(obj)
    except Exception as e:  # noqa: BLE001
        log(f"图片 {message.get('message_id')} 下载失败: {type(e).__name__}: {e}")
        return []
    os.makedirs(MEDIA_DIR, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return [path]



def main(argv=None):
    ap = argparse.ArgumentParser(description="推送群聊新消息到企业微信")
    ap.add_argument("--group", action="append", default=[],
                    help="只推指定 conversation_id，可重复")
    ap.add_argument("--dry-run", action="store_true", help="只打印不发")
    ap.add_argument("--bootstrap", action="store_true",
                    help="把现有消息全部标为已推，不发送（首次接入时用）")
    ap.add_argument("--channel", choices=["wecom", "telegram", "both"],
                    default="wecom", help="投递通道，默认企业微信")
    args = ap.parse_args(argv)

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

    sent_ok = True
    detail = None
    for t in pending:
        body = format_messages(t["label"], t["fresh"])
        if args.dry_run:
            print("-" * 60)
            print(body)
            imgs = [m for m in t["fresh"] if m.get("kind") == "image"]
            if imgs:
                print(f"[dry-run] 该群另有 {len(imgs)} 张图片待下载解密")
            continue

        # 先发文字，再发图。文字失败就不发图，避免只剩一半。
        ok, detail = send(body, args.channel)
        if not ok:
            sent_ok = False
            log(f"{t['label']} 文字推送失败: {detail}")
            break

        img_msgs = [m for m in t["fresh"] if m.get("kind") == "image"]
        img_sent = 0
        if img_msgs and args.channel in ("wecom", "both"):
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
    if args.channel != "wecom":
        out["channel"] = args.channel
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


def send(text, channel):
    """复用 notify.py 的投递函数，避免重复实现企微/Telegram 细节。"""
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from notify import send_text, send_wecom_text

    results = []
    if channel in ("wecom", "both"):
        ok, detail = send_wecom_text(text, "markdown")
        results.append(ok)
        if not ok:
            return False, detail
    if channel in ("telegram", "both"):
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
