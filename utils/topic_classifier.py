# -*- coding: utf-8 -*-
"""短视频主题判定器（基于大模型语义分类）。

为什么要大模型而不是关键词表
------------------------------
关键词表在本场景有三类结构性缺陷（31 条真实推荐流样本实测）：
  误命中：作者名含 "AI" 的历史视频被当成 AI 技术内容；
  漏召：钢琴曲没有"艺术"字样、荣格心理学没有"读书"字样；
  硬失效：约 10% 的作品 desc 为空且取不到作者信息。

服务商：优先 LongCat（LONGCAT_*），无 LONGCAT_API_KEY 时回退火山方舟 Ark（ARK_*）。
实测（LongCat-2.5-Preview，8 条真实样本）：
  明显正确 6/8，边缘可争议 2/8，明显错误 0/8。
2026-11-06 起主力切回 LongCat：该 key 实测恢复可用（HTTP 200，端到端判定
成功）。Ark 保留兜底——历史上 LongCat 曾连续 402 配额耗尽，靠 Ark 顶上。

当前内置 5 个主题：AI技术 / 艺术 / 读书 / 人际关系 / 心理学。
可用 datas/feed/themes.json 覆盖（见 feed_crawler.py 的 run()）。

设计要点
--------
1. 批量判定：40 条一次请求，省去 40 次往返与 system prompt 重复开销。
2. 只送文本信号：desc 截 120 字 + 话题标签 ≤6 个，约 100 字符/条。
3. 强制 JSON 输出，temperature=0 保证可复现。
4. 该模型是**推理模型**，响应里有 reasoning_content，只读 content。
5. 失败不降级：Key 缺失直接抛错，判定失败由调用方决定跳过本轮。
6. 双服务商：LONGCAT_* 优先、ARK_* 兜底，都走 OpenAI 兼容的 chat/completions。

用法
----
    c = TopicClassifier.from_env()
    hits = c.classify([{'i': 1, 't': 'desc 文本', 'g': ['话题']}])
    # -> {1: [{'name': 'AI技术', 'conf': 0.95}]}
"""
from __future__ import annotations

import json
import os
import time


class ClassifierError(RuntimeError):
    """判定失败（网络、鉴权、响应格式等）。"""


# 主题定义。反例条款是准确率关键——实测中模型正是靠"作者名含AI不算"
# 排除了游戏作者、靠"心理学算读书"命中了荣格那条。
#
# 注意「心理学」与「为人处世」的边界：二者在"社交焦虑""情绪处理"上有重叠，
# 同时命中是预期的多标签行为。区别在于为人处世偏"怎么做"（社交规则、进退分寸），
# 心理学偏"为什么"（心理机制、人格理论）。
#
# 三者边界（新增「成长」后必须写清，否则模型会拿到相互矛盾的反例）：
#   成长      —— 对自己：心态、自律、行动力、突破舒适区
#   为人处世  —— 对他人：社交规则、人情世故、利益权衡
#   心理学    —— 为什么：心理机制、人格理论、情绪原理
# 「成长」独立成主题后，原「为人处世」「心理学」里"励志鸡汤不算"的反例
# 改成了"归「成长」，不在此列"——不是放宽，而是把这类内容导向正确主题。
DEFAULT_THEMES = [
    {
        "name": "AI技术",
        "desc": "人工智能、大模型、机器学习、AI工具/插件、算法、神经网络。",
        "neg": "作者名含\"AI\"但内容无关的不算（如历史人物故事）；"
               "非 AI 的普通科技产品评测不算。",
    },
    {
        "name": "艺术",
        "desc": "绘画、音乐、古典乐、乐器演奏、舞蹈、雕塑、建筑美学、摄影。",
        "neg": "音乐榜单八卦、明星绯闻不算。",
    },
    {
        "name": "为人处世",
        "desc": "处世智慧、人情世故、社交规则、沟通技巧、情商、"
                "职场生存、识人辨人、利益权衡、为人做事的分寸与进退、"
                "社会经验与生存法则、人际冲突的化解方式。",
        "neg": "纯情感八卦、明星绯闻、狗血剧情解说不算；"
               "只讲剧情冲突的影视解说不算；"
               "纯心理学理论归「心理学」主题，不在此列；"
               "只谈自我提升、励志心态而不涉及与他人打交道的，"
               "归「成长」主题，不在此列。",
    },
    {
        "name": "成长",
        "desc": "个人成长、自我提升、励志与奋斗、心态建设、习惯养成、"
                "自律与坚持、目标管理、行动力、突破舒适区、"
                "面对困难与挫折的人生态度、成长感悟。",
        "neg": "纯历史事件叙述不算；影视剧情解说不算；"
               "只喊口号且无任何具体做法的空泛鸡汤可不算；"
               "具体的社交规则与处世技巧归「为人处世」，不在此列；"
               "心理机制与理论分析归「心理学」，不在此列；"
               "讲股票、基金等具体证券投资的归「股市」，不在此列。",
    },
    {
        "name": "心理学",
        "desc": "心理学理论、心理现象分析、人格与性格、情绪管理、"
                "认知偏差、潜意识、心理健康、自我成长、心理咨询、"
                "荣格/弗洛伊德等心理学家及其观点。",
        "neg": "伪心理学/玄学/心灵鸡汤式成功学不算；"
               "星座运势不算；"
               "不讲心理机制、只谈励志与自我提升的归「成长」主题，不在此列。",
    },
    {
        "name": "股市",
        "desc": "股票与基金投资、A股/港股/美股行情、指数与板块分析、"
                "估值与市盈率、牛市熊市判断、个股研究、"
                "投资策略与仓位管理、财报解读、经济与货币政策对市场的影响。",
        "neg": "纯宏观经济科普但不涉及证券投资的，可不算；"
               "荐股诈骗、拉人进群的引流内容不算；"
               "只讲理财观念与存钱习惯、不涉及股票基金的归「成长」，不在此列；"
               "加密货币、房产投资不在此列。",
    },
    {
        "name": "健康",
        "desc": "睡眠、饮食营养、运动健身、减重与身材管理、"
                "疾病预防与科普、体检指标解读、中医养生、"
                "慢性病管理、用眼与颈椎等日常健康问题、"
                "药品与保健品科普、急救常识。",
        "neg": "伪科学养生与夸大疗效的偏方可不算；"
               "单纯的健身动作展示而无健康知识讲解的归「艺术」，不在此列；"
               "医疗广告与带货引流不算；"
               "讲疾病背后的心理机制归「心理学」，不在此列。",
    },
]

DESC_MAX_LEN = 120
TAG_MAX = 6


def _resolve_provider():
    """选出实际使用的服务商：(名字, base_url, model, api_key)。

    LongCat 优先；LONGCAT_API_KEY 未配置（或为空）时回退火山方舟 Ark。
    两者都缺时落到 Ark 分支返回空值，由构造函数抛出可读的报错。
    """
    if (os.getenv("LONGCAT_API_KEY") or "").strip():
        return ("LongCat",
                os.getenv("LONGCAT_BASE_URL"),
                os.getenv("LONGCAT_MODEL"),
                os.getenv("LONGCAT_API_KEY"))
    return ("Ark",
            os.getenv("ARK_BASE_URL"),
            os.getenv("ARK_MODEL"),
            os.getenv("ARK_API_KEY"))


def _build_system_prompt(themes):
    lines = ["你是短视频主题分类器。判断每条视频是否属于下列主题。", ""]
    for t in themes:
        lines.append("【%s】%s" % (t["name"], t["desc"]))
        if t.get("neg"):
            lines.append("  反例：%s" % t["neg"])
        lines.append("")
    names = "/".join(t["name"] for t in themes)
    lines.append("只输出JSON，不要任何解释：")
    lines.append('{"hits":[{"i":序号,"topics":[{"name":"主题名","conf":0.0到1.0}]}]}')
    lines.append("主题名只能是：%s。不命中的条目不出现。" % names)
    return "\n".join(lines)


def _extract_json(text):
    """从模型输出里抠 JSON。容忍 markdown 代码块包裹。"""
    if not text:
        raise ClassifierError("模型返回空 content")
    s = text.strip()
    if s.startswith("```"):
        s = s.split("```")[1] if "```" in s[3:] else s.strip("`")
        s = s.strip()
        if s.startswith("json"):
            s = s[4:].strip()
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end < 0 or end <= start:
        raise ClassifierError("模型输出不含 JSON: %s" % s[:120])
    return json.loads(s[start:end + 1])


class TopicClassifier:
    """把一批作品文本判成若干主题 + 置信度。"""

    def __init__(self, base_url, model, api_key, themes=None,
                 threshold=0.8, timeout=180, max_retries=1):
        if not base_url:
            raise ClassifierError(
                "缺少 base_url（检查 .env 的 ARK_BASE_URL / LONGCAT_BASE_URL）")
        if not api_key:
            raise ClassifierError(
                "缺少 api_key（检查 .env 的 ARK_API_KEY / LONGCAT_API_KEY）")
        if not model:
            raise ClassifierError(
                "缺少 model（检查 .env 的 ARK_MODEL / LONGCAT_MODEL）")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.themes = themes or DEFAULT_THEMES
        self.threshold = float(threshold)
        self.timeout = timeout
        self.max_retries = max_retries
        self.system_prompt = _build_system_prompt(self.themes)
        self.theme_names = {t["name"] for t in self.themes}

    @classmethod
    def from_env(cls, env_path=None, **kwargs):
        """从 .env 构造。缺 Key 直接抛错，绝不静默降级为关键词匹配。

        优先用 LONGCAT_*，没有 LONGCAT_API_KEY 时才回退到 ARK_*（火山方舟）。
        2026-10-30 曾因 LongCat 连续 402（配额耗尽）把主力切到 Ark；
        2026-11-06 实测该 key 恢复可用（HTTP 200，端到端判定成功），主力切回
        LongCat，Ark 配置保留不删作兜底，删掉 LONGCAT_API_KEY 即可原样切回。

        显式传入的 threshold 优先于 .env 里的 TOPIC_THRESHOLD。
        """
        from dotenv import load_dotenv
        load_dotenv(env_path, override=bool(env_path))
        if kwargs.get("threshold") is None:
            kwargs["threshold"] = float(os.getenv("TOPIC_THRESHOLD") or 0.8)
        provider, base_url, model, api_key = _resolve_provider()
        return cls(base_url=base_url, model=model, api_key=api_key, **kwargs)

    @staticmethod
    def has_signal(aw):
        """这条作品是否有可送模型的文本信号（desc 或话题至少有一个）。

        没有信号的条目在 prepare_items 里会被丢弃，永远不可能命中主题；
        调用方据此把它们从"已判定"计数里剔除，免得统计虚高。
        """
        if (aw.get("desc") or "").strip():
            return True
        return any(t.get("hashtag_name") for t in (aw.get("text_extra") or []))

    @staticmethod
    def prepare_items(awemes, start_index=1):
        """把 aweme 列表压成送模型的精简格式。

        :return: (items, id_map) —— id_map 把批内序号映射回 aweme_id
        """
        items = []
        id_map = {}
        for offset, aw in enumerate(awemes):
            idx = start_index + offset
            desc = (aw.get("desc") or "").strip()
            tags = [
                t.get("hashtag_name")
                for t in (aw.get("text_extra") or [])
                if t.get("hashtag_name")
            ][:TAG_MAX]
            if not desc and not tags:
                continue  # 空壳，不浪费 token
            items.append({
                "i": idx,
                "t": desc[:DESC_MAX_LEN],
                "g": tags,
            })
            id_map[idx] = aw.get("aweme_id")
        return items, id_map

    def classify(self, items):
        """判定一批。

        :param items: [{'i': int, 't': str, 'g': [str]}]
        :return: {aweme_id 或 i: [{'name': str, 'conf': float}]}
                 —— 用 classify_prepared 时可拿到 aweme_id 映射
        """
        if not items:
            return {}
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user",
                 "content": json.dumps(items, ensure_ascii=False)},
            ],
            "temperature": 0,
            "max_tokens": 2000,
        }
        last_err = None
        for attempt in range(self.max_retries + 1):
            try:
                data = self._post(payload)
                return self._parse(data, items)
            except Exception as err:  # noqa: BLE001 - 统一重试
                last_err = err
                if attempt < self.max_retries:
                    time.sleep(2)
        raise ClassifierError("判定失败: %s" % last_err)

    def _post(self, payload):
        import requests
        resp = requests.post(
            "%s/chat/completions" % self.base_url,
            headers={
                "Authorization": "Bearer %s" % self.api_key,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=self.timeout,
        )
        if resp.status_code != 200:
            raise ClassifierError(
                "HTTP %s: %s" % (resp.status_code, (resp.text or "")[:200]))
        return resp.json()

    def _parse(self, data, items):
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError) as err:
            raise ClassifierError("响应结构异常: %s" % err)
        # 该模型是推理模型，reasoning_content 是思考链，只读 content
        content = msg.get("content") or ""
        obj = _extract_json(content)

        valid_idx = {it["i"] for it in items}
        out = {}
        for hit in obj.get("hits") or []:
            idx = hit.get("i")
            if idx not in valid_idx:
                continue
            topics = []
            for t in hit.get("topics") or []:
                name = (t.get("name") or "").strip()
                if name not in self.theme_names:
                    continue
                try:
                    conf = float(t.get("conf"))
                except (TypeError, ValueError):
                    continue
                topics.append({"name": name, "conf": round(conf, 3)})
            if topics:
                topics.sort(key=lambda x: -x["conf"])
                out[idx] = topics
        return out

    def classify_awemes(self, awemes):
        """便捷入口：直接吃 aweme 列表，返回 {aweme_id: topics}。

        同时把低于阈值的主题标出来（调用方据此决定是否下载）。
        """
        items, id_map = self.prepare_items(awemes)
        raw = self.classify(items)
        out = {}
        for idx, topics in raw.items():
            aid = id_map.get(idx)
            if aid:
                out[aid] = topics
        return out

    def best_conf(self, topics):
        """取最高置信度，没有主题时返回 0。"""
        return max((t["conf"] for t in topics), default=0.0)

    def passes(self, topics):
        """是否达到下载阈值。"""
        return self.best_conf(topics) >= self.threshold
