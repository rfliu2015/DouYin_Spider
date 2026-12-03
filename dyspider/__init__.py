# -*- coding: utf-8 -*-
"""DouYin_Spider 业务层。

scripts/ 只保留薄入口（CLI 与参数解析），可复用的逻辑收在这里：

    authors    博主配置（config/authors.json 的读取与校验）
    state      去重状态读写
    feed       作品列表拉取、图片下载
    delivery   投递通道（Telegram / 企业微信）
    im         群聊采集与推送

逆向层（dy_apis / builder / utils / static / dy_live）不在此包内，
保持原样，本包只调用它们。
"""
import os

__version__ = "0.1.0"

#: 仓库根目录。包内模块用它拼 datas/、config/ 等路径。
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
