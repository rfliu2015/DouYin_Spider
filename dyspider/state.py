# -*- coding: utf-8 -*-
"""去重状态读写。

原先是三个脚本各抄一份 ``load_state`` / ``save_state``，只有 state 的键名
和目录不同（图文用 ``pushed``、龙虎榜用 ``sent``）。这里用参数表达这点差异，
不改变文件格式——已经积累的去重状态必须能原地读。

文件格式（实测 2026-12-03）::

    {"pushed": ["7708609494868593883", "7714172922403045027", ...]}

即 **aweme_id 字符串列表**，不是对象列表。龙虎榜用的是 ``sent`` 键，其余用
``pushed``。列表只保留最近 200 条。

写入用「临时文件 + os.replace」，避免中途崩溃留下半个 json。
"""
import json
import os


def log(msg):
    import time
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load(path, key="pushed"):
    """读 state；文件不存在、损坏、格式不对都退回空结构，不抛错。

    与旧实现一致：损坏时打一行日志后按空处理，避免一次脏文件卡死整天采集。
    """
    if not os.path.exists(path):
        return {key: []}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault(key, [])
        return data
    except Exception as e:  # noqa: BLE001
        log(f"state.json 读取失败，按空处理: {e}")
        return {key: []}


def save(path, state, key="pushed", keep=200):
    """原子写 state，列表只保留最近 ``keep`` 条（文件不会无限长）。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    state[key] = state.get(key, [])[-keep:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def ids(state, key="pushed"):
    """取出已处理作品的 aweme_id 字符串集合，便于 ``in`` 判断去重。

    兼容两种历史写法：纯 id 字符串（当前格式）与带 aweme_id 字段的对象。
    """
    out = set()
    for item in state.get(key) or []:
        if isinstance(item, dict):
            aid = item.get("aweme_id") or item.get("id")
            if aid:
                out.add(str(aid))
        elif item:
            out.add(str(item))
    return out
