# -*- coding: utf-8 -*-
"""邮件内嵌图片：稿件同目录作品图自动随正文一起发。

只验证「发现图片 + 调用带图发送函数」的逻辑，不真正连 SMTP。
"""
import os

from dyspider import delivery


def _touch(d, name, content=b"fake"):
    p = os.path.join(str(d), name)
    with open(p, "wb") as f:
        f.write(content)
    return p


def test_find_work_images_sorted(tmp_path):
    work = tmp_path / "2026-12-11_xxx"
    work.mkdir()
    _touch(work, "image_1.jpg")
    _touch(work, "image_0.jpg")
    _touch(work, "meta.json", b"{}")
    md = _touch(work, "draft.md", b"body")
    imgs = delivery.find_work_images(md)  # 传稿件路径，不是目录
    names = [os.path.basename(p) for p in imgs]
    assert names == ["image_0.jpg", "image_1.jpg"]


def test_find_work_images_ignores_md_json(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    _touch(work, "image_0.jpg")
    md = _touch(work, "draft.md")
    _touch(work, "info.json")
    imgs = delivery.find_work_images(md)
    assert all(os.path.basename(p).startswith("image_") for p in imgs)


def test_send_email_file_with_images_uses_dir_images(tmp_path, monkeypatch):
    work = tmp_path / "w"
    work.mkdir()
    md = _touch(work, "draft.md", "正文内容".encode("utf-8"))
    _touch(work, "image_0.jpg")
    calls = {}

    def fake(text, images, subject, cfg=None):
        calls["text"] = text
        calls["images"] = images
        calls["subject"] = subject
        return True, "ok"

    monkeypatch.setattr(delivery, "send_email_with_images", fake)
    monkeypatch.setattr(delivery, "_email_config", lambda: {})
    monkeypatch.setattr(delivery, "email_subject", lambda p: "subject")
    ok, detail = delivery.send_email_file_with_images(md)
    assert ok is True
    assert calls["text"] == "正文内容"
    assert [os.path.basename(p) for p in calls["images"]] == ["image_0.jpg"]
