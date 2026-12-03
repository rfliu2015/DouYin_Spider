#!/usr/bin/env python
# coding=utf-8
"""把文字/图片投递到 Telegram 与企业微信群（CLI）。

实现已下沉到 :mod:`dyspider.delivery`；本文件保留：
  1. CLI 入口——定时任务按 ``python scripts/notify.py --text "..."`` 直调，
     路径和参数不能变；
  2. 名字转出——``scripts/daily_pick.py`` 等仍写 ``from scripts.notify import
     send_images``，这些名字继续可用。

凭据来自 .env（已 gitignore）：TG_BOT_TOKEN / TG_CHAT_ID / WECOM_KEY。

用法：
    python scripts/notify.py --text "分析结果..."
    python scripts/notify.py --file out.md
    python scripts/notify.py --stdin
    python scripts/notify.py --ping
    python scripts/notify.py --channel wecom --text "..."   # 只发企业微信
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dyspider.delivery import (  # noqa: E402,F401  (转出给既有 import 用)
    MAX_TEXT,
    WECOM_MAX_BYTES_MARKDOWN,
    WECOM_MAX_BYTES_TEXT,
    WECOM_MAX_IMAGE_BYTES,
    WECOM_SEND_INTERVAL,
    send_images,
    send_text,
    send_via_bot_api,
    send_wecom_images,
    send_wecom_text,
)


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
