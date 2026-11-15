# -*- coding: utf-8 -*-
"""本地视频转文字（faster-whisper）。

为什么是本地：采集器已经把视频下到 datas/feed/media/，直接读文件转写即可，
不产生任何额外网络请求——抖音那边已经因请求频率踩过限频，这条链路必须离线。

依赖版本（实测，别随便动）：
    faster-whisper==1.2.1
    av==16.1.0        # 19.x 删了 av.open(metadata_errors=...)，会直接 TypeError
                      # 14.x 无 Python 3.12 预编译轮子，源码编译失败

模型默认 medium：实测同一条股票复盘视频，术语准确率明显优于 small
（逻辑闭环/连板梯队/性价比/封板 等都对），代价是 CPU 上慢约 2.7 倍。
"""
from __future__ import annotations

import json
import os
import time

DEFAULT_MODEL = "medium"

# 模块级缓存：同一进程里多条作品转写时不重复加载模型（加载要 5~200 秒）
_MODEL_CACHE = {}


def _load_model(model_size):
    key = (model_size,)
    if key not in _MODEL_CACHE:
        from faster_whisper import WhisperModel
        _MODEL_CACHE[key] = WhisperModel(
            model_size, device="cpu", compute_type="int8")
    return _MODEL_CACHE[key]


def transcribe(video_path, model_size=None, out_path=None):
    """转写本地视频，返回 (全文, 分段列表, 元信息 dict)。

    :param video_path: 本地 mp4 路径
    :param model_size: small / medium，默认 DEFAULT_MODEL
    :param out_path:   若给出，额外把结果写成同名 .transcript.json
    """
    if model_size is None:
        model_size = DEFAULT_MODEL
    if not os.path.exists(video_path):
        raise FileNotFoundError("视频不存在: %s" % video_path)

    model = _load_model(model_size)
    t0 = time.time()
    segments, info = model.transcribe(
        video_path, language="zh", beam_size=5, vad_filter=True)

    segs = []
    for s in segments:
        segs.append({"start": round(s.start, 2),
                     "end": round(s.end, 2),
                     "text": s.text.strip()})
    full = "".join(x["text"] for x in segs)
    meta = {
        "model": model_size,
        "language": info.language,
        "language_probability": round(info.language_probability, 3),
        "duration": round(info.duration, 1),
        "elapsed": round(time.time() - t0, 1),
        "chars": len(full),
        "segments": len(segs),
    }

    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump({"meta": meta, "text": full, "segments": segs},
                      f, ensure_ascii=False, indent=2)
    return full, segs, meta


def transcribe_work_dir(save_path, model_size=None):
    """转写某个作品目录里的 video.mp4，结果存为 transcript.json。

    返回 (全文, meta)；目录里没有 mp4 时返回 (None, None)（图集作品）。
    """
    video = os.path.join(save_path, "video.mp4")
    if not os.path.exists(video):
        return None, None
    out = os.path.join(save_path, "transcript.json")
    full, _segs, meta = transcribe(video, model_size, out_path=out)
    return full, meta
