# -*- coding: utf-8 -*-
"""评论噪音过滤：纯 @、纯表情、以及有效字数过短的评论。

为什么要有这一层
----------------
一条热门作品常拿到上千条一级评论，其中大量是「@某某」「[赞][赞][赞]」这类
没有信息量的内容。它们既占存储，也占回复抓取的请求预算——而风控的根源是
**请求次数**（见 feed_crawler.REPLY_BUDGET 的注释）。所以在采集器里先滤掉，
再落盘、再决定给谁补抓回复。

判定口径（2026-11-01 与需求方确认）
----------------------------------
有效字数 = 原文去掉「@提及」和「表情符号」后剩下的非空白字符数。

  - 纯 @ 别人        → 有效 0 字 → 丢弃
  - 纯表情包          → 有效 0 字 → 丢弃
  - 带图片（image_list 非空）→ 有信息量 → **一律保留**
  - 「@某某 加油」    → 有效 2 字 → 丢弃（<= 4）
  - 「@某某 这个视频拍得真好」→ 有效 9 字 → 保留

三类合成一条规则：有效字数 <= MAX_SHORT_CHARS 即丢弃。二级回复套用同一规则
（按需求方选择：回复也过滤，只省存储不省请求——回复是按父评论翻页取的）。
带图评论先判、直接保留，不参与字数与纯表情判定（见 noise_reason）。

怎么识别
--------
接口返回里 text 是纯文本，表情/提及/图片写在 text_extra 里（实测 30879 条
评论的分布）：

  type=0   提及 @某人（带 user_id）
  type=5   搜索高亮（不是表情，必须保留）
  type=16/18 时间戳，形如 `1:22`
  type=31  表情包，形如 `[泪奔]`
  sticker / image_list / decorated_emoji_info  图片评论、大表情、装饰表情

老数据里可能没有 text_extra，所以两条路都走：先按 text_extra 精确剔除，
再兜底剥掉行首 `@昵称`、方括号表情 `[文字]` 和裸 URL。
"""

from __future__ import annotations

import re

MAX_SHORT_CHARS = 4          # 有效字数 <= 4 视为噪音（需求：4 个字及以下；
                             # 2026-11-22 由 6 收紧，减少无信息量的短评）

# text_extra 里需要从正文中剔除的类型：提及、时间戳
_DROP_TYPES = frozenset((0, 16, 18))
# 兜底用的方括号表情：抖音表情名都很短，限定 1~12 字，避免吃掉正常方括号
_EMOJI_TOKEN = re.compile(r"\[[^\[\]]{1,12}\]")
_URL = re.compile(r"https?://\S+")
_HEAD_MENTION = re.compile(r"@[^\s@]+")
_WS = re.compile(r"\s+")


def _strip_spans(text, extras):
    """按 text_extra 的 start/end 剔除片段。越界或重叠的片段直接跳过。"""
    spans = []
    for e in extras or []:
        if e.get("type") not in _DROP_TYPES:
            continue
        try:
            s, t = int(e.get("start")), int(e.get("end"))
        except (TypeError, ValueError):
            continue
        if 0 <= s < t <= len(text):
            spans.append((s, t))
    if not spans:
        return text
    spans.sort(reverse=True)
    out = text
    limit = len(text) + 1
    for s, t in spans:
        if t > limit:        # 与已剔除片段重叠
            continue
        out = out[:s] + " " + out[t:]
        limit = s
    return out


def _strip_head_mentions(text):
    """剥掉行首连续的 `@昵称`。

    纯文本里的 @ 没有结束符，`@某某 你好` 靠空格断开；没有空格时无法判断
    昵称在哪结束，所以只处理行首（实际数据里提及也基本都在行首）。
    """
    text = text.strip()
    while True:
        m = _HEAD_MENTION.match(text)
        if not m:
            return text
        text = text[m.end():].strip()


def effective_text(text, extras=None):
    """去掉 @提及、表情、时间戳、URL 后剩下的文本（保留原有空白）。"""
    t = _strip_spans(text or "", extras)
    t = _strip_head_mentions(t)
    t = _EMOJI_TOKEN.sub("", t)
    t = _URL.sub("", t)
    return t


def effective_len(text, extras=None):
    """有效字数（不计空白）。"""
    return len(_WS.sub("", effective_text(text, extras)))


def _has_image(comment):
    """这条评论是否带图片。

    带图评论的形态是 text 为空 + image_list 非空（实测 73 条样本），也可能
    是「图 + 少量文字」。图片本身是信息，所以只要 image_list 非空就保留，
    既不当纯表情丢，也不受字数阈值约束。
    """
    return bool(comment.get("image_list"))


def noise_reason(comment, max_short=None):
    """值得保留返回 None，否则返回丢弃原因（用于日志统计）。"""
    if max_short is None:
        max_short = MAX_SHORT_CHARS
    text = comment.get("text") or ""
    extras = comment.get("text_extra") or []

    # 带图评论一律保留：图片优先于纯表情和字数规则，先判后返回
    if _has_image(comment):
        return None

    eff = effective_text(text, extras)
    n = len(_WS.sub("", eff))
    if n == 0:
        has_mention = any(e.get("type") == 0 for e in extras) or "@" in text
        return "纯@" if has_mention else "纯表情"
    if n <= max_short:
        return "字数<=%d" % max_short
    return None


def filter_comments(comments, max_short=None):
    """过滤一层评论。返回 (保留列表, 丢弃数, {原因: 条数})。"""
    kept, reasons = [], {}
    for c in comments or []:
        r = noise_reason(c, max_short)
        if r is None:
            kept.append(c)
        else:
            reasons[r] = reasons.get(r, 0) + 1
    return kept, (len(comments or []) - len(kept)), reasons


def filter_tree(comments, max_short=None):
    """过滤「一级评论 + 自带预览回复」两层，返回 (保留树, 统计)。

    不修改入参：保留的评论做浅拷贝后再挂过滤后的 reply_comment，
    调用方拿到的就是可以直接落盘的干净结构。
    """
    kept_out, dropped_out, reasons_out = filter_comments(comments, max_short)

    result = []
    dropped_rep = 0
    reasons_rep = {}
    for c in kept_out:
        raw_reps = c.get("reply_comment") or []
        reps, d, r = filter_comments(raw_reps, max_short)
        dropped_rep += d
        for k, v in r.items():
            reasons_rep[k] = reasons_rep.get(k, 0) + v
        if raw_reps:
            c = dict(c)
            c["reply_comment"] = reps
        result.append(c)

    stats = {
        "out_total": len(comments or []),
        "out_kept": len(result),
        "out_dropped": dropped_out,
        "out_reasons": reasons_out,
        "reply_total": sum(len(c.get("reply_comment") or []) for c in result)
                       + dropped_rep,
        "reply_kept": sum(len(c.get("reply_comment") or []) for c in result),
        "reply_dropped": dropped_rep,
        "reply_reasons": reasons_rep,
    }
    return result, stats


def format_stats(stats):
    """一行日志：一级 100 → 62（丢 38：纯@ 12/纯表情 9/字数<=4 17），回复 …"""
    def _fmt(reasons):
        if not reasons:
            return "无"
        return "/".join("%s %d" % (k, v)
                        for k, v in sorted(reasons.items(),
                                           key=lambda kv: -kv[1]))

    return ("一级 %d → %d（丢 %d：%s），回复 %d → %d（丢 %d：%s）"
            % (stats["out_total"], stats["out_kept"], stats["out_dropped"],
               _fmt(stats["out_reasons"]),
               stats["reply_total"], stats["reply_kept"],
               stats["reply_dropped"], _fmt(stats["reply_reasons"])))
