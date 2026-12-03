"""dyspider.im：群聊消息合并、渲染与图片准备的纯逻辑。

这些函数原先混在 collect_im.py / push_im.py 的 CLI 代码里，无法单独测试。
搬到包内后可以只测行为本身，不起网络、不碰真实 datas/。
"""
import os

from dyspider import im


# ---------------------------------------------------------------- 合并
def test_merge_dedups_by_message_id():
    existing = [{"message_id": 1, "text": "a", "timestamp_ms": 100}]
    incoming = [
        {"message_id": 1, "text": "a", "timestamp_ms": 100},   # 重复
        {"message_id": 2, "text": "b", "timestamp_ms": 200},   # 新增
    ]
    merged, added = im.merge_messages(existing, incoming)
    assert added == 1
    assert [m["message_id"] for m in merged] == [1, 2]


def test_merge_sorts_by_time_then_id():
    existing = []
    incoming = [
        {"message_id": 9, "text": "late", "timestamp_ms": 200},
        {"message_id": 3, "text": "early", "timestamp_ms": 100},
    ]
    merged, added = im.merge_messages(existing, incoming)
    assert added == 2
    assert [m["text"] for m in merged] == ["early", "late"]


def test_merge_falls_back_to_triple_without_id():
    """没有 message_id 的消息按 (sender_uid, timestamp_ms, text) 去重。"""
    m = {"sender_uid": 7, "timestamp_ms": 100, "text": "hi"}
    merged, added = im.merge_messages([], [m, dict(m)])
    assert added == 1
    assert len(merged) == 1


def test_merge_is_idempotent():
    """连跑两次不应重复累加——这是定时轮询的前提。"""
    batch = [{"message_id": i, "text": str(i), "timestamp_ms": i} for i in range(5)]
    merged1, added1 = im.merge_messages([], batch)
    merged2, added2 = im.merge_messages(merged1, batch)
    assert added1 == 5
    assert added2 == 0
    assert len(merged2) == 5


# ---------------------------------------------------------------- 渲染
def test_format_renders_sender_per_message():
    """发送者必须取消息级的 sender_uid，否则整群发言人会塌缩成同一人。"""
    msgs = [
        {"time": "2026-12-03 08:31:00", "kind": "text",
         "sender_uid": 111, "text": "第一条", "is_self": False},
        {"time": "2026-12-03 08:32:00", "kind": "text",
         "sender_uid": 222, "text": "第二条", "is_self": False},
    ]
    out = im.format_messages("立伟会员群", msgs)
    assert "uid111" in out and "uid222" in out


def test_format_marks_self_and_hides_image_url():
    msgs = [
        {"time": "2026-12-03 08:31:00", "kind": "text",
         "sender_uid": 1, "text": "我说的", "is_self": True},
        {"time": "2026-12-03 08:32:00", "kind": "image",
         "sender_uid": 2, "text": "https://secret.example/x?sign=abc",
         "is_self": False},
    ]
    out = im.format_messages("群", msgs)
    assert "我" in out
    assert "[图片]" in out
    assert "secret.example" not in out, "图片的加密签名 URL 不应出现在正文里"


def test_format_truncates_long_text():
    msgs = [{"time": "2026-12-03 08:31:00", "kind": "text", "sender_uid": 1,
             "text": "长" * (im.MAX_TEXT_CHARS + 500), "is_self": False}]
    out = im.format_messages("群", msgs)
    assert "已截断" in out


# ---------------------------------------------------------------- 水位
def test_pick_fresh_respects_watermark():
    msgs = [
        {"message_id": 10, "kind": "text", "text": "旧"},
        {"message_id": 20, "kind": "text", "text": "新"},
    ]
    fresh, max_id = im.pick_fresh(msgs, water=10)
    assert [m["text"] for m in fresh] == ["新"]
    assert max_id == 20


def test_pick_fresh_skips_noise_but_advances_watermark():
    """噪音不推送，但水位仍要推进到最大 id，否则下次还会扫到。"""
    msgs = [
        {"message_id": 10, "kind": "text", "text": "正常"},
        {"message_id": 11, "kind": "emoji", "text": "[表情]嗨"},
        {"message_id": 12, "kind": "sync", "text": ""},
    ]
    fresh, max_id = im.pick_fresh(msgs, water=0)
    assert [m["message_id"] for m in fresh] == [10]
    assert max_id == 12


def test_pick_fresh_ignores_empty_text():
    msgs = [{"message_id": 5, "kind": "text", "text": "   "}]
    fresh, _ = im.pick_fresh(msgs, water=0)
    assert fresh == []


# ---------------------------------------------------------------- 图片
def test_ensure_images_reuses_cache(tmp_path):
    calls = []

    def loader(obj):
        calls.append(obj)
        return b"PNGDATA"

    msg = {"message_id": 999, "media": {"skey": "ab", "urls": {"origin_url_list": "http://x"}}}
    p1 = im.ensure_images(msg, str(tmp_path), image_loader=loader)
    p2 = im.ensure_images(msg, str(tmp_path), image_loader=loader)
    assert p1 == p2
    assert len(calls) == 1, "第二次应命中缓存，不再下载"
    assert open(p1[0], "rb").read() == b"PNGDATA"


def test_ensure_images_returns_empty_on_failure(tmp_path):
    def boom(obj):
        raise RuntimeError("解密失败")

    msg = {"message_id": 1, "media": {"skey": "x"}}
    assert im.ensure_images(msg, str(tmp_path), image_loader=boom) == []


def test_ensure_images_builds_resource_url_object(tmp_path):
    """传给下载器的结构必须带 skey 与各档 URL，否则下载器无法解密。"""
    seen = {}

    def loader(obj):
        seen.update(obj)
        return b"x" * 16

    msg = {"message_id": 2,
           "media": {"skey": "deadbeef",
                     "urls": {"origin_url_list": "http://o",
                              "thumb_url_list": "http://t"}}}
    im.ensure_images(msg, str(tmp_path), image_loader=loader)
    res = seen["resource_url"]
    assert res["skey"] == "deadbeef"
    assert res["origin_url_list"] == ["http://o"]
    assert res["thumb_url_list"] == ["http://t"]


# ---------------------------------------------------------------- io
def test_load_json_missing_returns_default(tmp_path):
    assert im.load_json(str(tmp_path / "nope.json"), {"a": 1}) == {"a": 1}


def test_load_json_corrupt_returns_default(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{ 坏", encoding="utf-8")
    assert im.load_json(str(p), []) == []


def test_save_json_atomic_and_utf8(tmp_path):
    p = str(tmp_path / "sub" / "x.json")
    im.save_json(p, {"群": "立伟会员群"})
    with open(p, encoding="utf-8") as f:
        assert "立伟会员群" in f.read()
    assert not os.path.exists(p + ".tmp"), "临时文件应已被 rename 掉"
