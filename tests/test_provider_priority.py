# -*- coding: utf-8 -*-
"""服务商优先级回归：LongCat 主力 / Ark 兜底。

历史背景：2026-10-30 LongCat 连续 402 配额耗尽，主力切到 Ark；
2026-11-06 该 key 恢复可用，主力切回 LongCat。这条测试防止日后
有人误把优先级改回去而不自知。
"""
import os
from unittest.mock import patch

from utils.topic_classifier import _resolve_provider

ENV = {
    "ARK_BASE_URL": "https://ark.example/api/v3",
    "ARK_MODEL": "deepseek-v4-1-flash-261017",
    "ARK_API_KEY": "ark-key",
    "LONGCAT_BASE_URL": "https://api.longcat.chat/openai/v1",
    "LONGCAT_MODEL": "LongCat-2.5-Preview",
    "LONGCAT_API_KEY": "longcat-key",
}


def test_longcat_is_primary_when_both_keys_present():
    with patch.dict(os.environ, ENV, clear=False):
        provider, base, model, key = _resolve_provider()
    assert provider == "LongCat"
    assert base == ENV["LONGCAT_BASE_URL"]
    assert model == ENV["LONGCAT_MODEL"]
    assert key == ENV["LONGCAT_API_KEY"]


def test_falls_back_to_ark_without_longcat_key():
    env = dict(ENV, LONGCAT_API_KEY="")
    with patch.dict(os.environ, env, clear=False):
        provider, base, model, key = _resolve_provider()
    assert provider == "Ark"
    assert key == "ark-key"


def test_both_missing_falls_through_to_empty_ark_config():
    """两个 key 都缺时落到 Ark 分支，由构造函数抛「缺少 api_key」。"""
    keys = {k: "" for k in ENV}
    with patch.dict(os.environ, keys, clear=False):
        provider, base, model, key = _resolve_provider()
    assert provider == "Ark"
    assert not key
