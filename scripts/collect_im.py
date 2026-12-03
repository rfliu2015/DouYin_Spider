#!/usr/bin/env python
# coding=utf-8
"""采集抖音群聊消息，按 message_id 去重后累积落盘。

为什么要轮询而不是一次拉全：`get_message_by_init` 每个会话只回最近 20 条，
且分页游标对群聊不生效（同一游标反复返回相同的 20 条）。所以历史只能靠
定时轮询 + message_id 去重慢慢累积。

用法：
    python scripts/collect_im.py                    # 用 .env 账号，采全部群
    python scripts/collect_im.py --list             # 只列群，不落盘
    python scripts/collect_im.py --group 7663153732581917221
    python scripts/collect_im.py --auth <auth.json> # 用 dyclaw 格式凭据

输出：stdout 最后一行是 JSON 摘要：
    {"ok":true,"conversations":22,"groups":3,"new_messages":7,"total":42,
     "groups_detail":[{"conversation_id":..., "added":..., "total":...}]}

落盘：
    datas/im/<conversation_id>/messages.json   # 按 message_id 去重的全量
    datas/im/conversations.json                # 会话索引（含最近时间）
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Windows 控制台默认 cp936，中文日志会乱码，上层按 UTF-8 读 stdout 会解析失败
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

from dy_apis.douyin_im import (  # noqa: E402
    DouyinIM, Session, fetch_uid_from_auth, session_from_env,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_ROOT = os.path.join(ROOT, "datas", "im")
INDEX_PATH = os.path.join(OUT_ROOT, "conversations.json")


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


def merge_messages(existing, incoming):
    """按 message_id 合并，返回 (新列表, 本次新增数)。

    message_id 是服务端雪花 id，天然幂等；没有 id 的消息退回按
    (sender_uid, timestamp_ms, text) 三元组去重，避免重复写入。
    """
    by_id = {}
    seen_fallback = set()
    for m in existing:
        mid = m.get("message_id") or 0
        if mid:
            by_id[mid] = m
        else:
            seen_fallback.add((m.get("sender_uid"), m.get("timestamp_ms"),
                               (m.get("text") or "")[:120]))

    added = 0
    for m in incoming:
        mid = m.get("message_id") or 0
        if mid:
            if mid not in by_id:
                by_id[mid] = m
                added += 1
        else:
            key = (m.get("sender_uid"), m.get("timestamp_ms"),
                   (m.get("text") or "")[:120])
            if key not in seen_fallback:
                seen_fallback.add(key)
                by_id[-(len(by_id) + 1)] = m   # 无 id 的用负数占位，仅供排序
                added += 1

    merged = sorted(by_id.values(),
                    key=lambda m: (m.get("timestamp_ms") or 0,
                                   m.get("message_id") or 0))
    return merged, added


def build_session(args):
    if args.auth:
        sess = Session.load(args.auth)
        log(f"凭据来自 {args.auth}（uid={sess.uid}）")
        return sess
    sess = session_from_env()
    log("凭据来自 .env，正在取 uid…")
    sess.uid = fetch_uid_from_auth()
    return sess


def main(argv=None):
    ap = argparse.ArgumentParser(description="采集抖音群聊消息")
    ap.add_argument("--list", action="store_true", help="只列出群，不落盘")
    ap.add_argument("--group", action="append", default=[],
                    help="只采指定 conversation_id，可重复")
    ap.add_argument("--auth", default="",
                    help="dyclaw 格式的凭据 json；不给则读 .env")
    ap.add_argument("--delay", type=float, default=2.0,
                    help="请求间隔秒数，默认 2.0，调小会 409")
    ap.add_argument("--rebuild", action="store_true",
                    help="忽略本地已有数据，用本次抓取结果整体覆盖（改了解析规则后用）")
    args = ap.parse_args(argv)

    out = {"ok": False, "conversations": 0, "groups": 0,
           "new_messages": 0, "total": 0, "groups_detail": []}

    try:
        sess = build_session(args)
        im = DouyinIM(sess, request_delay=args.delay)
        convs = im.fetch_conversations()
    except Exception as e:  # noqa: BLE001
        log(f"拉取失败: {type(e).__name__}: {e}")
        out["error"] = f"{type(e).__name__}: {e}"
        print(json.dumps(out, ensure_ascii=False))
        return 1

    out["conversations"] = len(convs)
    groups = [c for c in convs if c.is_group]
    if args.group:
        wanted = set(args.group)
        groups = [g for g in groups if g.conversation_id in wanted]
    out["groups"] = len(groups)
    log(f"会话 {len(convs)} 个，群聊 {len(groups)} 个")

    if args.list:
        for g in groups:
            print(f"{g.conversation_id}\t{g.last_message_time_str}\t"
                  f"{len(g.messages)} 条\t{g.preview[:40]}")
        out["ok"] = True
        print(json.dumps(out, ensure_ascii=False))
        return 0

    index = {}
    if not args.rebuild:
        index = load_json(INDEX_PATH, {})
    for g in groups:
        path = os.path.join(OUT_ROOT, g.conversation_id, "messages.json")
        if args.rebuild:
            # 改过解析规则后，旧数据的 kind/text 已失真，整体以本次抓取为准。
            # 注意：init 每次只回 20 条，所以 --rebuild 会用这 20 条覆盖该群全部历史。
            existing = []
        else:
            existing = load_json(path, [])
        incoming = [m.to_dict() for m in g.messages]
        merged, added = merge_messages(existing, incoming)
        save_json(path, merged)

        index[g.conversation_id] = {
            "is_group": True,
            "peer_uid": g.peer_uid,
            "last_message_time": g.last_message_time,
            "last_message_time_str": g.last_message_time_str,
            "message_count": len(merged),
            "updated_at": int(time.time()),
        }
        out["new_messages"] += added
        out["total"] += len(merged)
        out["groups_detail"].append({
            "conversation_id": g.conversation_id,
            "added": added,
            "total": len(merged),
            "last_message_time_str": g.last_message_time_str,
        })
        log(f"群 {g.conversation_id}: 本次 +{added}，累计 {len(merged)} 条")

    save_json(INDEX_PATH, index)
    out["ok"] = True
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
