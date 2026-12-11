# -*- coding: utf-8 -*-
"""投递通道：Telegram Bot API 与企业微信群机器人。

原先这些逻辑都堆在 ``scripts/notify.py`` 里：它既是 CLI（被定时任务
``python scripts/notify.py --text "..."`` 直调），又被其它脚本 ``import``
拿发送函数。现在把实现搬到这里，``scripts/notify.py`` 保留 CLI + 转出
这几个名字，对外契约不变。

凭据全部来自 .env（已 gitignore）：
    TG_BOT_TOKEN / TG_CHAT_ID / WECOM_KEY

两个通道的硬限制（实测 + 官方文档，改之前先看）：
    Telegram   单条文本 4096，这里留余量取 3800
    企微 markdown 单条 4096 **字节**（不是字符），text 单条 2048 字节
    企微图片   单张 base64 前 ≤ 2MB；image 类型**一条只能一张图**
    企微频率   每个机器人 20 条/分钟
"""
import json
import os
import time

from dyspider import ROOT

MAX_TEXT = 3800          # Telegram 单条上限 4096，留余量
WECOM_MAX_BYTES_MARKDOWN = 3900
WECOM_MAX_BYTES_TEXT = 1900
WECOM_MAX_IMAGE_BYTES = 1_900_000
WECOM_SEND_INTERVAL = 3.2

# 邮件出口：配置在 config/email.json，主题 = 日期(周几) + 午评/收评 + 博主。
# 与 Telegram/企业微信并存，不删改原有通道。
EMAIL_CONFIG = os.path.join(ROOT, "config", "email.json")


def _load_env():
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))


_load_env()

TG_CHAT_ID = os.getenv("TG_CHAT_ID")
TG_TOKEN = os.getenv("TG_BOT_TOKEN")
WECOM_KEY = os.getenv("WECOM_KEY")
WECOM_SEND_URL = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WECOM_KEY}"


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
        # 单行本身就超限时按字节硬切
        while len(line.encode("utf-8")) > limit:
            cut = limit
            while len(line[:cut].encode("utf-8")) > limit:
                cut -= 1
            chunks.append(line[:cut])
            line = line[cut:]
        cur = line
    if cur:
        chunks.append(cur)
    return chunks or [text]


# ---------------------------------------------------------------- Telegram
def send_via_bot_api(text, fmt="plain"):
    """直接打 Telegram Bot API。

    fmt="markdown" 时走 sendRichMessage（服务端解析 Markdown），失败或不支持
    则退回纯文本 sendMessage——不丢消息。
    """
    import requests

    base = f"https://api.telegram.org/bot{TG_TOKEN}"

    if fmt == "markdown":
        resp = requests.post(
            f"{base}/sendRichMessage",
            json={"chat_id": TG_CHAT_ID, "rich_message": {"markdown": text}},
            timeout=30,
        )
        try:
            if resp.ok and resp.json().get("ok"):
                return True, resp.text[:200]
        except Exception:  # noqa: BLE001
            pass
        detail_rich = resp.text[:160]

        resp2 = requests.post(
            f"{base}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": text,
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
        json={"chat_id": TG_CHAT_ID, "text": text,
              "disable_web_page_preview": True},
        timeout=30,
    )
    try:
        ok = resp.ok and resp.json().get("ok")
    except Exception:  # noqa: BLE001
        ok = False
    return bool(ok), resp.text[:200]


def send_text(text, fmt="markdown"):
    """发文本，超长自动切块。返回 (ok, detail)。"""
    text = (text or "").strip()
    if not text:
        return False, "内容为空"
    chunks = _split_by_bytes(text, MAX_TEXT)
    for i, chunk in enumerate(chunks, 1):
        prefix = f"({i}/{len(chunks)})\n" if len(chunks) > 1 else ""
        ok, detail = send_via_bot_api(prefix + chunk, fmt)
        if not ok:
            return False, detail
    return True, f"已发送 {len(chunks)} 条"


def send_images(paths, caption=""):
    """图片走 Bot API：一个作品的多张图合成**一条**媒体组消息。

    以前用循环 sendPhoto，N 张图就是 N 条消息，刷屏且 caption 只挂在首图。
    现在改用 sendMediaGroup：把最多 10 张放进同一条，caption 挂在首图。
    超过 10 张自动分组（Telegram 单组上限 10）。

    返回结构不变 (sent, errors)，调用方无需改动。
    """
    import json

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
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMediaGroup",
                data={"chat_id": TG_CHAT_ID,
                      "media": json.dumps(media, ensure_ascii=False)},
                files=files,
                timeout=120,
            )
            data = resp.json() if resp.ok else {}
            if data.get("ok"):
                sent.extend(batch)
            else:
                errors.append(f"媒体组({len(batch)}张)发送失败: {resp.text[:160]}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"媒体组发送异常: {type(e).__name__}: {e}")
        finally:
            for h in handles:
                try:
                    h.close()
                except Exception:  # noqa: BLE001
                    pass
    return sent, errors


# ---------------------------------------------------------------- 邮件
def _email_config():
    with open(EMAIL_CONFIG, encoding="utf-8") as f:
        cfg = json.load(f)
    for key in ("smtp_host", "smtp_port", "sender", "auth_code", "recipient"):
        if not cfg.get(key):
            raise ValueError(f"config/email.json 缺少 {key}")
    return cfg


def _email_session(path):
    """从稿件文件名判定 午评 / 收评/复盘。"""
    base = os.path.basename(path)
    if "午评" in base:
        return "午评"
    if any(k in base for k in ("复盘", "表格", "收评")):
        return "收评"
    return "复盘"


def _email_author(path):
    """从作品目录的 meta.json/info.json 读 author；读不到回退『未知博主』。"""
    work_dir = os.path.dirname(path)
    for name in ("meta.json", "info.json"):
        p = os.path.join(work_dir, name)
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    info = json.load(f)
                author = (info.get("nickname") or info.get("author") or "").strip()
                if author:
                    return author
            except Exception:  # noqa: BLE001
                pass
    return "未知博主"


def _email_date(path):
    """优先取 meta.json 的 created_at，否则从目录名里的 YYYY-MM-DD 取。"""
    import re
    from datetime import datetime

    work_dir = os.path.dirname(path)
    for name in ("meta.json", "info.json"):
        p = os.path.join(work_dir, name)
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    info = json.load(f)
                m = re.match(r"(\d{4}-\d{2}-\d{2})", str(info.get("created_at") or ""))
                if m:
                    return m.group(1)
            except Exception:  # noqa: BLE001
                pass
    m = re.search(r"(\d{4}-\d{2}-\d{2})", os.path.normpath(path).replace("\\", "/"))
    return m.group(1) if m else datetime.now().strftime("%Y-%m-%d")


def email_subject(path):
    """邮件主题：日期（周几） 午评/收评 - 博主（模板见 config/email.json）。"""
    from datetime import datetime

    cfg = _email_config()
    date_str = _email_date(path)
    try:
        wd = datetime.strptime(date_str, "%Y-%m-%d").weekday()
        date_with_weekday = "%s（周%s）" % (date_str, "一二三四五六日"[wd])
    except Exception:  # noqa: BLE001
        date_with_weekday = date_str
    template = cfg.get("subject_template", "{date_with_weekday} {session} - {author}")
    return template.format(
        date=date_str,
        date_with_weekday=date_with_weekday,
        session=_email_session(path),
        author=_email_author(path),
    )


def _smtp_send(text, subject, cfg):
    import smtplib
    from email.header import Header
    from email.mime.text import MIMEText
    from email.utils import formataddr

    text = (text or "").strip()
    if not text:
        return False, "内容为空"
    msg = MIMEText(text, "plain", "utf-8")
    msg["From"] = formataddr((str(Header("DouYin Spider", "utf-8")), cfg["sender"]))
    msg["To"] = cfg["recipient"]
    msg["Subject"] = Header(subject, "utf-8")
    host, port = cfg["smtp_host"], int(cfg["smtp_port"])
    try:
        if cfg.get("smtp_ssl", True):
            server = smtplib.SMTP_SSL(host, port, timeout=60)
        else:
            server = smtplib.SMTP(host, port, timeout=60)
            server.starttls()
        with server:
            server.login(cfg["sender"], cfg["auth_code"])
            server.sendmail(cfg["sender"], [cfg["recipient"]], msg.as_string())
        return True, "ok"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def send_email(text, fmt="markdown", subject=None):
    """把正文作为邮件发出。subject 为空时用固定主题（纯文本投递）。"""
    return _smtp_send(text, subject or "抖音成稿", _email_config())


def send_email_file(path, subject=None):
    """把稿件文件作为邮件发出，主题按文件路径组装（日期+午评/收评+博主）。"""
    cfg = _email_config()
    with open(path, encoding="utf-8") as f:
        body = f.read()
    return _smtp_send(body, subject or email_subject(path), cfg)


def find_work_images(doc_path):
    """找稿件所在作品目录里的图片（image_N.* / cover.* / 常见图片扩展名）。

    采集脚本把图片下在 work_dir 下（见 utils/data_util.py 的 image_N），
    稿件（午评.md / 表格.md / 复盘文字稿-修正版.md）也落在同一目录。
    按文件名排序，保证 image_2 排在 image_10 前面的自然顺序用数字排。
    """
    import re

    d = os.path.dirname(os.path.abspath(doc_path))
    if not os.path.isdir(d):
        return []
    exts = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
    found = []
    for name in os.listdir(d):
        stem, ext = os.path.splitext(name)
        if ext.lower() not in exts:
            continue
        # 只收作品图，不收无关图片（archive 截图等）；采集脚本命名 image_N / cover
        if not (re.match(r"^image_\d+$", stem) or stem == "cover"):
            continue
        p = os.path.join(d, name)
        if os.path.getsize(p) > 20 * 1024 * 1024:  # 单图 20MB 上限，太大跳过
            continue
        found.append(p)

    def key(p):
        m = re.search(r"image_(\d+)", os.path.basename(p))
        return (0, int(m.group(1))) if m else (1, os.path.basename(p))

    return sorted(found, key=key)


def send_email_with_images(text, images, subject, cfg=None):
    """发一封正文 + 内嵌图片的邮件（multipart/related）。

    图片以 Content-ID 内嵌，正文末尾追加 <img src="cid:...">，
    收件人打开邮件即可看到图，无需手动点附件。
    单封邮件图片总大小上限 25MB，超限的图片跳过并在正文末尾注明。
    """
    import smtplib
    from email.header import Header
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formataddr

    cfg = cfg or _email_config()
    text = (text or "").strip()
    images = images or []
    if not text and not images:
        return False, "内容为空"

    msg = MIMEMultipart("related")
    msg["From"] = formataddr((str(Header("DouYin Spider", "utf-8")), cfg["sender"]))
    msg["To"] = cfg["recipient"]
    msg["Subject"] = Header(subject, "utf-8")

    cids, skipped, total = [], [], 0
    MAX_TOTAL = 25 * 1024 * 1024
    for p in images:
        if not os.path.exists(p):
            skipped.append(f"{os.path.basename(p)} 不存在")
            continue
        size = os.path.getsize(p)
        if total + size > MAX_TOTAL:
            skipped.append(f"{os.path.basename(p)} 超出邮件总大小限制")
            continue
        total += size
        cid = "img%d" % (len(cids) + 1)
        try:
            with open(p, "rb") as f:
                img = MIMEImage(f.read())
            img.add_header("Content-ID", f"<{cid}>")
            img.add_header("Content-Disposition", "inline",
                           filename=os.path.basename(p))
            msg.attach(img)
            cids.append(cid)
        except Exception as e:  # noqa: BLE001
            skipped.append(f"{os.path.basename(p)}: {type(e).__name__}: {e}")

    # 正文：原文（纯文本转 HTML 段落）+ 内嵌图片标签
    import html

    body_html = "<br>".join(html.escape(line) for line in text.splitlines())
    for cid in cids:
        body_html += f'<br><img src="cid:{cid}" style="max-width:100%;">'
    if skipped:
        body_html += "<br><p style='color:gray;'>（图片未附：" + html.escape("；".join(skipped)) + "）</p>"
    msg.attach(MIMEText(body_html, "html", "utf-8"))

    host, port = cfg["smtp_host"], int(cfg["smtp_port"])
    try:
        if cfg.get("smtp_ssl", True):
            server = smtplib.SMTP_SSL(host, port, timeout=60)
        else:
            server = smtplib.SMTP(host, port, timeout=60)
            server.starttls()
        with server:
            server.login(cfg["sender"], cfg["auth_code"])
            server.sendmail(cfg["sender"], [cfg["recipient"]], msg.as_string())
        return True, f"ok（内嵌图片 {len(cids)} 张）"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def send_email_file_with_images(path, images=None, subject=None):
    """发稿件正文 + 图片：未显式给 images 时自动找稿件同目录的作品图。"""
    cfg = _email_config()
    with open(path, encoding="utf-8") as f:
        body = f.read()
    imgs = images if images is not None else find_work_images(path)
    return send_email_with_images(body, imgs, subject or email_subject(path), cfg)


# ---------------------------------------------------------------- 企业微信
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
    """企微图片。注意 image 类型一条只能一张，多张只能分条发。

    因此这里逐张 post（与 Telegram 的 sendMediaGroup 不同）：
    官方 payload 只有 base64 + md5 两个标量，没有数组可用。
    """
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
