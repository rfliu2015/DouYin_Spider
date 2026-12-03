#!/usr/bin/env python
# coding=utf-8
"""把文字结果投递到 Telegram（直接打 Telegram Bot API）。

为什么要这个脚本：DSH 定时任务发起的 turn，投递通道未必是用户想要的
聊天；本脚本用 .env 里指定的机器人（TG_BOT_TOKEN / TG_CHAT_ID）直接发，
不依赖 dsh-im 的会话绑定。

用法：
    python scripts/notify.py --text "分析结果..."
    echo "多行内容" | python scripts/notify.py --stdin
    python scripts/notify.py --ping      # 只测连通性
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 所有投递凭据与路由标识从 .env 读取（.env 已 gitignore，禁止入库）。
# 缺任一变量直接报错，避免静默用硬编码值或错误 token 发出去。
from dotenv import load_dotenv

_ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
load_dotenv(_ENV_FILE)

CHAT_ID = os.getenv("TG_CHAT_ID")
TOKEN = os.getenv("TG_BOT_TOKEN")

MAX_TEXT = 3800  # Telegram 单条上限 4096，留余量

# 企业微信群机器人（webhook）
WECOM_KEY = os.getenv("WECOM_KEY")
WECOM_SEND_URL = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WECOM_KEY}"
# 企微 markdown 单条上限 4096 字节、text 单条上限 2048 字节（都是字节不是字符）
WECOM_MAX_BYTES_MARKDOWN = 3900
WECOM_MAX_BYTES_TEXT = 1900
# 图片消息原文件上限 2MB，压到 1.9MB 以内
WECOM_MAX_IMAGE_BYTES = 1_900_000
# 同一个 webhook 限 20 条/分钟，批量发图时留出间隔
WECOM_SEND_INTERVAL = 3.2


def send_via_bot_api(text, fmt="plain"):
    """直接打 Telegram Bot API（唯一 Telegram 文字通道）。

    fmt="markdown" 时走 sendRichMessage（服务端解析 Markdown，引用块/粗体
    都能渲染）；失败或不支持则退回纯文本 sendMessage。
    纯文本用 sendMessage，不需要任何 parse_mode。
    """
    import requests

    base = f"https://api.telegram.org/bot{TOKEN}"

    if fmt == "markdown":
        # rich_message 只收 markdown 源码；行首 > 保持原样交由服务端解析
        resp = requests.post(
            f"{base}/sendRichMessage",
            json={"chat_id": CHAT_ID, "rich_message": {"markdown": text}},
            timeout=30,
        )
        try:
            if resp.ok and resp.json().get("ok"):
                return True, resp.text[:200]
        except Exception:  # noqa: BLE001
            pass
        # 富文本失败 → 纯文本兜底（不丢消息）
        detail_rich = resp.text[:160]

        resp2 = requests.post(
            f"{base}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text,
                  "disable_web_page_preview": True},
            timeout=30,
        )
        try:
            ok = resp2.ok and resp2.json().get("ok")
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            return True, f"rich 失败已退回纯文本: {detail_rich}"
        return False, f"rich: {detail_rich} | plain: {resp2.text[:160]}"

    resp = requests.post(
        f"{base}/sendMessage",
        json={"chat_id": CHAT_ID, "text": text,
              "disable_web_page_preview": True},
        timeout=30,
    )
    try:
        ok = resp.ok and resp.json().get("ok")
    except Exception:  # noqa: BLE001
        ok = False
    return bool(ok), resp.text[:200]


def send_text(text, fmt="markdown"):
    text = (text or "").strip()
    if not text:
        return False, "内容为空"
    # 超长按段落切块
    chunks = []
    while text:
        if len(text) <= MAX_TEXT:
            chunks.append(text)
            break
        cut = text.rfind("\n", 0, MAX_TEXT)
        if cut < MAX_TEXT // 2:
            cut = MAX_TEXT
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    for i, chunk in enumerate(chunks, 1):
        prefix = f"({i}/{len(chunks)})\n" if len(chunks) > 1 else ""
        ok, detail = send_via_bot_api(prefix + chunk, fmt)
        if not ok:
            return False, detail
    return True, f"已发送 {len(chunks)} 条"


# ---------------- 企业微信群机器人 ----------------

def _wecom_post(payload):
    import requests

    try:
        resp = requests.post(WECOM_SEND_URL, json=payload, timeout=30)
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        return False, f"HTTP {resp.status_code}: {resp.text[:160]}"
    # 企微出错也回 200，必须看 errcode
    if data.get("errcode") == 0:
        return True, "ok"
    return False, f"errcode={data.get('errcode')} {data.get('errmsg')}"


def _split_by_bytes(text, limit):
    """按 UTF-8 字节切块：企微 markdown 上限算的是字节数，不是字符数。"""
    chunks, cur = [], ""
    for line in text.split("\n"):
        cand = f"{cur}\n{line}" if cur else line
        if len(cand.encode("utf-8")) <= limit:
            cur = cand
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        while len(line.encode("utf-8")) > limit:
            lo, hi = 1, len(line)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if len(line[:mid].encode("utf-8")) <= limit:
                    lo = mid
                else:
                    hi = mid - 1
            chunks.append(line[:lo])
            line = line[lo:]
        cur = line
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def send_wecom_text(text, fmt="markdown"):
    text = (text or "").strip()
    if not text:
        return False, "内容为空"
    limit = WECOM_MAX_BYTES_MARKDOWN if fmt == "markdown" else WECOM_MAX_BYTES_TEXT
    chunks = _split_by_bytes(text, limit)
    for i, chunk in enumerate(chunks, 1):
        prefix = f"({i}/{len(chunks)})\n" if len(chunks) > 1 else ""
        if fmt == "markdown":
            payload = {"msgtype": "markdown", "markdown": {"content": prefix + chunk}}
        else:
            payload = {"msgtype": "text", "text": {"content": prefix + chunk}}
        ok, detail = _wecom_post(payload)
        if not ok:
            return False, f"第 {i}/{len(chunks)} 条失败: {detail}"
        if i < len(chunks):
            time.sleep(WECOM_SEND_INTERVAL)
    return True, f"已发送 {len(chunks)} 条"


def _wecom_image_bytes(path):
    """企微图片消息原文件上限 2MB，超了就降质缩小（不回写原图）。"""
    raw = open(path, "rb").read()
    if len(raw) <= WECOM_MAX_IMAGE_BYTES:
        return raw
    import io

    from PIL import Image

    with Image.open(io.BytesIO(raw)) as im:
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        for scale in (1.0, 0.8, 0.65, 0.5):
            frame = im
            if scale < 1.0:
                frame = im.resize(
                    (max(1, int(im.width * scale)), max(1, int(im.height * scale))),
                    Image.LANCZOS,
                )
            for quality in (88, 78, 68, 55):
                buf = io.BytesIO()
                frame.save(buf, "JPEG", quality=quality, optimize=True)
                if buf.tell() <= WECOM_MAX_IMAGE_BYTES:
                    return buf.getvalue()
    return b""


def send_wecom_images(paths, caption=""):
    import base64
    import hashlib

    sent, errors = [], []
    cap = (caption or "").strip()
    if cap:
        ok, detail = send_wecom_text(cap, "text")
        if not ok:
            errors.append(f"说明文字: {detail}")
    for p in paths:
        if not os.path.exists(p):
            errors.append(f"{p} 不存在")
            continue
        try:
            raw = _wecom_image_bytes(p)
            if not raw:
                errors.append(f"{os.path.basename(p)}: 压缩后仍超 2MB")
                continue
            if sent:
                time.sleep(WECOM_SEND_INTERVAL)
            ok, detail = _wecom_post({
                "msgtype": "image",
                "image": {
                    "base64": base64.b64encode(raw).decode(),
                    "md5": hashlib.md5(raw).hexdigest(),
                },
            })
            if ok:
                sent.append(p)
            else:
                errors.append(f"{os.path.basename(p)}: {detail}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{os.path.basename(p)}: {type(e).__name__}: {e}")
    return sent, errors


def send_images(paths, caption=""):
    """图片走 Bot API：一个作品的多张图合成**一条**媒体组消息。

    以前用循环 sendPhoto，N 张图就是 N 条消息，刷屏且 caption 只挂在首图。
    现在改用 sendMediaGroup：把最多 10 张放进同一条，caption 挂在首图。
    超过 10 张自动分组（Telegram 单组上限 10）。

    返回结构不变 (sent, errors)，调用方无需改动。
    """
    import requests

    valid = [p for p in paths if os.path.exists(p)]
    errors = [f"{p} 不存在" for p in paths if not os.path.exists(p)]
    if not valid:
        return [], errors

    # sendMediaGroup 的 caption 上限是 1024 字符（不是 4096）
    cap = (caption or "").strip()[:1024]
    sent = []

    for start in range(0, len(valid), 10):
        batch = valid[start:start + 10]
        media, files, handles = [], {}, []
        for idx, p in enumerate(batch):
            key = f"file{idx}"
            item = {"type": "photo", "media": f"attach://{key}"}
            if idx == 0 and cap:
                item["caption"] = cap
            media.append(item)
        try:
            for idx, p in enumerate(batch):
                h = open(p, "rb")
                handles.append(h)
                files[f"file{idx}"] = h
            resp = requests.post(
                f"https://api.telegram.org/bot{TOKEN}/sendMediaGroup",
                data={"chat_id": CHAT_ID, "media": json.dumps(media, ensure_ascii=False)},
                files=files,
                timeout=120,
            )
            data = resp.json() if resp.ok else {}
            if data.get("ok"):
                sent.extend(batch)
            else:
                errors.append(f"媒体组({len(batch)}张)发送失败: {resp.text[:160]}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"媒体组({len(batch)}张)异常: {type(e).__name__}: {e}")
        finally:
            for h in handles:
                h.close()
    return sent, errors


def main(argv=None):
    ap = argparse.ArgumentParser(description="投递文字到 Telegram / 企业微信群")
    ap.add_argument("--text")
    ap.add_argument("--file")
    ap.add_argument("--stdin", action="store_true")
    ap.add_argument("--ping", action="store_true")
    ap.add_argument("--format", default="markdown", choices=["plain", "markdown"])
    ap.add_argument("--channel", default="both",
                    choices=["both", "telegram", "wecom"],
                    help="投递到哪些渠道，默认两边都发")
    ap.add_argument("--image", action="append", default=None,
                    help="附带图片路径（可多次），只有 wecom 支持")
    ap.add_argument("--caption", default="", help="图片前的说明文字")
    args = ap.parse_args(argv)

    if args.ping:
        text = "[连通性测试] notify.py 投递链路正常。"
    elif args.stdin:
        text = sys.stdin.read()
    elif args.file:
        with open(args.file, encoding="utf-8") as f:
            text = f.read()
    else:
        text = args.text or ""

    result = {}

    # ping 走 plain，避免 markdown 解析报错
    if args.ping:
        if args.channel in ("both", "telegram"):
            ok, detail = send_via_bot_api(text)
            result["telegram"] = {"ok": ok, "detail": detail}
        if args.channel in ("both", "wecom"):
            ok, detail = send_wecom_text(text, "plain")
            result["wecom"] = {"ok": ok, "detail": detail}
    else:
        if text:
            if args.channel in ("both", "telegram"):
                ok, detail = send_text(text, args.format)
                result["telegram"] = {"ok": ok, "detail": detail}
            if args.channel in ("both", "wecom"):
                ok, detail = send_wecom_text(text, args.format)
                result["wecom"] = {"ok": ok, "detail": detail}
        if args.image:
            sent, errs = send_wecom_images(args.image, args.caption)
            result["wecom_images"] = {
                "ok": not errs,
                "sent": [os.path.basename(p) for p in sent],
                "errors": errs,
            }

    if not result:
        result = {"error": "无可投递内容"}

    ok = all(bool(v.get("ok")) for v in result.values()) and "error" not in result
    print(json.dumps({"ok": ok, "result": result}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
