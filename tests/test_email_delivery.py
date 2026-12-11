# -*- coding: utf-8 -*-
"""邮件出口的主题组装：日期（周几） + 午评/收评 + 博主。

实现在 dyspider/delivery.py（生产代码），配置在 config/email.json；
发信本身依赖真实 SMTP，不在这里测；可用 notify.py --channel email --ping 手测。
"""
import os

from dyspider import delivery


def _work_dir(tmp_path, author, created_at):
    d = tmp_path / "2026-12-11_7717891556100191899"
    d.mkdir()
    (d / "meta.json").write_text(
        '{"author": "%s", "created_at": "%s"}' % (author, created_at),
        encoding="utf-8",
    )
    return d


def test_subject_wuping(tmp_path):
    d = _work_dir(tmp_path, "擒牛正哥", "2026-12-11 12:00")
    md = d / "午评.md"
    md.write_text("正文", encoding="utf-8")
    subj = delivery.email_subject(str(md))
    assert "2026-12-11" in subj
    assert "周五" in subj
    assert "午评" in subj
    assert "擒牛正哥" in subj


def test_subject_fupan_is_shouping(tmp_path):
    d = _work_dir(tmp_path, "天梯作手", "2026-12-11 18:40")
    md = d / "复盘.md"
    md.write_text("正文", encoding="utf-8")
    subj = delivery.email_subject(str(md))
    assert "2026-12-11" in subj
    assert "收评" in subj
    assert "天梯作手" in subj


def test_subject_lhb_is_shouping(tmp_path):
    d = _work_dir(tmp_path, "挽留", "2026-12-11 18:30")
    md = d / "表格.md"
    md.write_text("正文", encoding="utf-8")
    subj = delivery.email_subject(str(md))
    assert "2026-12-11" in subj
    assert "收评" in subj
    assert "挽留" in subj
