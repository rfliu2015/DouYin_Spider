#!/usr/bin/env python
# coding=utf-8
"""用 LLM 给群消息批量提炼内容小标题。

服务商优先用 Magpie 网关（配置 ``MAGPIE_API_KEY`` 或 ``MAGPIE_GATEWAY_KEY`` 时启用），
未配置 Magpie Key 时回退火山方舟 Ark（``ARK_*``）。两者都是 OpenAI 兼容的
chat/completions。Magpie 未显式指定地址/模型时默认本机网关
``http://127.0.0.1:3425/v1`` 和 ``workbuddy/deepseek-v4.1-flash``。

失败一律返回空 {}：调用方走"时间格式"兜底，绝不阻断推送。
"""
from __future__ import annotations

import json
import os
import sys

SYSTEM_PROMPT = """你是中文财经群消息的小标题生成器。
给每条消息起一个能概括核心内容的短标题，用于扫读时一眼看出这段讲什么。

要求：
- 每条标题不超过 16 个字，名词短语，不要完整句子。
- 抓住最有信息量的主题，如「gj队ETF持仓测算」「华为算力主线」「锂矿周期机会」。
- 不要写「关于」「分享」「个人观点」这类空话；不要带时间、人名。
- 标题要能区分不同消息——两条讲不同事的不能起一样的标题。

只输出 JSON，不要任何解释：
{"titles":[{"i":序号,"title":"标题文字"}]}
序号必须覆盖输入的每一条，不能多不能少。"""


def _llm_config():
    """当前生效的服务商配置：(name, base_url, model, api_key)。

    Magpie 优先：有 MAGPIE_API_KEY（或 MAGPIE_GATEWAY_KEY）即用 Magpie；
    否则回退 Ark。环境变量未加载时自动读项目根目录的 .env（不覆盖已有环境变量）。
    """
    try:
        from dotenv import load_dotenv
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        load_dotenv(os.path.join(root, ".env"), override=False)
    except Exception:  # noqa: BLE001
        pass

    magpie_key = (os.getenv("MAGPIE_API_KEY")
                  or os.getenv("MAGPIE_GATEWAY_KEY") or "").strip()
    if magpie_key:
        return (
            "Magpie",
            (os.getenv("MAGPIE_BASE_URL") or "http://127.0.0.1:3425/v1").strip(),
            (os.getenv("MAGPIE_MODEL") or "workbuddy/deepseek-v4.1-flash").strip(),
            magpie_key,
        )
    return (
        "Ark",
        os.getenv("ARK_BASE_URL"),
        os.getenv("ARK_MODEL"),
        os.getenv("ARK_API_KEY"),
    )


def _ark_config():
    """兼容旧调用的别名，返回 (base_url, model, api_key)。"""
    _, base_url, model, api_key = _llm_config()
    return base_url, model, api_key


def _extract_json(text):
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("```")[1] if "```" in s[3:] else s.strip("`")
        s = s.strip()
        if s.startswith("json"):
            s = s[4:].strip()
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型输出不含 JSON: %s" % s[:120])
    return json.loads(s[start:end + 1])


def summarize_titles(texts, timeout=120):
    """给一批文本起标题，返回 ``{序号(i): 标题}``。

    Magpie 优先、Ark 兜底；失败返回 {}，调用方走时间格式兜底、不阻断推送。
    """
    texts = [t for t in (texts or []) if t]
    if not texts:
        return {}
    _, base_url, model, api_key = _llm_config()
    if not (base_url and model and api_key):
        return {}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(
                [{"i": i, "t": t[:600]} for i, t in enumerate(texts)],
                ensure_ascii=False)},
        ],
        "temperature": 0,
        "max_tokens": 800,
    }
    try:
        import requests
        resp = requests.post(
            "%s/chat/completions" % base_url.rstrip("/"),
            headers={"Authorization": "Bearer %s" % api_key,
                     "Content-Type": "application/json"},
            json=payload, timeout=timeout,
        )
        if resp.status_code != 200:
            print(f"[msg_title] LLM HTTP {resp.status_code}，本次回退时间格式标题",
                  file=sys.stderr)
            return {}
        msg = resp.json()["choices"][0]["message"]
        # 推理模型把思考链放 reasoning_content，只读 content
        content = msg.get("content") or ""
        obj = _extract_json(content)
        out = {}
        for hit in obj.get("titles") or []:
            i = hit.get("i")
            title = (hit.get("title") or "").strip()
            if isinstance(i, int) and 0 <= i < len(texts) and title:
                out[i] = title[:24]
        return out
    except Exception as e:  # noqa: BLE001
        print(f"[msg_title] LLM 异常 {type(e).__name__}: {e}，本次回退时间格式标题",
              file=sys.stderr)
        return {}
