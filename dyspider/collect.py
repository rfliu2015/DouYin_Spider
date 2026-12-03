# -*- coding: utf-8 -*-
"""图文作品采集器。

三个图文脚本（daily_pick / daily_pick_tt / daily_pick_lhl）的 main() 有
约 80 行完全同构的骨架：翻页拿作品 → 按日期与去重筛选 → 逐图下载 →
写 meta.json → 汇总 JSON。差异只有四处，用 :class:`Profile` 表达：

============    ==========  ==========  ==========
差异            擒牛正哥     天梯作手     挽留
============    ==========  ==========  ==========
state 键        pushed      pushed      sent
desc 为空       留空        用「月.日图文」兜底  留空
投递             TG + 企微   只 TG       skill 回填
写 state 时机   投递成功后   投递成功后   不写（--mark-sent）
============    ==========  ==========  ==========

**行为差异写在代码里，不放进 JSON 做开关。** Profile 是 Python 侧的参数，
不是配置项——见重构定论：数据进 JSON，行为进代码。
"""
import json
import os
import time

from dyspider import feed
from dyspider import state as state_mod


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class Profile:
    """一个图文采集任务的行为参数。

    :param name:        博主显示名，用于日志与 meta.author 兜底
    :param out_root:    落盘根目录（datas/daily/<scope>）
    :param state_path:  state.json 完整路径
    :param state_key:   state 里的列表键名（pushed / sent）
    :param fallback_desc: True 时 desc 为空用「月.日图文」兜底（天梯作手需要）
    :param write_state: False 时不写 state（挽留由 --mark-sent 外部回填）
    """

    def __init__(self, name, out_root, state_path, *,
                 state_key="pushed", fallback_desc=False,
                 write_state=True, url_template="https://www.douyin.com/note/{aid}"):
        self.name = name
        self.out_root = out_root
        self.state_path = state_path
        self.state_key = state_key
        self.fallback_desc = fallback_desc
        self.write_state = write_state
        self.url_template = url_template


def _day_of(work):
    ct = work.get("create_time") or 0
    return time.strftime("%Y-%m-%d", time.localtime(ct))


def _fallback_desc(work):
    """天梯作手的作品 desc 基本都为空，留空会让归档文件变成「未命名」。"""
    ct = work.get("create_time") or 0
    lt = time.localtime(ct)
    return "%d.%d图文" % (lt.tm_mon, lt.tm_mday)


def select(works, profile, *, today, max_age_hours=None, force=False,
           exclude_ids=None):
    """按日期、图文类型、去重状态筛出候选，按发布时间升序。"""
    st = state_mod.load(profile.state_path, key=profile.state_key)
    done = state_mod.ids(st, key=profile.state_key)
    # 日志用词跟着 state 键走：龙虎榜是「已发送」，其余是「已推送」
    verb = "已发送" if profile.state_key == "sent" else "已推送"
    now = time.time()
    picked = []
    for w in works:
        ct = w.get("create_time") or 0
        if max_age_hours is not None:
            # 未来时间留 5 分钟容差，防服务端时钟略快把自己判成"还没发"
            if now - ct > max_age_hours * 3600 or ct > now + 300:
                continue
        elif _day_of(w) != today:
            continue
        if not (w.get("images") or []):
            continue
        if exclude_ids and str(w.get("aweme_id")) in exclude_ids:
            continue
        if not force and str(w.get("aweme_id")) in done:
            log(f"跳过{verb} {w.get('aweme_id')}")
            continue
        picked.append(w)
    picked.sort(key=lambda x: x.get("create_time") or 0)
    return picked


def collect_one(work, profile, today):
    """下载一条作品的全部图片并写 meta.json，返回 meta dict。"""
    aid = str(work.get("aweme_id"))
    ct = work.get("create_time") or 0
    created = time.strftime("%Y-%m-%d %H:%M", time.localtime(ct))

    desc = (work.get("desc") or "").strip()
    if not desc and profile.fallback_desc:
        desc = _fallback_desc(work)

    work_dir = os.path.join(profile.out_root, today[:7], f"{today}_{aid}")
    os.makedirs(work_dir, exist_ok=True)

    images = []
    for idx, im in enumerate(work.get("images") or []):
        dest = os.path.join(work_dir, f"{idx:02d}.jpg")
        # 已有且够大直接复用：重跑不用重新下载，也避免覆盖好图
        if os.path.exists(dest) and os.path.getsize(dest) > 2048:
            images.append(dest)
            continue
        if feed.download_image(im.get("url_list") or [], dest):
            images.append(dest)
        else:
            log(f"  图 {idx} 下载失败")
            if os.path.exists(dest):
                os.remove(dest)
        time.sleep(0.3)

    meta = {
        "aweme_id": aid,
        "desc": desc,
        "created_at": created,
        "images": images,
        "url": profile.url_template.format(aid=aid),
        "author": (work.get("author") or {}).get("nickname", profile.name),
        "work_dir": work_dir,
    }
    with open(os.path.join(work_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    log(f"  {created} {aid} {len(images)} 张图 → {work_dir}")
    return meta


def collect(works, profile, *, today, **select_kw):
    """批量采集，返回 meta 列表。"""
    picked = select(works, profile, today=today, **select_kw)
    log(f"当天候选 {len(picked)} 条（图文）")
    return [collect_one(w, profile, today) for w in picked]


def record_state(results, profile, *, delivered_ids=None):
    """把已处理的作品写回 state。

    调用方必须在**投递成功之后**调用。先写再发的话，一旦发图失败
    （网络抖动、通道故障），作品会被永久记为已推送，补抓那轮直接跳过，
    当天的图就丢了。

    :param delivered_ids: 明确要记录 id 时传入；None 表示全部记录
    """
    if not results or not profile.write_state:
        return 0
    ids = delivered_ids if delivered_ids is not None else [
        r["aweme_id"] for r in results]
    if not ids:
        return 0
    st = state_mod.load(profile.state_path, key=profile.state_key)
    st.setdefault(profile.state_key, []).extend(ids)
    state_mod.save(profile.state_path, st, key=profile.state_key)
    return len(ids)


def mark_sent(profile, aweme_ids):
    """外部回填「已发送」：龙虎榜表格发到 Telegram 成功后才调用。"""
    st = state_mod.load(profile.state_path, key=profile.state_key)
    st.setdefault(profile.state_key, []).extend(str(a) for a in aweme_ids)
    state_mod.save(profile.state_path, st, key=profile.state_key)
    return len(aweme_ids)
