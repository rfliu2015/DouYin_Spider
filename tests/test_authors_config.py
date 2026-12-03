"""博主配置集中化：config/authors.json 的结构与三个脚本的读取结果。

背景：博主 sec_uid / douyin_id 原先硬编码在 daily_pick.py、daily_pick_tt.py、
daily_pick_lhl.py 顶部，新增或更换博主需要改多处。现在统一收在
config/authors.json，脚本只保留「名字」选择器。这组测试锁住两件事：
1. 配置里三位固定博主都在，且字段齐全；
2. 脚本从配置读出的常量与重构前的硬编码值逐字一致（防止迁移时改错一个字符）。
"""
import importlib.util
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
AUTHORS_PATH = os.path.join(ROOT, "config", "authors.json")

# 重构前各脚本顶部写死的值，作为回归基准
EXPECTED = {
    "擒牛正哥": {
        "sec_uid": "MS4wLjABAAAARknKDhJxDocXuwNIplbdC1XWw9N5xGvSXQ_SrSvSRMY",
    },
    "天梯作手": {
        "douyin_id": "42164427440",
        "sec_uid": ("MS4wLjABAAAAZY6j__iyhXnyiB4ZqbBd0J-7BJNU2jgMl_ToVGObFHv"
                    "SrhYyz6D-UqBvvb8OhnV_"),
    },
    "挽留": {
        "douyin_id": "1714159372",
        "sec_uid": "MS4wLjABAAAAYpyNPd2dZ5FlZIjv-iQniWpxHowFQ5ZSkRuJBREdXtU",
    },
}


def load_script(name):
    """按路径导入 scripts/ 下的脚本（它们不是包）。"""
    path = os.path.join(SCRIPTS, name)
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_authors_json_has_all_fixed_bloggers():
    with open(AUTHORS_PATH, encoding="utf-8") as f:
        data = json.load(f)
    for name in EXPECTED:
        assert name in data, f"config/authors.json 缺少博主「{name}」"


@pytest.mark.parametrize("name", list(EXPECTED))
def test_sec_uid_matches_original_hardcoded(name):
    with open(AUTHORS_PATH, encoding="utf-8") as f:
        data = json.load(f)
    assert data[name]["sec_uid"] == EXPECTED[name]["sec_uid"]


@pytest.mark.parametrize("name", [n for n in EXPECTED if "douyin_id" in EXPECTED[n]])
def test_douyin_id_matches_original_hardcoded(name):
    with open(AUTHORS_PATH, encoding="utf-8") as f:
        data = json.load(f)
    assert data[name]["douyin_id"] == EXPECTED[name]["douyin_id"]


def test_daily_pick_reads_from_config():
    m = load_script("daily_pick.py")
    assert m.TARGET_SEC_UID == EXPECTED["擒牛正哥"]["sec_uid"]
    assert m.TARGET_URL == f"https://www.douyin.com/user/{m.TARGET_SEC_UID}"
    assert m.AUTHOR_NAME == "擒牛正哥"


def test_daily_pick_tt_reads_from_config():
    m = load_script("daily_pick_tt.py")
    assert m.NICKNAME == "天梯作手"
    assert m.DOUYIN_ID == EXPECTED["天梯作手"]["douyin_id"]
    assert m.SEC_UID == EXPECTED["天梯作手"]["sec_uid"]


def test_daily_pick_lhl_reads_from_config():
    m = load_script("daily_pick_lhl.py")
    assert m.AUTHOR_NAME == "挽留"
    assert m.DOUYIN_ID == EXPECTED["挽留"]["douyin_id"]
    assert m.SEC_UID == EXPECTED["挽留"]["sec_uid"]


@pytest.mark.parametrize("script", ["daily_pick.py", "daily_pick_tt.py",
                                    "daily_pick_lhl.py"])
def test_no_sec_uid_literal_left_in_scripts(script):
    """sec_uid 只能来自配置，脚本里不应再出现字面量。"""
    with open(os.path.join(SCRIPTS, script), encoding="utf-8") as f:
        src = f.read()
    assert "MS4wLjAB" not in src, f"{script} 里仍有 sec_uid 字面量"


def test_video_script_keeps_runtime_resolution():
    """daily_pick_video.py 不绑定固定博主，--unique-id 必须保留。"""
    with open(os.path.join(SCRIPTS, "daily_pick_video.py"), encoding="utf-8") as f:
        src = f.read()
    assert 'add_argument("--unique-id"' in src
    assert "MS4wLjAB" not in src
