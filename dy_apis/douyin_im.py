"""抖音 PC IM 只读客户端（仅标准库，无第三方依赖）。

从 dyclaw 项目抽取而来。抽取版经逐字段比对：会话 22 / 消息 171 / 群 3，
与原始实现字段级差异 0 处。原文档见 docs/主题/T08-群聊采集.md。

能做什么
--------
1. 拉会话列表，识别其中哪些是群聊
2. 拉出每个群的消息正文，保留**每条消息的真实发送者 uid**
3. 不点开会话就能拿到消息 —— 因此**不产生已读回执**

不能做什么
----------
* 拿不到群名称（IM 响应里没有群标题，``peer_uid`` 只是「最近发言者」）
* 拿不到群成员列表
* 群聊历史只有 ``init`` 返回的每会话 20 条；分页游标对群聊不生效
* 媒体文件只有文本和分享卡片标题，没有图片/视频本体

协议要点（每条都对应一次踩坑，别"优化"）
----------------------------------------
1. 接口 ``/v1/message/get_message_by_init``，**无任何签名**，身份完全靠 Cookie
2. 响应里已含消息正文，点开会话才触发已读回执
3. 会话时间是**秒**，消息时间是**毫秒**，混用会显示成 1970 年
4. 会话详情 ``f4`` 不可靠（实测停在 2025-03），只能用消息时间兜底
5. ``aweType=0`` 且带 ``text`` 是普通文本，不是分享卡片
6. 缺失 ``aweType`` 要当 **-1**，不是 0
7. ``is_group`` 是 cid 形态启发式，不是服务端字段
8. 群聊的 ``peer_uid`` 是最近发言者，群的唯一标识是 ``conversation_id``
9. 请求必须绕过系统代理，否则环境里的 HTTP(S)_PROXY 会让请求失败
10. 请求别太快，默认 2 秒间隔，连续请求会 409

用法
----
本仓库的凭据在 .env，不在 dyclaw 的 auth_state/*.json。用 :func:`session_from_env`
从 .env 构造::

    from dy_apis.douyin_im import DouyinIM, session_from_env

    im = DouyinIM(session_from_env())
    for g in im.fetch_groups():
        for m in g.messages:
            print(g.conversation_id, m.sender_uid, m.text)

也仍支持 dyclaw 格式的凭据文件::

    s = Session.load("auth_state/255499049641192.json")

自测（命令行）
--------------
    python -m dy_apis.douyin_im --groups        # 用 .env 账号
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime

__all__ = [
    "Session",
    "Message",
    "Conversation",
    "DouyinIM",
    "decode_message",
    "encode_fields",
    "session_from_env",
]


# ============================================================ protobuf
# 只需要 varint(0) 和 length-delimited(2)。不引入 protobuf 库。


def _encode_varint(value: int) -> bytes:
    if value < 0:
        raise ValueError(f"varint 不支持负数：{value}")
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result, shift = 0, 0
    while True:
        if pos >= len(buf):
            raise ValueError("varint 越界")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return result, pos


@dataclass
class Field:
    """解码出的一个 protobuf 字段。"""

    field: int
    wire_type: int
    value: int | bytes

    @property
    def is_bytes(self) -> bool:
        return self.wire_type == 2

    def as_text(self) -> str:
        if not self.is_bytes:
            return str(self.value)
        try:
            return bytes(self.value).decode("utf-8")
        except UnicodeDecodeError:
            return ""


def decode_message(buf: bytes) -> list[Field]:
    """把 protobuf 消息解成字段列表（保持原始顺序）。"""
    fields: list[Field] = []
    pos, n = 0, len(buf)
    while pos < n:
        key, pos = _decode_varint(buf, pos)
        fid, wt = key >> 3, key & 7
        if wt == 0:
            val, pos = _decode_varint(buf, pos)
            fields.append(Field(fid, wt, val))
        elif wt == 2:
            length, pos = _decode_varint(buf, pos)
            if pos + length > n:
                raise ValueError(f"字段 {fid} 长度越界")
            fields.append(Field(fid, wt, buf[pos:pos + length]))
            pos += length
        elif wt == 5:
            fields.append(Field(fid, wt, buf[pos:pos + 4]))
            pos += 4
        elif wt == 1:
            fields.append(Field(fid, wt, buf[pos:pos + 8]))
            pos += 8
        else:
            raise ValueError(f"不支持的 wire type {wt}")
    return fields


def encode_fields(pairs: list[tuple]) -> bytes:
    """``[(field, value), ...]`` → protobuf 字节。

    int → varint；str/bytes → length-delimited；list → 嵌套消息。
    """
    out = bytearray()
    for fid, val in pairs:
        if isinstance(val, bool):
            out += _encode_varint((fid << 3) | 0) + _encode_varint(int(val))
        elif isinstance(val, int):
            out += _encode_varint((fid << 3) | 0) + _encode_varint(val)
        elif isinstance(val, str):
            data = val.encode("utf-8")
            out += _encode_varint((fid << 3) | 2) + _encode_varint(len(data)) + data
        elif isinstance(val, (bytes, bytearray)):
            data = bytes(val)
            out += _encode_varint((fid << 3) | 2) + _encode_varint(len(data)) + data
        elif isinstance(val, list):
            data = encode_fields(val)
            out += _encode_varint((fid << 3) | 2) + _encode_varint(len(data)) + data
        else:
            raise TypeError(f"不支持的值类型 {type(val)!r}")
    return bytes(out)


def _one(fields: list[Field], fid: int) -> Field | None:
    for f in fields:
        if f.field == fid:
            return f
    return None


def _as_msg(f: Field | None) -> list[Field] | None:
    if f is None or not f.is_bytes:
        return None
    try:
        return decode_message(bytes(f.value))
    except (ValueError, IndexError):
        return None


def _int_of(f: Field | None) -> int:
    if f is None or f.is_bytes:
        return 0
    return int(f.value)


def _text_of(f: Field | None) -> str:
    return f.as_text() if f is not None else ""


# ============================================================ 会话/消息


#: 消息类型 → (kind, 正文取自哪些字段)
#: 700 是纯文本；aweType=0 但带 text 的也是纯文本（不是分享卡片，这个坑踩过）
_AWE_TEXT = 700
_AWE_EMOJI = {510, 507, 500}   # 500 是 awebp 大表情，名字在 display_name
_AWE_SHARE = {800, 11054, 11066, 703, 712}
_AWE_SYSTEM = {115, 239, 221}
#: 图片：正文不在任何 text 字段，只有 resource_url 里的图片地址。
#: 不单独识别的话会被兜底成 other + 空正文，群里发图就整条丢失。
_AWE_IMAGE = {2702}
#: 成员变动类系统消息，文案在 locale_resources[].text，template 里是占位符。
_AWE_MEMBER = {100140}
#: 动态卡片（评价、表单、福袋等）。没有 text，但有 description 可直接用。
_AWE_CARD = {110186, 110216, 110360}


def _render_tips(obj: dict) -> str:
    """渲染 ``tips`` 里的 ``{{n}}`` 占位符（火花提示、系统公告）。"""
    tips = obj.get("tips")
    if not isinstance(tips, str) or not tips.strip():
        return ""
    out = tips
    for item in obj.get("template") or []:
        if isinstance(item, dict) and item.get("key") is not None:
            name = item.get("name")
            if isinstance(name, str):
                out = out.replace("{{" + str(item["key"]) + "}}", name.strip())
    return " ".join(re.sub(r"\{\{\d+\}\}", "", out).split())


def _parse_message_json(obj: dict) -> tuple[str, str]:
    """从消息 JSON 判断类型并取正文，返回 ``(kind, text)``。"""
    # 空对象是服务端后台同步消息（sync_2_newdx / im_callback_status_code 等），
    # 本身没有正文。单独归为 sync，推送时直接跳过，不当作"解析失败"。
    if not obj:
        return "sync", ""

    # ★ 缺失时取 -1 而不是 0：没有 aweType 字段的消息会落到最后的兜底分支
    #   归为 other。若这里用 0，它会被下面"aweType=0 视为纯文本"的分支
    #   接走、判成 text —— 实测确实有 6 条这种消息，两种分类都能读出正文，
    #   但 kind 不同。这里刻意保持与原项目一致。
    awe = obj.get("aweType")
    try:
        awe = int(awe) if awe is not None else -1
    except (TypeError, ValueError):
        awe = -1

    if awe == _AWE_TEXT:
        return "text", (obj.get("text") or "").strip()

    # ★ aweType=0 且带 text 字段的实测是普通文本，不是分享卡片。
    #   早期归到 share，导致 29 条消息显示成 "[分享内容]"。
    if awe == 0 and (obj.get("text") or "").strip():
        return "text", (obj.get("text") or "").strip()

    if awe in _AWE_EMOJI:
        name = (obj.get("display_name") or obj.get("danmaku_text") or "").strip()
        return "emoji", f"[表情]{name}" if name else "[表情]"

    if awe in _AWE_SHARE:
        title = (obj.get("content_title") or obj.get("content_name")
                 or obj.get("desc") or obj.get("description"))
        if not title:
            info = obj.get("aweme_info") or {}
            if isinstance(info, dict):
                title = info.get("desc") or info.get("preview_title")
        title = " ".join(str(title or "").split())
        return "share", f"[分享]{title}" if title else "[分享内容]"

    if awe in _AWE_SYSTEM:
        hint = (obj.get("hint_content") or obj.get("text")
                or obj.get("description") or "").strip()
        if not hint:
            hint = _render_tips(obj)
        return "system", hint

    if awe in _AWE_IMAGE:
        url = _first_image_url(obj)
        return "image", f"[图片] {url}".strip()

    if awe in _AWE_MEMBER:
        text = _member_text(obj)
        return "system", text or "[成员变动]"

    if awe in _AWE_CARD:
        desc = (obj.get("description") or "").strip()
        if not desc:
            desc = _render_tips(obj)
        return "card", f"[卡片]{desc}" if desc else "[卡片]"

    for key in ("text", "hint_content", "description", "push_detail", "content_title"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return "other", " ".join(val.split())
    tips = _render_tips(obj)
    return "other", tips


def _first_image_url(obj: dict) -> str:
    """从图片消息的 ``resource_url`` 里取一张图（优先原图）。

    结构与 :class:`dy_apis.douyin_im_media` 里的 ``_url_object`` 同源：
    ``resource_url`` 下按画质分 ``origin_url_list`` / ``large_url_list`` 等，
    每项是 ``url_list`` 数组。取第一个可用的即可，落盘时再决定要不要下载。
    """
    res = obj.get("resource_url")
    if not isinstance(res, dict):
        return ""
    for key in ("origin_url_list", "large_url_list", "medium_url_list",
                "thumb_url_list"):
        urls = res.get(key)
        if isinstance(urls, list):
            for u in urls:
                if isinstance(u, str) and u.startswith("http"):
                    return u
    # 兼容 list 形态的 resource_url（部分版本直接给数组）
    urls = obj.get("resource_url")
    if isinstance(urls, list):
        for u in urls:
            if isinstance(u, str) and u.startswith("http"):
                return u
    return ""


#: 按画质从高到低，供下载时逐级回退
IMAGE_URL_TIERS = ("origin_url_list", "large_url_list",
                   "medium_url_list", "thumb_url_list")


def image_urls(obj: dict) -> dict:
    """返回 ``{画质档位: url}``，供下载时按 ``IMAGE_URL_TIERS`` 顺序挑。"""
    res = obj.get("resource_url")
    out = {}
    if not isinstance(res, dict):
        return out
    for key in IMAGE_URL_TIERS:
        for u in res.get(key) or []:
            if isinstance(u, str) and u.startswith("http"):
                out[key] = u
                break
    return out


def decrypt_image(raw: bytes, skey_hex: str) -> bytes:
    """解密 IM 图片/语音的响应体。

    实测（2026-12-03，真实图片消息）：服务端返回的不是图片，而是
    ``AES-256-GCM`` 密文，密钥就是 ``resource_url.skey``（十六进制字符串，
    64 字符 = 32 字节），**前 12 字节为 nonce，其余是密文 + 16 字节认证标签**，
    无 AAD。

    同一方案在抖音「合并转发」资源上也适用，见
    TeamBreakerr/douyin-chat-export 的 docs/merged-forward-records.md。

    解出来是原始 PNG/JPEG，同时这解释了为什么直接下载后 PIL 打不开。
    """
    if not skey_hex:
        return raw
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = bytes.fromhex(skey_hex)
    nonce, rest = raw[:12], raw[12:]
    # skey 自己就是 32 字节密钥；保留短密钥的回退分支以兼容旧样本
    for candidate in (key, key[:16]):
        try:
            return AESGCM(candidate).decrypt(nonce, rest, None)
        except Exception:  # noqa: BLE001
            continue
    raise ValueError("图片解密失败：skey 与密文不匹配")


def download_image(obj: dict, *, timeout: float = 60.0,
                   preferred_tier: str | None = None) -> bytes:
    """下载并解密一条图片消息，返回可直接写盘的图片字节。

    按 ``IMAGE_URL_TIERS`` 从原图往下回退：原图取不到才降级，
    因为企微单图上限 2MB，大图后续由推送层压缩。

    :param preferred_tier: 指定只取某一档（如 ``large_url_list``）。
        抖音 IM 的原图常是 HEIC、降级档位是 WEBP，调用方可在原图
        解不开时指定降级档位重取；传 ``None`` 走完整回退链。
    """
    import urllib.request

    skey = ((obj.get("resource_url") or {}).get("skey") or "")
    last_err = None
    urls = image_urls(obj)
    if preferred_tier:
        picked = {preferred_tier: urls[preferred_tier]} if preferred_tier in urls else {}
        if not picked:
            raise RuntimeError(f"该消息没有 {preferred_tier} 档位")
    else:
        picked = urls
    for _tier, url in picked.items():
        try:
            req = urllib.request.Request(url, headers={
                "Referer": "https://www.douyin.com/",
                "User-Agent": _DEFAULT_UA,
            })
            # 与 IM 接口一致：必须绕过系统代理
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
            return decrypt_image(raw, skey)
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    raise RuntimeError(f"图片下载失败: {last_err}")



def _member_text(obj: dict) -> str:
    """成员入群/退群类消息的文案。

    文案在 ``locale_resources[].text``，里面是 ``{1}`` 这类下标的占位符，
    对应 ``template[].key`` 给出的昵称。优先取中文项。
    """
    resources = obj.get("locale_resources")
    if not isinstance(resources, list):
        return ""
    text = ""
    for item in resources:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            if item.get("lang") in ("zh-Hans", "zh-CN") or not text:
                text = item["text"]
    if not text:
        return ""

    names = {}
    for item in obj.get("template") or []:
        if isinstance(item, dict) and item.get("key") is not None:
            name = item.get("name")
            if isinstance(name, str):
                names[str(item["key"])] = name.strip()
    for who in ("active_users", "passive_users"):
        for user in obj.get(who) or []:
            if isinstance(user, dict) and user.get("nickname"):
                uid = str(user.get("uid") or "")
                if uid and uid not in names:
                    names[uid] = user["nickname"].strip()

    for key, name in names.items():
        text = text.replace("{" + key + "}", name)
    text = re.sub(r"\{\d+\}", "", text)
    return " ".join(text.split())


@dataclass
class Message:
    """一条群/私信消息。"""

    message_id: int = 0
    conversation_id: str = ""
    sender_uid: int = 0            # ★ 群聊靠它区分发言人
    sender_sec_uid: str = ""
    timestamp_ms: int = 0          # ★ 毫秒（会话时间是秒，别混）
    awe_type: int = 0
    kind: str = "unknown"          # text / share / emoji / system / other
    text: str = ""
    is_self: bool = False
    #: 图片消息的原始 resource_url（含 skey 与各画质 URL）。
    #: 只存下载所需的键，不存整个 payload——里面的 oid/skey 已足够重建请求。
    media: dict = field(default_factory=dict)

    @property
    def time_str(self) -> str:
        if not self.timestamp_ms:
            return ""
        try:
            return datetime.fromtimestamp(self.timestamp_ms / 1000).strftime(
                "%Y-%m-%d %H:%M:%S")
        except (OSError, ValueError, OverflowError):
            return ""

    def to_dict(self) -> dict:
        return {
            "message_id": self.message_id,
            "conversation_id": self.conversation_id,
            "sender_uid": self.sender_uid,
            "sender_sec_uid": self.sender_sec_uid,
            "timestamp_ms": self.timestamp_ms,
            "time": self.time_str,
            "awe_type": self.awe_type,
            "kind": self.kind,
            "text": self.text,
            "is_self": self.is_self,
            "media": self.media,
        }


def _normalize_sec(value: int) -> int:
    """把秒/毫秒/微秒统一成秒。会话详情的 f4/f18 是秒，消息的 f10 是毫秒。"""
    if not value or value <= 0:
        return 0
    if value >= 10 ** 15:
        return value // 1_000_000
    if value >= 10 ** 12:
        return value // 1_000
    return value


def _is_group_cid(cid: str) -> bool:
    """``0:1:<a>:<b>`` 是一对一；其余（纯数字群 id）视为群聊。

    ⚠️ 这是启发式判断，不是服务端字段。``0:1:a:b`` 里 a、b 都不是自己时
    也会被判成群聊（历史上确实出现过这种条目）。
    """
    return bool(cid) and not cid.startswith("0:1:")


def extract_messages(block: list[Field], self_uid: int = 0) -> list[Message]:
    """从一个会话块里取出全部消息（按时间升序）。

    消息的 protobuf 布局（实测）::

        f1  conversation_id   f3  message_id   f7  发送者 uid
        f8  消息 JSON（正文）  f10 服务端时间(毫秒)  f14 发送者 sec_uid
    """
    out: list[Message] = []
    for f in block:
        if f.field != 2 or not f.is_bytes:
            continue
        mf = _as_msg(f)
        if not mf:
            continue
        msg = Message(
            message_id=_int_of(_one(mf, 3)),
            conversation_id=_text_of(_one(mf, 1)),
            sender_uid=_int_of(_one(mf, 7)),
            sender_sec_uid=_text_of(_one(mf, 14)),
            timestamp_ms=_int_of(_one(mf, 10)),
        )
        msg.is_self = bool(self_uid and msg.sender_uid == self_uid)

        jf = _one(mf, 8)
        if jf is not None and jf.is_bytes:
            txt = jf.as_text()
            if txt.startswith("{"):
                try:
                    obj = json.loads(txt)
                except json.JSONDecodeError:
                    obj = None
                if isinstance(obj, dict):
                    # 缺失时记 -1，与 _parse_message_json 保持一致。
                    # 以前写 `or 0`，会把「无 aweType」的消息记成 0，
                    # 落盘后无法与真正的 aweType=0 区分。
                    awe_val = obj.get("aweType")
                    try:
                        msg.awe_type = int(awe_val) if awe_val is not None else -1
                    except (TypeError, ValueError):
                        msg.awe_type = -1
                    msg.kind, msg.text = _parse_message_json(obj)
                    if msg.kind == "image":
                        # 只留下载需要的键：skey 用于解密，各档 URL 用于回退。
                        # 原始 payload 还有 oid/tplv 等，落盘没必要留。
                        res = obj.get("resource_url") or {}
                        msg.media = {
                            "skey": res.get("skey") or "",
                            "urls": image_urls(obj),
                            "width": obj.get("cover_width") or 0,
                            "height": obj.get("cover_height") or 0,
                        }

        out.append(msg)

    out.sort(key=lambda m: (m.timestamp_ms, m.message_id))
    return out


@dataclass
class Conversation:
    """一个会话（群聊或私信）。"""

    conversation_id: str = ""
    is_group: bool = False
    peer_uid: int = 0              # ⚠️ 群聊时是「最近发言者」，不是群本身
    created_time: int = 0          # 秒
    last_message_time: int = 0     # 秒
    preview: str = ""
    messages: list[Message] = field(default_factory=list)

    @property
    def last_message_time_str(self) -> str:
        sec = _normalize_sec(self.last_message_time)
        if not sec:
            return ""
        try:
            return datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, ValueError, OverflowError):
            return ""

    def to_dict(self) -> dict:
        return {
            "conversation_id": self.conversation_id,
            "is_group": self.is_group,
            "peer_uid": self.peer_uid,
            "created_time": self.created_time,
            "last_message_time": self.last_message_time,
            "last_message_time_str": self.last_message_time_str,
            "preview": self.preview,
            "message_count": len(self.messages),
            "messages": [m.to_dict() for m in self.messages],
        }


def parse_conversations(raw: bytes, self_uid: int = 0) -> list[Conversation]:
    """把 ``get_message_by_init`` 的原始响应解析成会话列表（按时间倒序）。

    响应结构（实测）::

        f3 = status_code   f4 = msg   f6 = body
        body.f2043 → f1 repeated = 每个会话一个块
            块.f1 = 会话头 → f1 = conversation_id, f50 = 会话详情
            块.f2 repeated = 该会话的消息（★ 正文直接就在这，不用点开会话）
    """
    fields = decode_message(raw)
    status = 0
    body = b""
    for f in fields:
        if f.field == 3 and not f.is_bytes:
            status = int(f.value)
        elif f.field == 6 and f.is_bytes:
            body = bytes(f.value)

    if status != 0:
        msg = _text_of(_one(fields, 4))
        raise RuntimeError(f"服务端拒绝：status={status} msg={msg!r}")

    f2043 = _as_msg(_one(decode_message(body), 2043)) if body else None
    if not f2043:
        return []

    out: list[Conversation] = []
    for blk in f2043:
        if blk.field != 1 or not blk.is_bytes:
            continue
        block = _as_msg(blk)
        if not block:
            continue

        hdr = _as_msg(_one(block, 1))
        if not hdr:
            continue
        cid = _text_of(_one(hdr, 1))
        detail = _as_msg(_one(hdr, 50))

        conv = Conversation(conversation_id=cid)
        conv.is_group = _is_group_cid(cid)

        if detail:
            conv.peer_uid = _int_of(_one(detail, 12)) or _int_of(_one(detail, 17))
            conv.created_time = _int_of(_one(detail, 18))

        conv.messages = extract_messages(block, self_uid)
        if conv.messages:
            conv.preview = next(
                (" ".join(m.text.split())[:80] for m in reversed(conv.messages) if m.text),
                "",
            )

        # 群聊：cid 是群 id，peer_uid 取消息里出现最多的非自己 uid
        if conv.is_group:
            counts: dict[int, int] = {}
            for m in conv.messages:
                if m.sender_uid and m.sender_uid != self_uid:
                    counts[m.sender_uid] = counts.get(m.sender_uid, 0) + 1
            if counts:
                conv.peer_uid = max(counts, key=lambda k: counts[k])

        # 最后消息时间：优先用消息时间。
        # ★ 会话详情的 f4 实测不可靠——块 0 的 f4 是 2025-03-13，
        #   但该会话最近消息其实是 2026-10-22，只能拿来兜底。
        latest = max((m.timestamp_ms for m in conv.messages), default=0)
        conv.last_message_time = _normalize_sec(latest) or (
            _int_of(_one(detail, 4)) if detail else 0
        )

        out.append(conv)

    out.sort(key=lambda c: c.last_message_time, reverse=True)
    return out


# ============================================================ 凭据

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36 Edg/132.0.0.0"
)


@dataclass
class Session:
    """一份可用凭据：cookie + 设备指纹。

    UA 必须与拿 cookie 时那个浏览器一致——它参与设备校验。
    """

    cookies: dict[str, str] = field(default_factory=dict)
    uid: int = 0
    account_id: str = ""
    user_agent: str = _DEFAULT_UA
    screen_width: int = 1920
    screen_height: int = 1080
    cpu_cores: int = 8
    device_memory: int = 8

    @property
    def cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    @classmethod
    def load(cls, path: str) -> "Session":
        """从 dyclaw 的 ``auth_state/<account_id>.json`` 读取。"""
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        s = cls(
            cookies=d.get("cookies") or {},
            uid=int(d.get("uid") or 0),
            account_id=str(d.get("account_id") or ""),
            user_agent=d.get("user_agent") or _DEFAULT_UA,
            screen_width=int(d.get("screen_width") or 1920),
            screen_height=int(d.get("screen_height") or 1080),
            cpu_cores=int(d.get("cpu_cores") or 8),
            device_memory=int(d.get("device_memory") or 8),
        )
        s.refresh_from_cookie()
        return s

    def refresh_from_cookie(self) -> None:
        """用 cookie 里的真实设备参数覆盖默认值（比硬编码可信）。"""
        c = self.cookies
        for key, attr in (("dy_swidth", "screen_width"),
                          ("dy_sheight", "screen_height"),
                          ("device_web_cpu_core", "cpu_cores"),
                          ("device_web_memory_size", "device_memory")):
            v = c.get(key, "")
            if v.isdigit():
                setattr(self, attr, int(v))


def session_from_env(env_path: str | None = None) -> Session:
    """从本仓库 ``.env`` 构造 Session（不引入第二套凭据文件）。

    抖音会校验「Cookie ↔ 设备指纹」是否自洽，所以 UA 与硬件参数取自
    ``utils.fingerprint.get_profile()``——那份档案与 ``DY_DTRAIT_BLOB``
    里的 webGL 特征同源，是全项目唯一可信的设备身份来源。再用 cookie 里的
    ``dy_swidth`` 等字段覆盖一遍。

    ``uid`` 必须显式传入或用 ``fetch_uid_from_auth()`` 取得：它决定
    ``is_self`` 判断，取 0 会让「自己发的消息」全部当成别人。
    """
    import re

    from dotenv import load_dotenv

    if env_path is None:
        env_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    load_dotenv(env_path)

    raw = os.getenv("DY_COOKIES") or ""
    cookies = dict(re.findall(r"(?:^|; )([^=;]+)=([^;]*)", raw))
    if not cookies.get("sessionid"):
        raise RuntimeError("DY_COOKIES 里没有 sessionid，检查 .env 是否导出到当前进程")

    from utils.fingerprint import get_profile
    p = get_profile()
    s = Session(
        cookies=cookies,
        uid=0,
        account_id=cookies.get("uid_tt", ""),
        user_agent=p["ua"],
        screen_width=int(p["screen_width"]),
        screen_height=int(p["screen_height"]),
        cpu_cores=int(p["cpu_core_num"]),
        device_memory=int(p["device_memory"]),
    )
    s.refresh_from_cookie()
    return s


def fetch_uid_from_auth() -> int:
    """用本仓库已有的 ``load_env()`` 取当前登录者 uid。

    单独成函数是为了避免 .env 场景下多次走主站接口：调用方拿到后赋给
    ``Session.uid`` 即可。
    """
    from utils.common_util import load_env
    from dy_apis.douyin_api import DouyinAPI

    return DouyinAPI.get_my_uid(load_env())



# ============================================================ 客户端

IM_BASE = "https://imapi.douyin.com"
INIT_PATH = "/v1/message/get_message_by_init"

#: 实测值，随抖音发版可能变
SDK_VERSION = "0.1.8"
BUILD_ID = "0d50935:feat/pc-im-group"
CMD_INIT = 2043


class DouyinIM:
    """IM 只读客户端。只发 POST protobuf，无签名、无浏览器。"""

    def __init__(self, session: Session, *, timeout: float = 30.0,
                 request_delay: float = 2.0) -> None:
        self.session = session
        self.timeout = timeout
        self.request_delay = request_delay
        self._last = 0.0

    # ------------------------------------------------ 请求体

    def _build_body(self, cmd: int = CMD_INIT) -> bytes:
        """构造请求体。

        ★ 字段 8 不是签名，是把 cmd 回显一次、内层装分页参数。
        ★ 没有任何 token / auth_type 字段——身份完全靠 cookie。
        """
        s = self.session
        fp = {
            "session_aid": "6383",
            "session_did": "0",
            "app_name": "douyin_pc",
            "priority_region": "cn",
            "user_agent": s.user_agent,
            "cookie_enabled": "true",
            "browser_language": "zh-CN",
            "browser_platform": "Win32",
            "browser_name": "Mozilla",
            "browser_version": (
                s.user_agent[len("Mozilla/"):] if s.user_agent.startswith("Mozilla/")
                else s.user_agent
            ),
            "browser_online": "true",
            "screen_width": str(s.screen_width),
            "screen_height": str(s.screen_height),
            "referer": "",
            "timezone_name": "Asia/Shanghai",
            "deviceId": "0",
            "is-retry": "0",
        }
        inner = encode_fields([(2, 0)])
        f8 = encode_fields([(cmd, inner)])

        pairs = [
            (1, cmd),
            (2, 10001),
            (3, SDK_VERSION),
            (4, b""),
            (5, 3),
            (6, 1),
            (7, BUILD_ID),
            (8, f8),
            (9, "0"),
            (11, "douyin_pc"),
            (14, "360000"),
        ]
        pairs += [(15, [(1, k), (2, v)]) for k, v in fp.items()]
        pairs += [(18, 1), (21, "douyin_web"), (22, "web_sdk")]
        return encode_fields(pairs)

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.session.user_agent,
            "Accept": "application/x-protobuf",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Content-Type": "application/x-protobuf",
            "Referer": "https://www.douyin.com/",
            "Origin": "https://www.douyin.com",
            "sec-ch-ua-platform": '"Windows"',
            "sec-ch-ua-mobile": "?0",
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-site",
            "Cookie": self.session.cookie_header,
        }

    def _post(self, path: str, body: bytes) -> bytes:
        import time

        gap = time.time() - self._last
        if gap < self.request_delay:
            time.sleep(self.request_delay - gap)
        self._last = time.time()

        req = urllib.request.Request(
            IM_BASE + path, data=body, headers=self._headers(), method="POST",
        )
        # ★ 必须绕过系统代理：环境里的 HTTP(S)_PROXY 会让请求打到代理上。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=self.timeout) as resp:
            return resp.read()

    # ------------------------------------------------ 公开方法

    def fetch_conversations(self) -> list[Conversation]:
        """拉会话列表（含每个会话最近一页消息）。"""
        raw = self._post(INIT_PATH, self._build_body())
        return parse_conversations(raw, self_uid=self.session.uid)

    def fetch_groups(self) -> list[Conversation]:
        """只返回群聊。"""
        return [c for c in self.fetch_conversations() if c.is_group]


# ============================================================ 自测


def _main() -> None:
    import sys

    args = sys.argv[1:]
    if args and args[0] in ("-h", "--help"):
        print(__doc__)
        raise SystemExit(0)

    if args:
        # 兼容 dyclaw 的 auth_state 文件
        sess = Session.load(args[0])
    else:
        # 默认走本仓库 .env
        sess = session_from_env()
        sess.uid = fetch_uid_from_auth()

    print(f"账号 {sess.account_id}  uid={sess.uid}  cookie={len(sess.cookies)} 项")

    im = DouyinIM(sess)
    convs = im.fetch_conversations()
    groups = [c for c in convs if c.is_group]
    print(f"\n会话 {len(convs)} 个，其中群聊 {len(groups)} 个\n")

    for g in groups:
        senders = {m.sender_uid for m in g.messages if m.sender_uid}
        readable = [m for m in g.messages if m.text]
        print(f"群 {g.conversation_id}")
        print(f"   {len(g.messages)} 条消息 / {len(senders)} 个发言人 / "
              f"{len(readable)} 条有正文 / 最近 {g.last_message_time_str}")
        for m in readable[-3:]:
            who = "我" if m.is_self else f"uid{m.sender_uid}"
            print(f"   [{who}] {m.time_str} {m.kind:6s} {m.text[:40]}")
        print()


if __name__ == "__main__":
    _main()
