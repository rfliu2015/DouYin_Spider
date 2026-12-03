#!/usr/bin/env python
# coding=utf-8
"""生成 douyin-transcript skill 的股票常客表（stock-aliases.tsv）。

数据源：akshare 全市场股票列表（代码/全称）+ pypinyin（拼音/首字母）。
常客名单来自历次股票复盘口播与龙虎榜图的人工整理；每条给出
「常见错写/简称」，供转写后按谐音反查。

用法：
    python scripts/build-stock-aliases.py
输出：
    ~/.dsh/skills/douyin-transcript/references/stock-aliases.tsv
"""
import csv
import os

import akshare as ak
from pypinyin import lazy_pinyin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(os.path.expanduser("~"), ".dsh", "skills",
                   "douyin-transcript", "references", "stock-aliases.tsv")

# (全称, 常见错写/简称，逗号分隔)
ENTRIES = [
    ("九阳股份", "九阳,九阳,九阳股份"),
    ("冰山冷热", "冰山,冰山冷热,大冰块"),
    ("北纬科技", "北纬,北纬科技"),
    ("真视通", "真实通,真视通,真是"),
    ("华东重机", "华东,华东重机"),
    ("华胜天成", "华盛,华胜天成"),
    ("常山北明", "长山,常山,常山北明"),
    ("常山药业", "常山药业"),
    ("证通电子", "正通,证通,证通电子"),
    ("拓维信息", "托维,拓维,拓维信息"),
    ("哈药股份", "哈耀,哈药,哈药股份"),
    ("润和软件", "润河,润和,润和软件"),
    ("软通动力", "软通动力"),
    ("卡莱特", "卡莱特"),
    ("四川长虹", "四川长虹,长虹"),
    ("深圳华强", "深圳华强,华强"),
    ("盛剑科技", "盛剑,圣剑,盛剑科技"),
    ("全筑股份", "全著,全筑,泉珠,全筑股份"),
    ("中晶科技", "中晶,中晶科技"),
    ("天普股份", "天普,天普股份"),
    ("华塑股份", "华塑,滑动,华塑股份"),
    ("银之杰", "银字节,银之杰"),
    ("富满微", "富克,富满微"),
    ("航天发展", "航天发展"),
    ("新易盛", "新易盛"),
    ("旋极信息", "旋极信息"),
    ("华升股份", "华升股份"),
    ("景兴纸业", "青山纸业,景兴纸业"),
    ("金健米业", "金健米业"),
    ("青岛食品", "青岛食品"),
    ("好当家", "好当家"),
    ("杰华特", "杰华特"),
    ("金禄电子", "金禄电子"),
    ("龙版传媒", "龙版传媒,龙板"),
    ("襄阳轴承", "襄阳轴承"),
    ("金新农", "金新农"),
    ("东方海洋", "东方海洋"),
    ("东方嘉盛", "东方嘉盛"),
    ("东易日盛", "东易日盛"),
    ("阳光照明", "阳光照明,阳光乳液"),
    ("三羊马", "三羊马"),
    ("光洋股份", "光洋,光洋股份"),
    ("雪龙集团", "雪龙"),
    ("工业富联", "工业富联"),
    ("寒武纪", "寒武纪"),
    ("海光信息", "海光信息"),
    ("中芯国际", "中芯国际"),
    ("北方华创", "北方华创"),
    ("沪电股份", "沪电股份"),
    ("胜宏科技", "胜宏科技"),
    ("浪潮信息", "浪潮信息"),
    ("中科曙光", "中科曙光"),
    ("紫光国微", "紫光国微"),
    ("振华科技", "振华科技"),
    ("中航沈飞", "中航沈飞"),
    ("比亚迪", "比亚迪"),
    ("宁德时代", "宁德时代"),
]


def main():
    df = ak.stock_info_a_code_name()
    codes = {r["name"].replace(" ", ""): r["code"] for _, r in df.iterrows()}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    missing = []
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write("全称\t代码\t全拼\t首字母\t常见错写/简称\n")
        for name, aliases in ENTRIES:
            code = codes.get(name)
            if not code:
                missing.append(name)
                continue
            py = "".join(lazy_pinyin(name))
            initials = "".join(p[0] for p in lazy_pinyin(name))
            f.write(f"{name}\t{code}\t{py}\t{initials}\t{aliases}\n")
    print(f"已写入 {OUT}，共 {len(ENTRIES) - len(missing)} 条")
    if missing:
        print("未在 akshare 全市场表中找到：", missing)


if __name__ == "__main__":
    main()
