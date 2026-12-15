"""图片路径 → vision 消息：只测不依赖网络和 pwsh 的那部分。"""

import json

import memory
import vision

PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)  # 内容无所谓，只要是个存在的 .png


def test_find_images_finds_quoted_and_bare_paths(tmp_path):
    img = tmp_path / "shot.png"
    img.write_bytes(PNG)
    missing = tmp_path / "nope.png"

    assert vision.find_images(f"看看 {img}") == [img]
    assert vision.find_images(f'"my shot.png" "{img}"') == [img]
    assert vision.find_images(f"{missing}") == []
    assert vision.find_images("没有路径") == []


def test_user_content_stays_text_without_images(tmp_path):
    assert vision.user_content("你好", []) == "你好"

    img = tmp_path / "a.png"
    img.write_bytes(PNG)
    parts = vision.user_content("", [img])  # 空提示 + 图 → 自动补一句
    assert parts[0] == {"type": "text", "text": "请看这张图"}
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_image_costs_fixed_budget_and_is_stripped_on_save(tmp_path):
    big = "A" * 200_000
    msgs = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "这张图里有什么？"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + big}},
            ],
        }
    ]
    assert memory._msg_size(msgs[0]) < 2_000  # 不按 base64 长度算，否则一张图就爆预算

    path = tmp_path / "session.json"
    memory.save_session(msgs, path)
    saved = path.read_text(encoding="utf-8")
    assert "base64" not in saved
    assert json.loads(saved)[0]["content"][1]["text"].startswith("[图片")
    # 压缩摘要也要能处理 vision 消息，不能因为 content 是 list 就崩
    assert "这张图里有什么？" in memory._transcript(msgs)


def test_expand_ctrl_v_prefers_clipboard_image(monkeypatch, tmp_path):
    img = tmp_path / "clip.png"
    img.write_bytes(PNG)
    monkeypatch.setattr(vision, "grab_clipboard_image", lambda: img)

    out = vision.expand_ctrl_v("\x16这是什么")
    assert "\x16" not in out
    assert str(img.resolve()) in out  # 换成绝对路径，find_images 才认
    assert vision.find_images(out) == [img]


def test_expand_ctrl_v_falls_back_to_text(monkeypatch):
    monkeypatch.setattr(vision, "grab_clipboard_image", lambda: None)
    monkeypatch.setattr(vision, "grab_clipboard_text", lambda: "C:\pics\a.png")
    assert vision.expand_ctrl_v("\x16看看") == "看看C:\pics\a.png"
    # 没有 ^V 就完全不动输入
    assert vision.expand_ctrl_v("看看") == "看看"


def test_paste_watcher_fires_once_per_keypress(monkeypatch, tmp_path):
    """按住不放只触发一次；松开再按才触发第二次。"""
    import time

    img = tmp_path / "clip.png"
    img.write_bytes(PNG)
    # 每次调用 _key_down 消耗一个值，一轮消耗两个（Ctrl、V）：
    # 按住 → 仍按住 → 松开 → 按住 → 仍按住 → 松开  = 两次按键
    seq = [True, True, True, True, False, False, True, True, True, True, False, False]
    grabs = []
    monkeypatch.setattr(vision, "_key_down", lambda vk: seq.pop(0) if seq else False)
    monkeypatch.setattr(vision, "grab_clipboard_image",
                        lambda: (grabs.append(1), img)[1])
    monkeypatch.setattr(vision.PasteWatcher, "_announce", lambda self, text: None)

    watcher = vision.PasteWatcher(interval=0.01)
    watcher.start()
    time.sleep(0.3)
    watcher.stop()
    assert len(grabs) == 2
    assert watcher.image == img


def test_tool_call_rendering():
    """run_command 只显示命令本身，一行搞定；其他工具压成 k=v。"""
    import formatter as f

    assert f._fmt_args("run_command", {"command": "ls -la"}) == "$ ls -la"
    assert f._fmt_args("run_command", {"command": "echo 1\necho 2"}) == "$ echo 1 echo 2"
    assert f._fmt_args("read", {"path": "a.py", "limit": 20}) == "path=a.py  limit=20"
    assert f._fmt_args("noop", {}) == ""


def test_result_lines_truncates_with_count():
    """超长输出保留头尾，中间写明省略行数；空输出有占位；CRLF 不残留。"""
    import formatter as f

    assert f._result_lines("") == ["(无输出)"]
    assert f._result_lines("a\r\nb") == ["a", "b"]

    lines = f._result_lines("\n".join(str(i) for i in range(100)))
    assert len(lines) == f.RESULT_HEAD + 1 + f.RESULT_TAIL
    assert lines[f.RESULT_HEAD] == "… 省略 55 行 …"
    assert lines[-1] == "99"
