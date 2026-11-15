"""timestamp_to_str 单位自适应（秒 / 毫秒）。

背景：抖音网页接口的 create_time 2026-11 实测返回**秒**，而早先实现一律
`/1000`，导致 detail.txt 里上传时间显示成 1970-01-22。
"""
import time

from utils.data_util import timestamp_to_str


SEC = 1793933641          # 2026-11-06 10:54:01 +08:00
MS = SEC * 1000


def test_seconds_and_millis_agree():
    assert timestamp_to_str(SEC) == timestamp_to_str(MS)


def test_seconds_are_not_mistaken_for_millis():
    year = time.strptime(timestamp_to_str(SEC), "%Y-%m-%d %H:%M:%S").tm_year
    assert year >= 2000


def test_accepts_string_digits():
    assert timestamp_to_str(str(SEC)) == timestamp_to_str(SEC)


def test_missing_value_is_unknown():
    assert timestamp_to_str(None) == "未知"
    assert timestamp_to_str("") == "未知"
    assert timestamp_to_str("not-a-number") == "未知"
