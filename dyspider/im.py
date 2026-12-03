# -*- coding: utf-8 -*-
"""群聊消息的合并、渲染与图片准备。

原先这些纯逻辑混在 ``scripts/collect_im.py`` 和 ``scripts/push_im.py`` 的
CLI 代码里，无法单独测试。这里只放无副作用的处理函数，脚本保留参数解析
与 io；测试可以只针对本模块。

落盘格式（datas/im/）::

    conversations.json           会话索引
    push_state.json              推送水位，按 conversation_id 记 message_id
    group_names.json             人工维护的群名映射（接口拿不到群标题）
    media/<message_id>.png       解密后的图片缓存
    <conversation_id>/messages.json   按 message_id 去重的全量
"""
import json
import os

#: 不推送的消息类型。sync 是服务端后台同步（本来就没正文），
#: emoji 是群里刷屏的大表情，两者推到企微都是噪音。
SKIP_KINDS = {"sync", "emoji"}

#: 单条正文上限（字符）。长文推送时截断并标注，完整内容仍在本地 json 里。
MAX_TEXT_CHARS = 1200


def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def merge_messages(existing, incoming):
    """按 message_id 合并，返回 (新列表, 本次新增数)。

    message_id 是服务端雪花 id，天然幂等；没有 id 的消息退回按
    (sender_uid, timestamp_ms, text) 三元组去重，避免重复写入。

    ⚠️ 边界：message_id 可能真的是 0（旧版本响应或占位）。原实现用
    ``if mid:`` 判断，把 0 当成「无 id」，于是这类消息全走 fallback 分支，
    而 fallback 用负数做 key，**多条 id=0 的消息会互相覆盖导致丢消息**。
    这里改为按「键是否存在」判断，并把 0 也纳入正常 id 路径。
    """
    by_id = {}
    seen_fallback = set()
    for m in existing:
        mid = m.get("message_id")
        if mid is not None and mid != "":
            by_id[mid] = m
        else:
            seen_fallback.add((m.get("sender_uid"), m.get("timestamp_ms"),
                               (m.get("text") or "")[:120]))

    added = 0
    for m in incoming:
        mid = m.get("message_id")
        if mid is not None and mid != "":
            if mid not in by_id:
                by_id[mid] = m
                added += 1
        else:
            key = (m.get("sender_uid"), m.get("timestamp_ms"),
                   (m.get("text") or "")[:120])
            if key not in seen_fallback:
                seen_fallback.add(key)
                # 无 id 的按内容派生稳定负键，避免互相覆盖
                by_id[-abs(hash(key)) - 1] = m
                added += 1

    merged = sorted(by_id.values(),
                    key=lambda m: (m.get("timestamp_ms") or 0,
                                   m.get("message_id") or 0))
    return merged, added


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


def pick_fresh(messages, water, skip_kinds=None):
    """从全量消息里挑出水位之后、且值得推送的。

    水位是 message_id（雪花 id 单调递增），所以直接比大小即可。
    返回 (fresh, max_id)：max_id 是该会话最大 id，用于推进水位——
    **与是否推送无关**，否则被跳过的噪音消息下次还会被扫到。
    """
    skip = SKIP_KINDS if skip_kinds is None else skip_kinds
    water = int(water or 0)
    fresh = [m for m in messages
             if int(m.get("message_id") or 0) > water
             and m.get("kind") not in skip
             and (m.get("text") or "").strip()]
    max_id = max((int(m.get("message_id") or 0) for m in messages), default=0)
    return fresh, max_id


def ensure_images(message, media_dir, image_loader=None):
    """按需下载并解密图片，返回本地路径列表（失败返回空）。

    图片对同一条消息只下一次：已存在同名文件就直接复用。
    文件名用 message_id，天然唯一且可追溯。

    :param image_loader: 可注入的下载器 ``fn(obj) -> bytes``，
                         默认用 ``dy_apis.douyin_im.download_image``
    """
    path = os.path.join(media_dir, f"{message.get('message_id')}.png")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return [path]

    if image_loader is None:
        from dy_apis.douyin_im import download_image as image_loader

    media = message.get("media") or {}
    obj = {"resource_url": {"skey": media.get("skey", ""),
                            **{k: [v] for k, v in (media.get("urls") or {}).items()
                               if v}}}
    try:
        data = image_loader(obj)
    except Exception:  # noqa: BLE001
        return []
    os.makedirs(media_dir, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return [path]
