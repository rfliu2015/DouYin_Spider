"""dyspider.state / dyspider.feed 的核心行为。

这两个模块是从三个采集脚本里抽出来的重复实现（原先 load_state /
save_state / fetch_works / download_image 各抄一份）。测试锁住的是
**抽取后行为不变**，特别是容易被"优化"掉的历史细节：
    - state 损坏时按空处理而不是抛错
    - 列表只保留最近 200 条
    - 龙虎榜用 sent 键，其余用 pushed
    - 下载到的图必须重编码成 JPEG（CDN 给的是 webp）
"""
import io
import os
import random
import tempfile

import pytest
from PIL import Image

from dyspider import feed, state


# ---------------------------------------------------------------- state
def test_save_keeps_last_200():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "state.json")
        state.save(p, {"pushed": [str(i) for i in range(300)]})
        got = state.load(p)
        assert len(got["pushed"]) == 200
        assert got["pushed"][-1] == "299"


def test_load_missing_file_returns_empty():
    with tempfile.TemporaryDirectory() as td:
        got = state.load(os.path.join(td, "nope.json"), key="sent")
        assert got == {"sent": []}


def test_load_corrupt_file_falls_back_to_empty():
    """损坏时不能让整天的采集卡死，只打日志后按空处理。"""
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "state.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{ 坏掉的 json")
        assert state.load(p) == {"pushed": []}


def test_lhl_uses_sent_key():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "state.json")
        state.save(p, {"sent": ["a", "b"]}, key="sent")
        got = state.load(p, key="sent")
        assert got["sent"] == ["a", "b"]


def test_ids_accepts_string_and_object_lists():
    assert state.ids({"pushed": ["1", "2"]}) == {"1", "2"}
    assert state.ids({"pushed": [{"aweme_id": "3"}, {"id": "4"}]}) == {"3", "4"}


# ---------------------------------------------------------------- feed
def _noise_image(size=(100, 100), fmt="WEBP"):
    """随机噪声图，保证编码后体积超过 feed 的 min_bytes 阈值。"""
    rnd = random.Random(42)
    im = Image.new("RGB", size)
    im.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
                for _ in range(size[0] * size[1])])
    buf = io.BytesIO()
    im.save(buf, fmt, quality=95)
    return buf.getvalue()


class _FakeResp:
    def __init__(self, content):
        self.content = content
        self.ok = True


def test_download_image_reencodes_webp_to_jpeg(monkeypatch):
    """CDN 实际返回 webp，落盘必须是 JPEG，否则下游按扩展名解码会失败。"""
    import requests

    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen["headers"] = headers or {}
        return _FakeResp(_noise_image())

    monkeypatch.setattr(requests, "get", fake_get)
    with tempfile.TemporaryDirectory() as td:
        dest = os.path.join(td, "out.jpg")
        assert feed.download_image(["http://example.invalid/a.webp"], dest) is True
        assert seen["headers"].get("Referer") == "https://www.douyin.com/"
        assert seen["headers"].get("User-Agent") == feed.UA
        with Image.open(dest) as im:
            assert im.format == "JPEG"
            assert im.size == (100, 100)


def test_download_image_skips_tiny_placeholder(monkeypatch):
    """体积过小的响应视为占位图，继续尝试下一个候选。"""
    import requests

    def fake_get(url, headers=None, timeout=None):
        return _FakeResp(b"x" * 100)   # 远小于 min_bytes

    monkeypatch.setattr(requests, "get", fake_get)
    with tempfile.TemporaryDirectory() as td:
        dest = os.path.join(td, "out.jpg")
        assert feed.download_image(["http://example.invalid/a.webp"], dest) is False
