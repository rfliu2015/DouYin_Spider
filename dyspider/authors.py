# -*- coding: utf-8 -*-
"""博主配置：config/authors.json 的读取与校验。

设计约束（来自重构时的定论）：
  - **数据进 JSON，行为进代码。** 这里只放博主身份（sec_uid / douyin_id），
    投递通道、去重策略这类差异由采集器参数表达，不塞进配置做开关 DSL。
  - 脚本只保留「名字」选择器，新增/更换固定博主只需改 authors.json。

文件格式::

    {
      "擒牛正哥": {"sec_uid": "MS4wLjABAAAA..."},
      "天梯作手": {"douyin_id": "42164427440", "sec_uid": "MS4wLjABAAAA..."}
    }

以 ``_`` 开头的键视为注释，读取时忽略。
"""
import json
import os

from dyspider import ROOT

AUTHORS_PATH = os.path.join(ROOT, "config", "authors.json")


class AuthorNotFound(KeyError):
    """配置里没有该博主。"""


def load_all(path=None):
    """读全部博主配置，去掉 ``_`` 开头的注释键。"""
    path = path or AUTHORS_PATH
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def load(name, path=None):
    """按显示名读一条博主配置。

    返回 dict，至少含 ``sec_uid``；``douyin_id`` 可选。
    缺配置时抛 :class:`AuthorNotFound`，并在信息里指出该改哪个文件。
    """
    data = load_all(path)
    if name not in data:
        raise AuthorNotFound(
            f"config/authors.json 里没有博主「{name}」，"
            f"请补上 sec_uid（文件：{path or AUTHORS_PATH}）")
    item = dict(data[name])
    if not item.get("sec_uid"):
        raise AuthorNotFound(
            f"config/authors.json 里「{name}」缺少 sec_uid")
    return item


def sec_uid(name, path=None):
    return load(name, path)["sec_uid"]


def douyin_id(name, path=None):
    """抖音号。没有配置时返回空串，不报错（部分博主只有 sec_uid）。"""
    return load(name, path).get("douyin_id") or ""


def user_url(name, path=None):
    """主页 URL，与手工拼接 f"https://www.douyin.com/user/{sec_uid}" 一致。"""
    return f"https://www.douyin.com/user/{sec_uid(name, path)}"
