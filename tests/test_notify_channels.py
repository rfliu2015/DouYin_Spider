# -*- coding: utf-8 -*-
"""notify.py 的渠道选择：显式多值 --channel，无 both。

用 monkeypatch 替换投递函数，只验证「选了哪些渠道就调哪些函数」，
不真正发消息（不依赖网络/SMTP）。
"""
import json
import subprocess
import sys

import pytest

from scripts import notify


@pytest.fixture
def calls(monkeypatch):
    record = {"telegram": 0, "wecom": 0, "email": 0, "telegram_banner": 0,
              "wecom_banner": 0, "args": []}

    def fake(name):
        def f(*a, **kw):
            record[name] += 1
            record["args"].append((name, a, kw))
            return True, "ok"
        return f

    monkeypatch.setattr(notify, "send_text", fake("telegram"))
    monkeypatch.setattr(notify, "send_via_bot_api", fake("telegram_banner"))
    monkeypatch.setattr(notify, "send_wecom_text", fake("wecom"))
    monkeypatch.setattr(notify, "send_email", fake("email"))
    monkeypatch.setattr(notify, "send_email_with_images", fake("email"))
    monkeypatch.setattr(notify, "send_email_file_with_images", fake("email"))
    return record


def test_default_channel_is_email_only(calls, capsys):
    rc = notify.main(["--text", "hi"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True
    assert calls["email"] == 1
    assert calls["telegram"] == 0 and calls["wecom"] == 0
    assert set(out["result"]) == {"email"}


def test_multiple_channels_all_send(calls, capsys):
    rc = notify.main(["--text", "hi", "--channel", "telegram",
                      "--channel", "wecom", "--channel", "email"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["ok"] is True
    assert calls["telegram"] == 1
    assert calls["wecom"] == 1
    assert calls["email"] == 1
    assert set(out["result"]) == {"telegram", "wecom", "email"}


def test_duplicate_channel_deduped(calls, capsys):
    notify.main(["--text", "hi", "--channel", "telegram", "--channel", "telegram"])
    out = json.loads(capsys.readouterr().out)
    assert calls["telegram"] == 1


def test_only_wecom(calls, capsys):
    notify.main(["--text", "hi", "--channel", "wecom"])
    out = json.loads(capsys.readouterr().out)
    assert calls["wecom"] == 1
    assert calls["telegram"] == 0 and calls["email"] == 0


def test_both_is_rejected():
    """both 已从 choices 移除；传入应被 argparse 拒绝（退出码 2）。"""
    r = subprocess.run(
        [sys.executable, "scripts/notify.py", "--text", "x", "--channel", "both"],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert r.returncode == 2
    assert "invalid choice" in r.stderr


def test_banner_sent_to_all_selected(calls, capsys):
    notify.main(["--text", "hi", "--channel", "telegram", "--channel", "wecom",
                 "--banner", "分隔"])
    out = json.loads(capsys.readouterr().out)
    # send_via_bot_api 只用于 banner（正文走 send_text），故 telegram_banner 计数即 banner
    assert calls["telegram_banner"] == 1
    # send_wecom_text 同时用于 banner 和正文：banner 传 "plain"，正文传 "markdown"
    wecom_plain = sum(1 for name, a, kw in calls["args"]
                      if name == "wecom" and (a[1] if len(a) > 1 else kw.get("fmt")) == "plain")
    assert wecom_plain == 1
    assert "telegram_banner" in out["result"] and "wecom_banner" in out["result"]
    assert out["result"]["wecom_banner"]["ok"] is True
