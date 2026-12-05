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
SKIP_KINDS = {"sync", "emoji", "system"}

#: 企微 image 消息只认 PNG/JPEG。抖音 IM 原图常是 HEIC（iPhone 发出）、
#: 降级档位则是 WEBP，两者直接发都会报 40123 invalid image format。
_WECOM_SAFE_FORMATS = {"PNG", "JPEG", "JPG", "GIF", "BMP"}


def _register_heif():
    """注册 HEIC 解码器，失败就算了（缺 pillow-heif 时降级为不转码）。"""
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        return True
    except Exception:  # noqa: BLE001
        return False


def _normalize_image(path):
    """把下载到的字节规整成企微能接受的图片格式。

    抖音 IM 图片有三种实际形态：PNG、JPEG、HEIC（原图）、WEBP（降级档位）。
    后两种 Pillow 能读但企微不收，这里统一转成 PNG；已经是 PNG/JPEG 的
    原样保留、不重新编码（避免掉画质）。

    返回 True 表示已规整（或本来就合规），False 表示无法识别、保持原样。
    """
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001
        return False

    _register_heif()
    try:
        with Image.open(path) as im:
            fmt = (im.format or "").upper()
            if fmt in _WECOM_SAFE_FORMATS:
                return True
            im = im.convert("RGB") if im.mode not in ("RGB", "L") else im
            im.save(path, "PNG")
        return True
    except Exception:  # noqa: BLE001
        # 解不开就别毁掉原始文件：保留字节，让上层按下载失败处理
        return False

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


def format_messages(group_label, messages, nicknames=None, titles=None):
    """把一批消息渲染成企微 markdown。图片消息只留占位，由图片通道另发。

    :param nicknames: ``{sec_uid: nickname}`` 映射，由调用方查出传入。
        命中则显示昵称，否则回退 ``uid<数字>``，再否则显示「我」。
    :param titles: ``{段序号: 标题}``（LLM 提炼的内容小标题）。传入时按
        「小标题 + 正文 + 附图」分段渲染；空时保持原「时间 [昵称]」格式——
        这是 LLM 失败时的兜底。
    """
    nicknames = nicknames or {}
    lines = [f"### 📩 {group_label}", ""]

    if titles:
        # 内容分段模式：图片归到紧邻它前面的文字段
        segs = []
        for m in messages:
            if m.get("kind") == "image":
                if segs:
                    segs[-1]["imgs"] += 1
                else:
                    segs.append({"who": "", "t": "", "text": "", "imgs": 1})
                continue
            t = m.get("time", "")[5:16]
            text = " ".join((m.get("text") or "").split())
            if len(text) > MAX_TEXT_CHARS:
                text = text[:MAX_TEXT_CHARS] + "…（已截断，完整内容见本地）"
            if m.get("is_self"):
                who = "我"
            else:
                nick = nicknames.get(m.get("sender_sec_uid") or "") or ""
                who = nick or f"uid{m.get('sender_uid')}"
            segs.append({"who": who, "t": t, "text": text, "imgs": 0})

        # titles 的 key 是「第几条文字消息」，与上面的 text 段一一对应；
        # 开头若有无文字的纯图段，不消耗标题序号，避免错位。
        text_idx = -1
        for i, s in enumerate(segs):
            if s["text"]:
                text_idx += 1
            title = titles.get(text_idx) if s["text"] else None
            if title:
                head = f"**{i + 1}. {title}**"
            elif s["text"]:
                head = f"**{i + 1}. {s['t']} {s['who']}**"
            else:
                head = f"**{i + 1}. 附图**"
            lines.append(head)
            lines.append("")
            if s["text"]:
                lines.append(f"> {s['text']}")
                lines.append("")
            if s["imgs"]:
                lines.append(f"> 📎 附图 {s['imgs']} 张")
                lines.append("")
        return "\n".join(lines).strip()

    # 兜底模式：原「时间 [昵称]」逐条格式
    for m in messages:
        t = m.get("time", "")[5:16]          # 12-03 08:31
        kind = m.get("kind", "")
        text = " ".join((m.get("text") or "").split())
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS] + "…（已截断，完整内容见本地）"
        if m.get("is_self"):
            who = "我"
        else:
            nick = nicknames.get(m.get("sender_sec_uid") or "") or ""
            who = nick or f"uid{m.get('sender_uid')}"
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


def _order_tiers(message):
    """按「原图 → 大图 → 中图 → 缩略图」的顺序给出要尝试的档位。

    最后一档用 ``None`` 表示「不带偏好、由下载器自己回退」，
    保证老版本下载器（不认识 preferred_tier）也有一次机会。
    """
    tiers = ["origin_url_list", "large_url_list", "medium_url_list",
             "thumb_url_list", None]
    return tiers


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
    # 原图常是 HEIC、降级档位是 WEBP，企微都不收；统一在落盘后转 PNG
    ok = False
    for _tier in _order_tiers(message):
        try:
            data = image_loader(obj, preferred_tier=_tier)
        except TypeError:
            # 老签名不支持 preferred_tier，退回一次性调用
            if _tier is not None:
                continue
            try:
                data = image_loader(obj)
            except Exception:  # noqa: BLE001
                return []
        except Exception:  # noqa: BLE001
            continue
        os.makedirs(media_dir, exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        if _normalize_image(path):
            ok = True
            break
        # 转码失败：可能是该档位格式解不开，换下一档再试
    if not ok and not os.path.exists(path):
        return []
    return [path]
