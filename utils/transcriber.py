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

# 批处理默认开：BatchedInferencePipeline 一次喂 batch_size 个 30 秒片段给解码器。
# 本机实测（i7-10700 / medium-int8 / 60s 音频、模型已预热）：
#   逐段 59.4~59.9s，批处理 41.8~43.8s → 约 1.4 倍。batch_size 4 与 8 基本没差别（42.4 / 41.8）。
# 注意两个副作用，别以为只是变快：
#   1) 分段变粗。批处理按 VAD 块出段，60s 只得 3 段（逐段解码是 9 段），
#      整条 546s 视频会从 ~98 段掉到 ~20 段，细粒度时间戳没了。
#   2) 识别结果会变（不是纯加速）。同一段音频两种模式文本有差异，
#      术语上批处理未必更好：如「真是→真市」「圣剑→盛建」「中经→中京」「盘面→排面」。
#      本仓库的股市术语修正词表是按逐段解码的产物整理的，换模式要重新核对命中率。
# 因此 use_batch 保留为开关：术语准确率优先的复盘稿，必要时用 use_batch=False 复核。
DEFAULT_BATCH_SIZE = 8

# 模块级缓存：同一进程里多条作品转写时不重复加载模型（加载要 5~200 秒）
_MODEL_CACHE = {}
_BATCHED_CACHE = {}


def _load_model(model_size):
    key = (model_size,)
    if key not in _MODEL_CACHE:
        from faster_whisper import WhisperModel
        _MODEL_CACHE[key] = WhisperModel(
            model_size, device="cpu", compute_type="int8")
    return _MODEL_CACHE[key]


def _load_batched(model):
    """把 WhisperModel 包一层 BatchedInferencePipeline（复用同一个模型实例）。"""
    key = id(model)
    if key not in _BATCHED_CACHE:
        from faster_whisper import BatchedInferencePipeline
        _BATCHED_CACHE[key] = BatchedInferencePipeline(model=model)
    return _BATCHED_CACHE[key]


def transcribe(video_path, model_size=None, out_path=None,
               batch_size=None, use_batch=True):
    """转写本地视频，返回 (全文, 分段列表, 元信息 dict)。

    :param video_path: 本地 mp4 路径
    :param model_size: small / medium，默认 DEFAULT_MODEL
    :param out_path:   若给出，额外把结果写成同名 .transcript.json
    :param batch_size: 批大小，默认 DEFAULT_BATCH_SIZE；传 0/None 且 use_batch=True 时用默认值
    :param use_batch:  默认 True 走批处理；False 走原逐段解码
    """
    if model_size is None:
        model_size = DEFAULT_MODEL
    if batch_size is None:
        batch_size = DEFAULT_BATCH_SIZE
    if not os.path.exists(video_path):
        raise FileNotFoundError("视频不存在: %s" % video_path)

    model = _load_model(model_size)
    t0 = time.time()
    engine = "batch" if use_batch else "sequential"
    try:
        if use_batch:
            segments, info = _load_batched(model).transcribe(
                video_path, language="zh", beam_size=5,
                vad_filter=True, batch_size=batch_size)
        else:
            segments, info = model.transcribe(
                video_path, language="zh", beam_size=5, vad_filter=True)
    except Exception as e:  # noqa: BLE001
        # 批处理是性能优化，不是正确性前提：任何异常都退回逐段解码，别让转写整体失败。
        if not use_batch:
            raise
        print("[transcriber] 批处理失败，回退逐段解码: %s: %s" % (type(e).__name__, e))
        engine = "sequential(fallback)"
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
        "engine": engine,
        "batch_size": batch_size if use_batch else None,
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


def transcribe_work_dir(save_path, model_size=None, batch_size=None, use_batch=True):
    """转写某个作品目录里的 video.mp4，结果存为 transcript.json。

    返回 (全文, meta)；目录里没有 mp4 时返回 (None, None)（图集作品）。
    """
    video = os.path.join(save_path, "video.mp4")
    if not os.path.exists(video):
        return None, None
    out = os.path.join(save_path, "transcript.json")
    full, _segs, meta = transcribe(video, model_size, out_path=out,
                                   batch_size=batch_size, use_batch=use_batch)
    return full, meta
