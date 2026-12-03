"""dyspider.collect：三个图文采集脚本共用骨架的筛选与落盘行为。

采集器把原先三份约 80 行同构的 main() 收成一份。这组测试锁住各脚本的
**行为差异**——它们由 Profile 参数表达，一旦参数被改错就会直接丢消息或漏抓：

============  ==========  ==========  ==========
              擒牛正哥     天梯作手     挽留
============  ==========  ==========  ==========
state 键      pushed      pushed      sent
desc 为空     留空        月.日图文兜底  留空
写 state      投递成功后   投递成功后   不写
============  ==========  ==========  ==========
"""
import json
import os
import time

import pytest

from dyspider import collect


def _work(aid, *, days_ago=0, images=1, desc="标题", ct=None):
    now = int(time.time())
    return {
        "aweme_id": aid,
        "create_time": ct if ct is not None else now - days_ago * 86400,
        "desc": desc,
        "images": [{"url_list": ["http://example.invalid/x"]}] * images,
        "author": {"nickname": "某人"},
    }


@pytest.fixture()
def profile(tmp_path):
    return collect.Profile(
        "擒牛正哥", str(tmp_path), str(tmp_path / "state.json"),
        state_key="pushed", fallback_desc=False, write_state=True)


def test_select_keeps_only_today_with_images(profile, monkeypatch):
    monkeypatch.setattr(collect, "log", lambda *a, **k: None)
    today = time.strftime("%Y-%m-%d")
    works = [
        _work("today", days_ago=0),
        _work("yesterday", days_ago=1),
        _work("noimg", days_ago=0, images=0),
    ]
    picked = collect.select(works, profile, today=today)
    assert [w["aweme_id"] for w in picked] == ["today"]


def test_select_skips_already_recorded(profile, monkeypatch):
    monkeypatch.setattr(collect, "log", lambda *a, **k: None)
    today = time.strftime("%Y-%m-%d")
    collect.record_state([{"aweme_id": "done"}], profile, delivered_ids=["done"])
    picked = collect.select([_work("done"), _work("fresh")], profile, today=today)
    assert [w["aweme_id"] for w in picked] == ["fresh"]


def test_force_ignores_state(profile, monkeypatch):
    monkeypatch.setattr(collect, "log", lambda *a, **k: None)
    today = time.strftime("%Y-%m-%d")
    collect.record_state([{"aweme_id": "done"}], profile, delivered_ids=["done"])
    picked = collect.select([_work("done")], profile, today=today, force=True)
    assert [w["aweme_id"] for w in picked] == ["done"]


def test_max_age_hours_overrides_date(profile, monkeypatch):
    monkeypatch.setattr(collect, "log", lambda *a, **k: None)
    works = [_work("recent", days_ago=0), _work("stale", days_ago=2)]
    picked = collect.select(works, profile, today="1999-01-01", max_age_hours=6)
    assert [w["aweme_id"] for w in picked] == ["recent"]


def test_future_timestamp_tolerated_within_5min(profile, monkeypatch):
    """服务端时钟略快时不能把自己的新作品判成「还没发」。"""
    monkeypatch.setattr(collect, "log", lambda *a, **k: None)
    works = [_work("slightly_future", ct=int(time.time()) + 120)]
    picked = collect.select(works, profile, today="1999-01-01", max_age_hours=6)
    assert [w["aweme_id"] for w in picked] == ["slightly_future"]


def test_selected_sorted_ascending(profile, monkeypatch):
    monkeypatch.setattr(collect, "log", lambda *a, **k: None)
    now = int(time.time())
    works = [_work("b", ct=now), _work("a", ct=now - 100)]
    picked = collect.select(works, profile, today=time.strftime("%Y-%m-%d"))
    assert [w["aweme_id"] for w in picked] == ["a", "b"]


def test_collect_one_writes_meta_and_downloads(profile, tmp_path, monkeypatch):
    calls = []

    def fake_download(url_list, dest, ua=None):
        calls.append(dest)
        with open(dest, "wb") as f:
            f.write(b"x" * 4096)
        return True

    monkeypatch.setattr(collect.feed, "download_image", fake_download)
    monkeypatch.setattr(collect, "log", lambda *a, **k: None)
    monkeypatch.setattr(collect.time, "sleep", lambda *_: None)

    today = time.strftime("%Y-%m-%d")
    meta = collect.collect_one(_work("w1", images=2, desc="正文"), profile, today)

    assert meta["aweme_id"] == "w1"
    assert meta["desc"] == "正文"
    assert len(meta["images"]) == 2
    assert meta["url"] == "https://www.douyin.com/note/w1"
    assert os.path.exists(os.path.join(meta["work_dir"], "meta.json"))
    with open(os.path.join(meta["work_dir"], "meta.json"), encoding="utf-8") as f:
        assert json.load(f)["aweme_id"] == "w1"


def test_fallback_desc_only_when_configured(tmp_path, monkeypatch):
    """天梯作手 desc 常为空，需要兜底；另两个脚本保持留空。"""
    monkeypatch.setattr(collect, "log", lambda *a, **k: None)
    monkeypatch.setattr(collect.time, "sleep", lambda *_: None)
    monkeypatch.setattr(collect.feed, "download_image",
                        lambda *a, **k: True)
    today = time.strftime("%Y-%m-%d")
    ct = time.mktime(time.strptime("2026-12-03 12:00", "%Y-%m-%d %H:%M"))

    tt = collect.Profile("天梯作手", str(tmp_path / "tt"), str(tmp_path / "tt.json"),
                         fallback_desc=True)
    meta_tt = collect.collect_one(_work("a", desc="", ct=ct), tt, today)
    assert meta_tt["desc"] == "12.3图文"

    other = collect.Profile("擒牛正哥", str(tmp_path / "o"), str(tmp_path / "o.json"))
    meta_o = collect.collect_one(_work("b", desc="", ct=ct), other, today)
    assert meta_o["desc"] == ""


def test_record_state_skipped_when_write_state_false(tmp_path):
    """挽留的 state 只能由 --mark-sent 回填，record_state 不能写。"""
    prof = collect.Profile("挽留", str(tmp_path), str(tmp_path / "s.json"),
                           state_key="sent", write_state=False)
    n = collect.record_state([{"aweme_id": "a"}], prof)
    assert n == 0
    assert not os.path.exists(str(tmp_path / "s.json"))


def test_mark_sent_appends_to_sent_key(tmp_path):
    prof = collect.Profile("挽留", str(tmp_path), str(tmp_path / "s.json"),
                           state_key="sent")
    collect.mark_sent(prof, ["a", "b"])
    collect.mark_sent(prof, ["c"])
    with open(str(tmp_path / "s.json"), encoding="utf-8") as f:
        assert json.load(f)["sent"] == ["a", "b", "c"]


def test_record_state_only_counts_delivered(profile):
    """投递失败的作品不写 state，否则补抓那轮会跳过，当天的图就丢了。"""
    collect.record_state([{"aweme_id": "ok"}, {"aweme_id": "failed"}],
                         profile, delivered_ids=["ok"])
    with open(profile.state_path, encoding="utf-8") as f:
        assert json.load(f)["pushed"] == ["ok"]
