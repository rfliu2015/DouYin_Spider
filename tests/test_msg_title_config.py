# -*- coding: utf-8 -*-
"""msg_title 服务商选择（Magpie 优先 / Ark 兜底）单测。"""
import os

from dy_apis import msg_title


def _clear(monkeypatch):
    for k in ("MAGPIE_API_KEY", "MAGPIE_GATEWAY_KEY", "MAGPIE_BASE_URL",
              "MAGPIE_MODEL", "ARK_BASE_URL", "ARK_MODEL", "ARK_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    # 避免本仓库 .env 里的真实配置干扰断言
    monkeypatch.setattr(msg_title, "__file__", os.path.join(os.sep, "nonexistent", "dy_apis", "msg_title.py"))


def test_magpie_priority_and_defaults(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("ARK_API_KEY", "ark-key")
    monkeypatch.setenv("MAGPIE_API_KEY", "mg-key")
    name, base, model, key = msg_title._llm_config()
    assert name == "Magpie"
    assert base == "http://127.0.0.1:3425/v1"
    assert model == "workbuddy/deepseek-v4.1-flash"
    assert key == "mg-key"


def test_magpie_custom_url_and_gateway_key_fallback(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("MAGPIE_GATEWAY_KEY", "gw-key")
    monkeypatch.setenv("MAGPIE_BASE_URL", "http://127.0.0.1:13425/v1/")
    monkeypatch.setenv("MAGPIE_MODEL", "workbuddy/fast-model")
    assert msg_title._llm_config() == (
        "Magpie", "http://127.0.0.1:13425/v1/", "workbuddy/fast-model", "gw-key")


def test_fallback_to_ark_when_no_magpie_key(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("ARK_BASE_URL", "https://ark.example/v3")
    monkeypatch.setenv("ARK_MODEL", "ark-model")
    monkeypatch.setenv("ARK_API_KEY", "ark-key")
    assert msg_title._llm_config() == ("Ark", "https://ark.example/v3", "ark-model", "ark-key")


def test_summarize_titles_posts_to_magpie(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("MAGPIE_API_KEY", "mg-key")
    calls = {}

    class Resp:
        status_code = 200
        def json(self):
            return {"choices": [{"message": {"content": '{"titles":[{"i":0,"title":"测试标题"}]}'}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls["url"] = url
        calls["auth"] = headers["Authorization"]
        calls["model"] = json["model"]
        return Resp()

    import requests
    monkeypatch.setattr(requests, "post", fake_post)
    out = msg_title.summarize_titles(["这是一条测试群消息"])
    assert out == {0: "测试标题"}
    assert calls["url"] == "http://127.0.0.1:3425/v1/chat/completions"
    assert calls["auth"] == "Bearer mg-key"
    assert calls["model"] == "workbuddy/deepseek-v4.1-flash"



def test_summarize_titles_logs_stderr_on_failure(monkeypatch, capsys):
    _clear(monkeypatch)
    monkeypatch.setenv("MAGPIE_API_KEY", "mg-key")

    class Resp:
        status_code = 503
        def json(self):
            return {}

    import requests
    monkeypatch.setattr(requests, "post", lambda *a, **k: Resp())
    assert msg_title.summarize_titles(["测试消息"]) == {}
    assert "HTTP 503" in capsys.readouterr().err
