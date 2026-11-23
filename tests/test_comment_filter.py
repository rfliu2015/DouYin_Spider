# -*- coding: utf-8 -*-
"""评论噪音过滤（utils/comment_filter.py）的回归测试。

样本取自 datas/feed/comments 的真实结构，重点是 text_extra 的类型语义：
type=0 是 @提及、31 是表情包、16/18 是时间戳、5 是搜索高亮（必须保留）。
"""
from utils.comment_filter import (
    MAX_SHORT_CHARS, effective_len, filter_comments, filter_tree, noise_reason,
)


def _c(text, extras=None, **kw):
    c = {"cid": str(abs(hash(text))), "text": text, "text_extra": extras or []}
    c.update(kw)
    return c


def test_pure_mention_is_dropped():
    extras = [{"start": 0, "end": 5, "user_id": "1", "type": 0}]
    assert noise_reason(_c("@宇智波鼬", extras)) == "纯@"
    # 只有 @ 加表情也算纯 @
    assert noise_reason(_c("@某人 [赞]", [{"start": 0, "end": 3, "type": 0}])) == "纯@"


def test_pure_emoji_is_dropped():
    assert noise_reason(_c("[赞][赞][赞]")) == "纯表情"
    assert noise_reason(_c("", sticker={"id": 1})) == "纯表情"


def test_pure_image_is_kept():
    # 纯图片（text 空 + image_list 非空）有信息量，不按纯表情丢弃
    assert noise_reason(_c("", image_list=[{"origin_url": {}}])) is None
    # 图片优先于纯@：带提及但有图，仍保留
    extras = [{"start": 0, "end": 3, "user_id": "1", "type": 0}]
    assert noise_reason(_c("@某人", extras,
                           image_list=[{"origin_url": {}}])) is None
    # 图 + 少量文字（有效 2 字）也保留：图片不受字数规则约束
    assert noise_reason(_c("看图", image_list=[{"origin_url": {}}])) is None
    # 空 image_list 不算有图，仍按纯表情丢
    assert noise_reason(_c("", image_list=[])) == "纯表情"


def test_short_text_is_dropped_by_length():
    assert noise_reason(_c("怎么弄")) == "字数<=4"
    # 边界：正好 4 字丢，5 字留
    assert noise_reason(_c("怎么做到")) == "字数<=4"
    assert noise_reason(_c("怎么做到呢")) is None
    assert noise_reason(_c("怎么弄的，教我一下")) is None


def test_mention_and_emoji_do_not_count_as_chars():
    # 有效字数 = 去 @提及 + 表情后：2 字 → 丢
    extras = [{"start": 0, "end": 4, "user_id": "1", "type": 0},
              {"start": 5, "end": 9, "type": 31}]
    assert noise_reason(_c("@某某 加油[泪奔]", extras)) == "字数<=4"
    # 有效 9 字 → 留
    assert noise_reason(_c("@某某 这个视频拍得真好", [
        {"start": 0, "end": 4, "user_id": "1", "type": 0}])) is None


def test_search_highlight_type5_is_kept():
    extras = [{"start": 0, "end": 3, "type": 5, "search_text": "陈与义"}]
    text = "陈与义的临江仙会永远压着杨慎。"
    assert effective_len(text, extras) == len(text)


def test_timestamp_extra_is_stripped():
    extras = [{"start": 9, "end": 13, "type": 18}]
    assert effective_len("最喜欢这时候的转变1:22", extras) == 9


def test_threshold_is_configurable_and_zero_keeps_short_text():
    assert noise_reason(_c("怎么弄"), max_short=0) is None
    assert noise_reason(_c("[赞]"), max_short=0) == "纯表情"
    assert MAX_SHORT_CHARS == 4


def test_filter_comments_counts_reasons():
    kept, dropped, reasons = filter_comments([
        _c("怎么弄"),
        _c("[赞]"),
        _c("这条视频的信息量真的很大"),
    ])
    assert [c["text"] for c in kept] == ["这条视频的信息量真的很大"]
    assert dropped == 2
    assert reasons == {"字数<=4": 1, "纯表情": 1}


def test_filter_tree_prunes_preview_replies_without_mutating_input():
    parent = _c("这条视频的信息量真的很大", reply_comment=[
        _c("同感"), _c("[赞]"), _c("确实，讲得非常透彻"),
    ])
    noise_parent = _c("[玫瑰]")
    raw = [parent, noise_parent]

    kept, stats = filter_tree(raw)
    assert [c["text"] for c in kept] == ["这条视频的信息量真的很大"]
    assert [r["text"] for r in kept[0]["reply_comment"]] == ["确实，讲得非常透彻"]
    assert stats["out_dropped"] == 1
    assert stats["reply_total"] == 3
    assert stats["reply_kept"] == 1
    # 入参未被就地修改
    assert len(parent["reply_comment"]) == 3
