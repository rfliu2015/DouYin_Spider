#!/usr/bin/env python
# coding=utf-8
"""用 LLM 给群消息批量提炼内容小标题。

服务商固定用 Ark（火山方舟，ARK_* 环境变量），OpenAI 兼容的
chat/completions，和 utils/topic_classifier.py 同一套配置，但不用
LongCat——用户指定直接用 Ark。

失败一律返回空 {}：调用方走"时间格式"兜底，绝不阻断推送。
"""
from __future__ import annotations

import json
import os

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


def _ark_config():
    """Ark 服务商配置：base_url, model, api_key。

    环境变量没加载时自动读项目根目录的 .env，保证任何调用方都能直接用。
    """
    if not (os.getenv("ARK_API_KEY") or "").strip():
        try:
            from dotenv import load_dotenv
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            load_dotenv(os.path.join(root, ".env"))
        except Exception:  # noqa: BLE001
            pass
    return (os.getenv("ARK_BASE_URL"), os.getenv("ARK_MODEL"),
            os.getenv("ARK_API_KEY"))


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

    只走 Ark；失败返回 {}，调用方走时间格式兜底、不阻断推送。
    """
    texts = [t for t in (texts or []) if t]
    if not texts:
        return {}
    base_url, model, api_key = _ark_config()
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
    except Exception:  # noqa: BLE001
        return {}
