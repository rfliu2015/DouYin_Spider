#!/usr/bin/env python
# coding=utf-8
"""把文字/图片投递到 Telegram / 企业微信 / 邮箱（CLI）。

实现已下沉到 :mod:`dyspider.delivery`；本文件保留 CLI 入口——定时任务按
``python scripts/notify.py --text "..."`` 直调，路径和参数不能变。
本 CLI 用到的投递函数从 delivery 导入；push_im.py 也从这里转出 send_text /
send_wecom_text / send_wecom_images。其余未用的名字不再转出。

凭据来自 .env（已 gitignore）与 config/email.json：
    TG_BOT_TOKEN / TG_CHAT_ID / WECOM_KEY；邮件配置见 config/email.json。

渠道选择（--channel）：
    **``--channel`` 可重复传，表示同时投递多个渠道**；不再有 ``both`` 这种
    指代不明的取值。例：

        python scripts/notify.py --text "分析结果..."
        python scripts/notify.py --file out.md --channel email
        python scripts/notify.py --file out.md --channel telegram --channel email
        python scripts/notify.py --channel wecom --text "..."   # 只发企业微信

    未指定时默认 ``email``（不再隐含第二个渠道）。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dyspider.delivery import (  # noqa: E402  (send_* 供本 CLI 与 push_im.py 转出用)
    send_text,
    send_via_bot_api,
    send_wecom_images,
    send_wecom_text,
    send_email,
    send_email_with_images,
    send_email_file_with_images,
)

CHANNEL_CHOICES = ("telegram", "wecom", "email")


def _send_email(text, fmt, args, subject=None):
    """--file 时按稿件路径组装主题并附同目录作品图；--text/--stdin 用固定主题。

    图片与正文统一走 email：--file 自动内嵌稿件目录里的图片；
    --image 显式指定的图片在内嵌邮件里也一并带上。
    """
    if args.file:
        imgs = list(args.image or [])
        if not imgs:
            # 未显式 --image 时，用稿件同目录的作品图（采集脚本下载的图片）
            return send_email_file_with_images(args.file)
        return send_email_file_with_images(args.file, images=imgs)
    return send_email_with_images(
        text, args.image or [], subject=subject or "抖音成稿")


def main(argv=None):
    ap = argparse.ArgumentParser(description="投递文字到 Telegram / 企业微信 / 邮箱")
    ap.add_argument("--text")
    ap.add_argument("--file")
    ap.add_argument("--stdin", action="store_true")
    ap.add_argument("--ping", action="store_true")
    ap.add_argument("--format", default="markdown", choices=["plain", "markdown"])
    ap.add_argument("--channel", action="append", choices=CHANNEL_CHOICES,
                    default=None,
                    help="投递渠道，可重复传以同时发多个（如 --channel telegram "
                         "--channel email）；默认 email")
    ap.add_argument("--image", action="append", default=None,
                    help="附带图片路径（可多次），只有 wecom 支持")
    ap.add_argument("--caption", default="", help="图片前的说明文字")
    ap.add_argument("--banner", default=None,
                    help="正文之前单独发一条隔断消息（用于区分不同博主）")
    args = ap.parse_args(argv)

    # 渠道：未指定时默认 email（单值），显式指定时可多个。
    # set 去重，避免重复传同一个渠道导致重复发送。
    selected = set(args.channel or ["email"])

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

    # 隔断消息：单独一条，先于正文发出。
    # 为什么单独发而不是拼在正文开头：拼进去会跟正文连成一条，
    # 多个博主的稿子前后脚到达时仍然分不清边界；单独一条才有"分隔线"效果。
    # 发送失败不阻断正文——隔断是辅助信息，正文才是主体。
    if args.banner:
        banner_text = args.banner.strip()
        if banner_text:
            if "telegram" in selected:
                ok, detail = send_via_bot_api(banner_text, "plain")
                result["telegram_banner"] = {"ok": ok, "detail": detail}
            if "wecom" in selected:
                ok, detail = send_wecom_text(banner_text, "plain")
                result["wecom_banner"] = {"ok": ok, "detail": detail}

    # ping 走 plain，避免 markdown 解析报错
    if args.ping:
        if "telegram" in selected:
            ok, detail = send_via_bot_api(text)
            result["telegram"] = {"ok": ok, "detail": detail}
        if "wecom" in selected:
            ok, detail = send_wecom_text(text, "plain")
            result["wecom"] = {"ok": ok, "detail": detail}
        if "email" in selected:
            ok, detail = send_email(text, "plain",
                                    subject="[连通性测试] 邮件投递链路正常")
            result["email"] = {"ok": ok, "detail": detail}
    else:
        if text:
            if "telegram" in selected:
                ok, detail = send_text(text, args.format)
                result["telegram"] = {"ok": ok, "detail": detail}
            if "wecom" in selected:
                ok, detail = send_wecom_text(text, args.format)
                result["wecom"] = {"ok": ok, "detail": detail}
            if "email" in selected:
                ok, detail = _send_email(text, args.format, args,
                                         subject="抖音成稿")
                result["email"] = {"ok": ok, "detail": detail}
        if args.image and "wecom" in selected:
            # 图片只发给明确选中的 wecom；email 的图片已在 _send_email 里内嵌，
            # telegram 单独选中时不额外发图，避免图片与正文分到不同渠道。
            sent, errs = send_wecom_images(args.image, args.caption)
            result["wecom_images"] = {
                "ok": not errs,
                "sent": [os.path.basename(p) for p in sent],
                "errors": errs,
            }

    if not result:
        result = {"error": "无可投递内容"}

    # 隔断消息失败不算整体失败：正文发出去才是目的。
    # 但它的失败仍留在 result 里，方便排查。
    main_keys = [k for k in result if not k.endswith("_banner")]
    ok = (all(bool(result[k].get("ok")) for k in main_keys)
          and "error" not in result)
    print(json.dumps({"ok": ok, "result": result}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
