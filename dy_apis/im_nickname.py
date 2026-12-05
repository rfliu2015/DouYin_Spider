#!/usr/bin/env python
# coding=utf-8
""":func:`query_nicknames` —— 按 sec_uid 批量查抖音用户昵称。

接口来自 yunsur/douyin-mcp 的实测抓包（`im_core.go: IMUserInfo`）：

    POST https://www-hj.douyin.com/aweme/v1/web/im/user/info/
    form: sec_user_ids=["<sec_uid>", ...]
    query: 平台块 + web_id + verify_fp + msToken + a_bogus

这是 IM 面板自己的接口，**不需要** ``user/profile/other`` 那套
bd-ticket-guard 强校验（本项目实测那成功率 0/8）；复用项目现成的
a_bogus 签名栈即可，2026-12-05 实测 status_code=0、返回 nickname。

调用方负责缓存与「只对发言过的人查一次」的节流；本模块只做一次网络请求。
"""
import json

import requests

from utils.dy_util import splice_url

API = "https://www-hj.douyin.com/aweme/v1/web/im/user/info/"
REFER = "https://www.douyin.com/friend"


def query_nicknames(auth, sec_uids, timeout=20):
    """按 sec_uid 列表查昵称，返回 ``{sec_uid: nickname}``。

    - 只发一次请求，sec_uids 顺序即返回顺序（服务端按 uid 对应）。
    - 任何异常/风控/空响应都返回 {} —— 调用方回退 uid，不影响推送主流程。
    - sec_uids 为空直接返回 {}。
    """
    sec_uids = [s for s in (sec_uids or []) if s]
    if not sec_uids:
        return {}

    # 延迟导入，避免 builder.auth ↔ dy_apis.douyin_api 循环导入
    from builder.params import Params
    from builder.header import HeaderBuilder, HeaderType

    try:
        headers = HeaderBuilder.build(HeaderType.FORM)
        headers.set_referer(REFER)
        headers.set_header("origin", "https://www.douyin.com")

        p = Params()
        p.with_platform("50")
        p.with_web_id(auth, REFER)
        p.with_verify_fp(auth)
        p.add_param("msToken", auth.msToken)

        data = {"sec_user_ids": json.dumps(sec_uids, separators=(",", ":"))}
        p.with_a_bogus(data)
        url = API + "?" + splice_url(p.get())

        resp = requests.post(url, headers=headers.get(), cookies=auth.cookie,
                             data=data, verify=False, timeout=timeout)
        if not resp.content:
            return {}
        payload = resp.json()
        if payload.get("status_code") != 0:
            return {}
        out = {}
        for user in payload.get("data") or []:
            sec = user.get("sec_uid") or ""
            nick = user.get("nickname") or ""
            if sec and nick:
                out[sec] = nick
        return out
    except Exception:  # noqa: BLE001
        return {}
