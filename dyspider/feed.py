# -*- coding: utf-8 -*-
"""作品拉取与图片下载。

原先 ``fetch_works`` / ``download_image`` 在三个采集脚本里各有一份拷贝
（``download_image`` 三份逐字相同，``fetch_works`` 只差返回值与日志文案）。
这里合并成一份，差异用参数表达：

    fetch_works(url, pages=3)            -> (auth, works)
    fetch_works(url, pages=3, with_auth=False) -> works

日志文案保留两套（``接口返回异常`` / ``接口异常``），因为上层定时任务按
stdout 抓错误行，改文案会让既有排查脚本失配。
"""
import io
import time

from dyspider import ROOT  # noqa: F401  (保持与包内其它模块一致的导入顺序)

#: 与各采集脚本原来写死的 UA 一致
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

#: 翻页间隔，太快会触发风控
PAGE_INTERVAL = 1.0


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def fetch_works(url, pages=3, with_auth=False, verbose="返回异常"):
    """拉取作者最近几页作品。

    :param url:       主页地址 https://www.douyin.com/user/<sec_uid>
    :param pages:     最多翻几页
    :param with_auth: True 返回 ``(auth, works)``，False 只返回 ``works``
    :param verbose:   接口异常时的日志用词，沿用各脚本原有措辞
    """
    from utils.common_util import load_env
    from dy_apis.douyin_api import DouyinAPI

    auth = load_env()
    works, cursor = [], "0"
    for _ in range(pages):
        res = DouyinAPI.get_user_work_info(auth, url, cursor)
        if res.get("status_code") not in (0, None):
            log(f"接口{verbose} status_code={res.get('status_code')} "
                f"msg={res.get('status_msg')}")
            break
        batch = res.get("aweme_list") or []
        works.extend(batch)
        if res.get("has_more") != 1:
            break
        cursor = str(res.get("max_cursor"))
        time.sleep(PAGE_INTERVAL)
    return (auth, works) if with_auth else works


def download_image(url_list, dest, ua=None, min_bytes=2048):
    """下载图片并统一重编码成 JPEG，返回是否成功。

    抖音图片 CDN 实际返回 webp，扩展名直接写 .jpg 会让下游
    （read_image、Telegram 预览）按扩展名解码失败，所以必须解码后重编码。

    逐个候选 URL 尝试；单个失败不影响下一个。体积过小的响应视为占位图跳过。
    """
    import requests
    from PIL import Image

    headers = {"User-Agent": ua or UA, "Referer": "https://www.douyin.com/"}
    for cand in url_list:
        try:
            resp = requests.get(cand, headers=headers, timeout=30)
            if not (resp.ok and len(resp.content) > min_bytes):
                continue
            with Image.open(io.BytesIO(resp.content)) as im:
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im.save(dest, "JPEG", quality=92)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False
